"""Connecting a connector from the dashboard: connect, new key, disconnect, remove (F21 slice 4).

A customer pastes a read-only key for a service (Stripe, Paddle, GitHub...) on
one of their projects. :class:`ConnectorControl` decides, for one workspace,
whether it may be stored, and stores it only once it is proven read-only
(ADR-SEC-015 draft):

1. **Who and how often.** An admin or the owner, on the dashboard, with their own passkey; at most
   :data:`MAX_ATTEMPTS` connects or key changes per tenant in
   :data:`ATTEMPT_WINDOW` (counted when the signed attempt arrives).
2. **Shape first, nothing sent.** The key must match the connector's
   ``key_format`` and be one plain line; each setting must pass the manifest's
   rules (``ConnectSpec.setting_problem``), required ones must be there, and
   none may look like a secret (secrets go in the key, never in settings).
3. **Windows Hello** signs exactly this change:
   ``step:conn:{workspace}:{connector}:{settings hash}:{key hash}`` (hashes are
   16 hex characters of SHA-256, as for a custom MCP server's key), so the
   signature fits no other key, settings, connector or project.
4. **The proof.** The connector's read probe and write probe run through the
   :class:`~agentzaaheen.core.net.ProbeClient`, which can send only those two
   requests to the connector's one host. :func:`~agentzaaheen.core.sdk.judge_key`
   accepts the key only if the read answered and the write was refused.
5. **Only then** is the key sealed in ``sealed_secrets`` (slot: tenant,
   workspace, connector, ``api_key``, production; its end date from the
   vendor, the person, or the manifest's default, 90 days if none), and the
   connection and the audit entry written, **in one transaction**
   (``Connections.connect_sealed``). A refused key leaves nothing stored and
   says why in plain words; a write that went through also rings the alarm.

A service with **no key** (``key_format: none``, such as uptime) skips the key
steps: its settings are checked (a ``public`` setting's addresses must be
public https addresses, through the plan's ``address_check``), Windows Hello
signs ``step:conn:{workspace}:{connector}:{settings hash}:keyless`` (adding an
address changes what the system fetches, so it is the owner's call), and the
connection and its audit entry are written in one transaction with nothing
sealed (``Connections.connect_plain``). It has no "new key"; disconnect needs
no passkey, as for every service.

A key **already saved on this server** (``saved``: the Healthchecks read key the
Monitoring agent uses, sealed as a service key; or the GitHub key of another
project's connection that covers this project's repository) can connect a project too, so
the owner never has to see or paste it again. Only the **key's source** differs:
the server process hands in the key it holds (never through the browser); the
purpose ends ``:saved``; the person must be the **owner** (the one who may
change the service keys, ``EDIT_TENANT_SETTINGS``), not just an admin; and the
audit action is ``connections.connect_saved``. The shape, the settings, Windows
Hello, both probes, the sealing and the audit are a connect's, unchanged.

A **new key** (rotate) works the same on a connection there is: the old key
keeps serving until the new one has passed, then the new ciphertext replaces
it in the same transaction as the connection's update.

**Disconnect** and **remove** need no passkey (they only take power away):
both delete the sealed key with the status change and the audit entry in one
transaction; disconnect keeps the settings for a later Connect, remove ends the
connection for good (its row stays as history).

The policy layer never talks to the network or the vault itself: the probe
client, the sealer, the connector plans and the passkey are handed in. The key
is a ``SecretStr`` throughout and never reaches a log line, an audit entry, an
error or a stored row other than its ciphertext.
"""

from __future__ import annotations

import hashlib
import json
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal, Protocol
from uuid import UUID, uuid4

from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal, is_person
from agentzaaheen.core.registry.connectors import ConnectSpec
from agentzaaheen.core.sdk import (
    WRITE_UNVERIFIED,
    Connectable,
    ConnectSettings,
    KeyReason,
    KeyVerdict,
    ProbeAnswer,
    ProbeHttp,
    ProbeKind,
    ProbeResult,
    ProbeVerdict,
    SourceError,
    WriteRefusal,
    contains_secret,
    get_logger,
    judge_key,
    judge_write,
    probe_failed,
    say,
    write_unverified,
)
from agentzaaheen.core.sdk.connect import REFUSAL_STATUSES, ProbeMethod
from agentzaaheen.core.store import (
    Access,
    ConnectionRow,
    Connections,
    Database,
    SealedRow,
    SealedSecrets,
    SlotKey,
)
from agentzaaheen.core.store.connections import check_connector, check_settings

MAX_ATTEMPTS = 5
ATTEMPT_WINDOW = timedelta(minutes=10)
DEFAULT_KEY_DAYS = 90
KEY_NAME = "api_key"
ENVIRONMENT = "production"
MIN_KEY_CHARS = 8
MAX_LIST_ITEMS = 20
_HASH_CHARS = 16  # 64 bits of SHA-256: enough to tell apart, far too little to learn anything
_READ_REASONS = frozenset({KeyReason.READ_REFUSED, KeyReason.READ_FAILED})
_WORKING = frozenset({"live", "failing", "refused_now_writes"})  # a connection with a key in use
# Who may import a key we already held outside the vault (F21 slice 7): a person (``user:<uuid>``)
# the import allowed after their one Windows Hello touch signed the whole list
# (``core.policy.connection_import``), or our server's one-time import from its systemd credentials
# (the CEO's accepted exception, 5 Dec 2026). Nobody else.
SERVER_IMPORT = "system:server-import"
IMPORT_ACTION = "connections.import"
# Connecting with a key already saved on this server (the owner's alone; the server hands the key in).
SAVED_ACTION = "connections.connect_saved"

type SettingValue = str | Sequence[str]
type Intent = Literal["connect", "rotate"]
# Why one address may not be fetched, in plain words (never quoting it), or ``None`` if it is public https.
AddressCheck = Callable[[str], Awaitable[str | None]]
# What a connection with no key records as its probes: nothing was sent, its addresses were found public.
KEYLESS_CODE = "probe.keyless"
PUBLIC_CODE = "probe.addresses_public"


class ConnectVerdict(StrEnum):
    """What happened to one attempt. Safe to log, audit and show."""

    DONE = "connections.done"
    NOT_ALLOWED = "connections.not_allowed"
    RATE_LIMITED = "connections.rate_limited"
    UNKNOWN_CONNECTOR = "connections.unknown_connector"  # not one that can be connected from the dashboard
    NOT_FOR_PROJECT = "connections.not_for_project"  # its manifest does not offer it to this project
    NO_VAULT = "connections.no_vault"  # the vault's master key file or the passkey service is missing
    BAD_KEY = "connections.bad_key"
    BAD_SETTINGS = "connections.bad_settings"
    SECRET_IN_SETTINGS = "connections.secret_in_settings"  # noqa: S105  # nosec B105  # a reason code, not a secret
    BAD_EXPIRY = "connections.bad_expiry"
    ALREADY_CONNECTED = "connections.already_connected"  # use "new key" instead
    NOT_CONNECTED = "connections.not_connected"
    NEEDS_PASSKEY = "connections.needs_passkey"  # sign this exact change with Windows Hello, then resend
    PASSKEY_FAILED = "connections.passkey_failed"
    KEY_REFUSED = "connections.key_refused"  # the probes did not prove it read-only: nothing stored
    WRITE_WENT_THROUGH = "connections.write_went_through"  # the alarm: nothing stored
    NEEDS_ATTESTATION = "connections.needs_attestation"  # no write probe possible: the owner must attest
    NO_KEY_TO_REPLACE = "connections.no_key_to_replace"  # a service with no key has no "new key"


_SAYS: Mapping[ConnectVerdict, str] = {
    ConnectVerdict.DONE: "Done.",
    ConnectVerdict.NOT_ALLOWED: "Only the owner, signed in on the dashboard, can do this.",
    ConnectVerdict.RATE_LIMITED: f"There were {MAX_ATTEMPTS} tries in the last "
    f"{int(ATTEMPT_WINDOW.total_seconds() // 60)} minutes. Wait a few minutes, then try again.",
    ConnectVerdict.UNKNOWN_CONNECTOR: "That service cannot be connected from the dashboard.",
    ConnectVerdict.NOT_FOR_PROJECT: "That service is not offered for this project.",
    ConnectVerdict.NO_VAULT: "Keys cannot be saved right now: the vault or Windows Hello is not set up on "
    "the server.",
    ConnectVerdict.BAD_KEY: "That does not look like the right kind of key.",
    ConnectVerdict.BAD_SETTINGS: "A setting is missing or not in the expected form.",
    ConnectVerdict.SECRET_IN_SETTINGS: "A setting looks like a key or password. Put the key only in the key "
    "box; settings are not kept secret.",
    ConnectVerdict.BAD_EXPIRY: "The key's end date must be in the future.",
    ConnectVerdict.ALREADY_CONNECTED: "This service is already connected to this project. Use New key to "
    "replace its key.",
    ConnectVerdict.NOT_CONNECTED: "This service is not connected to this project. Use Connect first.",
    ConnectVerdict.NEEDS_PASSKEY: "Confirm with Windows Hello to continue.",
    ConnectVerdict.PASSKEY_FAILED: "Windows Hello did not confirm this exact change, so nothing was saved.",
    ConnectVerdict.KEY_REFUSED: "The key was not saved.",
    ConnectVerdict.WRITE_WENT_THROUGH: "The key was not saved.",
    ConnectVerdict.NEEDS_ATTESTATION: "This service does not let us test that a key cannot change things. "
    "Confirm you made the key with only the read permissions listed, then try again.",
    ConnectVerdict.NO_KEY_TO_REPLACE: "This service has no key to replace. To watch other addresses, "
    "disconnect it, then connect it again with the new ones.",
}
KEYLESS_SAYS = (
    "Connected. This service needs no key: it only asks the addresses you gave whether they answer."
)


@dataclass(frozen=True)
class ConnectPlan:
    """What the core needs to connect one connector: manifest block, ``connect.py``, host, key header.

    ``host`` is the first host in the manifest's ``egress`` (the vendor's API);
    ``key_headers`` puts the key in the header the vendor reads (``Authorization:
    Bearer ...``, ``X-Api-Key``). Built by the wiring from the registry and the plugin.
    """

    connector: str
    spec: ConnectSpec
    connectable: Connectable
    host: str
    key_headers: Callable[[SecretStr], Mapping[str, SecretStr]] = field(repr=False, default=lambda _: {})
    # Why an address a ``public`` setting names may not be fetched (``core.net.public_url_problem``), or
    # ``None`` if it is a public https address. Needed by a plan whose settings name addresses to fetch.
    address_check: AddressCheck | None = field(default=None, repr=False)


class Sealer(Protocol):
    """Seals a key for one slot without storing it (the broker's ``KeySealer`` in real use)."""

    def seal(
        self, slot: SlotKey, secret: SecretStr, *, expires_at: datetime | None, access: Access
    ) -> SealedRow:
        """``secret`` sealed for ``slot``."""
        ...


Plans = Callable[[str], ConnectPlan | None]
# A probe client for one plan and key: ``net.ProbeClient(plan.host, routes=..., secret_headers=...)``.
# ``routes`` are the connect block's probe routes filled from this connection's settings
# (``ConnectSpec.probe_routes``): the client may send those, and nothing else.
ProbeOpener = Callable[[ConnectPlan, SecretStr, tuple[str, ...]], AbstractAsyncContextManager[ProbeHttp]]


class AttemptLimiter:
    """At most ``limit`` connect attempts per tenant in any ``window`` (in memory, per process).

    Shared by every workspace's control, so the limit is the tenant's, not a project's.
    """

    def __init__(self, limit: int = MAX_ATTEMPTS, window: timedelta = ATTEMPT_WINDOW) -> None:
        self._limit = limit
        self._window = window
        self._seen: dict[UUID, deque[datetime]] = {}

    def allow(self, tenant_id: UUID, now: datetime) -> bool:
        """Count one attempt and say whether it may go ahead (one refused is not counted)."""
        seen = self._seen.setdefault(tenant_id, deque())
        while seen and now - seen[0] >= self._window:
            seen.popleft()
        if len(seen) >= self._limit:
            return False
        seen.append(now)
        return True


@dataclass(frozen=True)
class ConnectOutcome:
    """What a connect or key change came to, in plain words; ``key``: the probes' verdict, if they ran."""

    verdict: ConnectVerdict
    says: str
    key: KeyVerdict | None = None

    @property
    def alarm(self) -> bool:
        """Whether the write probe went through: the owner must check the service at once."""
        return self.key is not None and self.key.alarm


def _short(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:_HASH_CHARS]


def settings_print(settings: Mapping[str, SettingValue]) -> str:
    """A short fingerprint of the settings, in a fixed order (the same settings always give the same one)."""
    plain = {name: value if isinstance(value, str) else list(value) for name, value in settings.items()}
    return _short(json.dumps(plain, sort_keys=True, separators=(",", ":"), ensure_ascii=True))


def connect_purpose(  # noqa: PLR0913  # what is connected, then two words the passkey signs too
    workspace_id: UUID,
    connector: str,
    settings: Mapping[str, SettingValue],
    key: SecretStr,
    *,
    attested: bool = False,
    saved: bool = False,
) -> str:
    """The challenge's purpose for connecting ``key`` with ``settings``: its signature fits nothing else.

    With ``attested`` (the owner confirmed the key has only the read permissions listed, for a
    service that allows no write probe) the purpose ends ``:attested``, so the passkey signs that too.
    With ``saved`` (the key is one already saved on this server, never pasted) it ends ``:saved``.
    """
    purpose = (
        f"step:conn:{workspace_id}:{connector}:{settings_print(settings)}:{_short(key.get_secret_value())}"
    )
    purpose = f"{purpose}:attested" if attested else purpose
    return f"{purpose}:saved" if saved else purpose


def keyless_purpose(workspace_id: UUID, connector: str, settings: Mapping[str, SettingValue]) -> str:
    """The challenge's purpose for connecting a service with no key with ``settings`` (what it will fetch).

    Ends ``:keyless`` in place of a key's hash, so it can never sign connecting a key.
    """
    return f"step:conn:{workspace_id}:{connector}:{settings_print(settings)}:keyless"


def key_problem(spec: ConnectSpec, key: SecretStr) -> str | None:
    """Why ``key`` cannot be this connector's key, in plain words (never quoting it); else ``None``."""
    raw = key.get_secret_value()
    if len(raw) < MIN_KEY_CHARS:
        return "the key is too short"
    if not raw.isascii() or not raw.isprintable() or " " in raw:
        return "the key holds spaces or characters that are not part of a key"
    if (said := spec.key_refused(raw)) is not None:  # a kind of key the manifest refuses in its own words
        return said
    if not spec.key_matches(raw):
        return f"this is not a {spec.key_label}: check the Connect guide for the kind of key to make"
    return None


def settings_problem(  # noqa: PLR0911  # one return per reason, read top to bottom
    spec: ConnectSpec, settings: Mapping[str, SettingValue], key: SecretStr
) -> tuple[ConnectVerdict, str] | None:
    """Why ``settings`` cannot be used, as a verdict and plain words; ``None`` if they are fine."""
    raw = key.get_secret_value()
    kinds = {setting.name: setting for setting in spec.settings}
    for name, value in settings.items():
        setting = kinds.get(name)
        if setting is None:
            return ConnectVerdict.BAD_SETTINGS, "one of the settings is not one this service has"
        values = _values(value, list_kind=setting.kind == "list")
        if values is None:
            return ConnectVerdict.BAD_SETTINGS, f"{setting.label} is not in the expected form"
        for item in values:
            if contains_secret(item) or (raw and raw in item):
                return ConnectVerdict.SECRET_IN_SETTINGS, f"{setting.label} looks like a key or password"
            if (why := spec.setting_problem(name, item)) is not None:
                return ConnectVerdict.BAD_SETTINGS, why
    for setting in spec.settings:
        if setting.required and not settings.get(setting.name):
            return ConnectVerdict.BAD_SETTINGS, f"{setting.label} is needed"
    try:
        check_settings(_stored(settings))
    except (TypeError, ValueError):
        return ConnectVerdict.BAD_SETTINGS, "the settings are too long"
    return None


async def public_problem(plan: ConnectPlan, settings: Mapping[str, SettingValue]) -> str | None:
    """Why an address a ``public`` setting names may not be fetched (plain words); ``None`` if all are public.

    Each address goes through the plan's ``address_check`` (https, a name not an IP number, every
    address it points to on the public internet). Run after :func:`settings_problem`, so each value
    already has the right shape. A plan with such settings but no check refuses them all.
    """
    for setting in plan.spec.settings:
        if not setting.public or setting.name not in settings:
            continue
        values = _values(settings[setting.name], list_kind=setting.kind == "list") or []
        if values and plan.address_check is None:
            return f"{setting.label} cannot be checked here, so it is not watched"
        for value in values:
            if plan.address_check is not None and (why := await plan.address_check(value)) is not None:
                return f"{setting.label}: {why}"
    return None


def _values(value: object, *, list_kind: bool) -> list[str] | None:
    """The setting's text values, or ``None`` if it is not the kind the manifest asks for."""
    if not list_kind:
        return [value] if isinstance(value, str) else None
    if isinstance(value, str) or not isinstance(value, Sequence) or len(value) > MAX_LIST_ITEMS:
        return None
    items = list(value)
    return items if all(isinstance(item, str) for item in items) else None


def _stored(settings: Mapping[str, SettingValue]) -> dict[str, str | list[str]]:
    return {name: value if isinstance(value, str) else list(value) for name, value in settings.items()}


def _for_probe(settings: Mapping[str, SettingValue]) -> dict[str, str | tuple[str, ...]]:
    return {name: value if isinstance(value, str) else tuple(value) for name, value in settings.items()}


def probe_codes(read: ProbeResult, write: ProbeResult) -> list[str]:
    """The connection's probe codes: each probe's verdict and http status (never the vendor's words).

    A write that could not be tested is ``probe.write_unverified`` alone (nothing was sent).
    """
    return [
        code
        for result in (read, write)
        for code in (
            (WRITE_UNVERIFIED,)
            if result.verdict is ProbeVerdict.UNVERIFIED
            else (
                f"probe.{result.probe.value}.{result.verdict.value}",
                f"probe.{result.probe.value}.http_{result.status if result.status is not None else 'none'}",
            )
        )
    ]


async def recheck_probe(
    plan: ConnectPlan, settings: Mapping[str, SettingValue], key: SecretStr, opener: ProbeOpener
) -> ProbeResult:
    """The daily re-check of a connected key (the connector manager's ``recheck`` in real use).

    The write probe again; for a service that allows no write probe, the read probe
    instead (writes stay unverified). No answer, or a route that cannot be filled,
    gives an ``unexpected`` result, never an exception.
    """
    kind = ProbeKind.WRITE if plan.spec.write_provable else ProbeKind.READ
    given = _for_probe(settings)
    try:
        routes = plan.spec.probe_routes(given)
    except ValueError:
        return probe_failed(kind, "connect.bad_route")
    try:
        async with opener(plan, key, routes) as http:
            if kind is ProbeKind.WRITE:
                return await _every_write(plan, given, http, routes)
            return await _probe(kind, plan.connectable.read_probe(http, given))
    except SourceError as exc:
        return probe_failed(kind, exc.reason_code)


class _Writes:
    """The probe client as a connector sees it, noting each write probe's route and status for the core."""

    def __init__(self, http: ProbeHttp) -> None:
        self._http = http
        self.seen: list[tuple[str, int]] = []

    async def probe(
        self,
        method: ProbeMethod,
        path: str,
        *,
        params: Mapping[str, str],
        body: Mapping[str, object] | None,
    ) -> ProbeAnswer:
        answer = await self._http.probe(method, path, params=params, body=body)
        if method == "POST":
            self.seen.append((path, answer.status))
        return answer


async def _every_write(
    plan: ConnectPlan, given: ConnectSettings, http: ProbeHttp, routes: tuple[str, ...]
) -> ProbeResult:
    """The write probe's result, held by the core to "refused on **every** declared write route".

    A connector whose manifest lists several write routes (``write_probes``) sends them one by one and
    stops at the first that is not refused. The core does not take its word for it: "refused as
    expected" stands only if every declared route was sent and every answer was a permission refusal
    (401 or 403). Otherwise the first answer that was not decides (2xx, 400, 409, 422: the key can
    write; anything else proves nothing), and a route never sent proves nothing either.
    """
    noted = _Writes(http)
    result = await _probe(ProbeKind.WRITE, plan.connectable.write_probe(noted, given))
    if result.verdict is not ProbeVerdict.REFUSED_AS_EXPECTED:
        return result
    for _, status in noted.seen:
        if status not in REFUSAL_STATUSES:
            return judge_write(status, None, WriteRefusal(statuses=REFUSAL_STATUSES))
    declared = {route.partition(" ")[2] for route in routes if route.startswith("POST ")}
    if not declared <= {path for path, _ in noted.seen}:
        return probe_failed(ProbeKind.WRITE, "connect.write_probes_incomplete")
    return result


class ConnectorControl:
    """One workspace's connector connections: connect, new key, disconnect, remove."""

    def __init__(  # noqa: PLR0913  # the store, where, and each part handed in
        self,
        db: Database,
        tenant_id: UUID,
        workspace_id: UUID,
        *,
        project: str,
        plans: Plans,
        opener: ProbeOpener,
        limiter: AttemptLimiter,
        sealer: Sealer | None,
        passkeys: StepUp | None,
    ) -> None:
        # The workspace was chosen at a door (the API's address, checked against the database's list).
        self._scope = db.scoped(tenant_id, workspace_id)
        self._connections = Connections(self._scope)
        self._ledger = Ledger(db, tenant_id)
        self._tenant = tenant_id
        self._workspace = workspace_id
        self._project = project
        self._plans = plans
        self._opener = opener
        self._limiter = limiter
        self._sealer = sealer
        self._passkeys = passkeys
        self._log = get_logger("agentzaaheen.connections")

    async def connections(self) -> list[ConnectionRow]:
        """The workspace's connections that are not removed (nothing secret)."""
        return await self._connections.list_for_workspace()

    async def key_ends(self, rows: Sequence[ConnectionRow]) -> dict[str, datetime | None]:
        """When the key of each connection in ``rows`` that has one ends, by connector.

        Read from the sealed slot's plain facts; the key is never opened. A
        connection whose key is gone (disconnected) is left out.
        """
        sealed = SealedSecrets(self._scope)
        ends: dict[str, datetime | None] = {}
        for row in rows:
            if row.status not in _WORKING:
                continue
            slot = SlotKey(self._tenant, self._workspace, row.connector, KEY_NAME, ENVIRONMENT)
            found = await sealed.get(slot)
            if found is not None:
                ends[row.connector] = found.expires_at
        return ends

    async def connect_options(
        self,
        connector: str,
        settings: Mapping[str, SettingValue],
        key: SecretStr,
        *,
        attested: bool = False,
        saved: bool = False,
    ) -> dict[str, object]:
        """Options for Windows Hello to sign connecting exactly ``key`` with ``settings``, if allowed.

        ``saved``: ``key`` is one already saved on this server (handed in by the server, never pasted).
        """
        return await self._options("connect", connector, settings, key, attested=attested, saved=saved)

    async def rotate_options(
        self,
        connector: str,
        key: SecretStr,
        settings: Mapping[str, SettingValue] | None = None,
        *,
        attested: bool = False,
    ) -> dict[str, object]:
        """Options for Windows Hello to sign giving ``connector`` exactly this new key (and settings)."""
        return await self._options("rotate", connector, settings, key, attested=attested)

    async def connect(  # noqa: PLR0913  # the connection, the signature, who, where, when, an end date
        self,
        connector: str,
        settings: Mapping[str, SettingValue],
        key: SecretStr,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        channel: Channel,
        now: datetime,
        expires_at: datetime | None = None,
        attested: bool = False,
        saved: bool = False,
    ) -> ConnectOutcome:
        """Connect ``connector`` with ``key`` once Windows Hello signed and the probes proved it read-only.

        ``attested``: the owner confirmed the key has only the read permissions listed. Needed (and
        only counted) for a service that allows no write probe (``write_probe: unavailable``).
        ``saved``: ``key`` is one already saved on this server, handed in by the server itself; only
        the owner may use it (an admin may paste a key of their own, never use the owner's).
        """
        return await self._attempt(
            "connect", connector, settings, key, credential, principal=principal, channel=channel, now=now,
            expires_at=expires_at, attested=attested, saved=saved,
        )  # fmt: skip

    async def rotate(  # noqa: PLR0913  # the connection, the signature, who, where, when, settings, end date
        self,
        connector: str,
        key: SecretStr,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        channel: Channel,
        now: datetime,
        settings: Mapping[str, SettingValue] | None = None,
        expires_at: datetime | None = None,
        attested: bool = False,
    ) -> ConnectOutcome:
        """Give a connection a new key; the old one serves until the new one passed (None: settings kept)."""
        return await self._attempt(
            "rotate", connector, settings, key, credential, principal=principal, channel=channel, now=now,
            expires_at=expires_at, attested=attested,
        )  # fmt: skip

    async def import_key(  # noqa: PLR0913  # the connection, then who, when and the owner's word
        self,
        connector: str,
        settings: Mapping[str, SettingValue],
        key: SecretStr,
        *,
        actor: str,
        now: datetime,
        attested: bool = False,
    ) -> ConnectOutcome:
        """Import a key we already held outside the vault (an env var or a systemd credential) (F21 slice 7).

        The caller has already allowed the whole import: on the laptop one Windows Hello
        touch signed the list (:func:`~agentzaaheen.core.policy.connection_import.import_purpose`,
        actor ``user:<uuid>``); on our server it is the one-time import from systemd
        credentials, the accepted exception, audited as ``system:server-import``. Every
        other step is a connect's: the key's shape, the settings, both probes (or the
        owner's word for a service with no write probe), then sealed with its connection
        and its audit entry (``connections.import``) in one transaction. A service already
        connected to the project is left alone (``already_connected``).
        """
        if actor != SERVER_IMPORT and not is_person(actor):
            raise ValueError(
                "only a person allowed by the import or the server's one-time import may import a key"
            )
        checked = await self._checked("connect", connector, settings, key, attested=attested)
        if isinstance(checked, _Why):
            return await self._refused(IMPORT_ACTION, checked.verdict, actor, connector, now, why=checked.why)
        if self._sealer is None:
            return await self._refused(IMPORT_ACTION, ConnectVerdict.NO_VAULT, actor, connector, now)
        plan, chosen = checked
        say(self._log, "connector_connect_started", source=connector, project=self._project, actor=actor)
        read, write = await self._probes(plan, chosen, key)
        verdict = judge_key(read, write, attested=attested, attest_rest=plan.spec.attest == "required")
        self._said_probes(connector, verdict)
        if not verdict.accepted:
            outcome = ConnectVerdict.WRITE_WENT_THROUGH if verdict.alarm else ConnectVerdict.KEY_REFUSED
            await self._audit(IMPORT_ACTION, outcome, actor, connector, now, key=verdict)
            return ConnectOutcome(outcome, verdict.says, verdict)
        return await self._store(
            "connect", plan, chosen, key, verdict, actor=actor, now=now, expires_at=None, action=IMPORT_ACTION
        )

    async def disconnect(
        self, connector: str, *, principal: Principal, channel: Channel, now: datetime
    ) -> ConnectOutcome:
        """Stop reading: delete the sealed key, keep the settings. No passkey (it only takes power away)."""
        return await self._take_away(connector, "disconnected", principal=principal, channel=channel, now=now)

    async def remove(
        self, connector: str, *, principal: Principal, channel: Channel, now: datetime
    ) -> ConnectOutcome:
        """End the connection for good: delete the sealed key; its row stays as history. No passkey."""
        return await self._take_away(connector, "removed", principal=principal, channel=channel, now=now)

    # ---- the steps ------------------------------------------------------------------------------

    async def _options(  # noqa: PLR0913  # what, whether the owner attested it, and where the key is
        self,
        intent: Intent,
        connector: str,
        settings: Mapping[str, SettingValue] | None,
        key: SecretStr,
        *,
        attested: bool,
        saved: bool = False,
    ) -> dict[str, object]:
        checked = await self._checked(intent, connector, settings, key, attested=attested)
        if isinstance(checked, _Why):
            raise PasskeyError(checked.verdict.value)
        plan, chosen = checked
        if self._passkeys is None or (self._sealer is None and not plan.spec.keyless):
            raise PasskeyError(ConnectVerdict.NO_VAULT.value)
        purpose = self._purpose(plan, chosen, key, attested=attested, saved=saved)
        return await self._passkeys.step_up_options(purpose)

    def _purpose(
        self,
        plan: ConnectPlan,
        settings: Mapping[str, SettingValue],
        key: SecretStr,
        *,
        attested: bool,
        saved: bool = False,
    ) -> str:
        """What Windows Hello signs: this key and settings, or (with no key) these settings alone."""
        if plan.spec.keyless:
            return keyless_purpose(self._workspace, plan.connector, settings)
        return connect_purpose(self._workspace, plan.connector, settings, key, attested=attested, saved=saved)

    async def _attempt(  # noqa: PLR0911, PLR0913  # one return per reason; what, signature, who, where, when
        self,
        intent: Intent,
        connector: str,
        settings: Mapping[str, SettingValue] | None,
        key: SecretStr,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        channel: Channel,
        now: datetime,
        expires_at: datetime | None,
        attested: bool,
        saved: bool = False,
    ) -> ConnectOutcome:
        operation = Operation.CONNECT_CONNECTOR if intent == "connect" else Operation.ROTATE_CONNECTOR_KEY
        actor = principal.actor
        action = SAVED_ACTION if saved else f"connections.{intent}"
        # Would a fresh passkey let this role do it from here? If not, nothing else is looked at.
        if not _may(principal, operation, channel, now, saved=saved):
            return await self._refused(action, ConnectVerdict.NOT_ALLOWED, actor, connector, now)
        if credential is None:
            return ConnectOutcome(ConnectVerdict.NEEDS_PASSKEY, _SAYS[ConnectVerdict.NEEDS_PASSKEY])
        if not self._limiter.allow(self._tenant, now):
            return await self._refused(action, ConnectVerdict.RATE_LIMITED, actor, connector, now)
        if expires_at is not None and (expires_at.tzinfo is None or expires_at <= now):
            return await self._refused(action, ConnectVerdict.BAD_EXPIRY, actor, connector, now)
        checked = await self._checked(intent, connector, settings, key, attested=attested)
        if isinstance(checked, _Why):
            return await self._refused(action, checked.verdict, actor, connector, now, why=checked.why)
        plan, chosen = checked
        if self._passkeys is None or (self._sealer is None and not plan.spec.keyless):
            return await self._refused(action, ConnectVerdict.NO_VAULT, actor, connector, now)
        purpose = self._purpose(plan, chosen, key, attested=attested, saved=saved)
        signed = await self._passkeys.step_up(purpose, credential, by=principal)
        if signed is None:
            return await self._refused(action, ConnectVerdict.PASSKEY_FAILED, actor, connector, now)
        if not _may(principal, operation, channel, signed, saved=saved):
            return await self._refused(action, ConnectVerdict.NOT_ALLOWED, actor, connector, now)
        if plan.spec.keyless:  # nothing to prove and nothing to seal: the signed settings are the change
            return await self._store_keyless(plan, chosen, actor=actor, now=now)
        if saved:
            say(self._log, "connector_saved_key_used", source=connector, project=self._project, actor=actor)
        say(self._log, "connector_connect_started", source=connector, project=self._project, actor=actor)
        read, write = await self._probes(plan, chosen, key)
        verdict = judge_key(read, write, attested=attested, attest_rest=plan.spec.attest == "required")
        self._said_probes(connector, verdict)
        if not verdict.accepted:
            outcome = ConnectVerdict.WRITE_WENT_THROUGH if verdict.alarm else ConnectVerdict.KEY_REFUSED
            await self._audit(action, outcome, actor, connector, now, key=verdict)
            return ConnectOutcome(outcome, verdict.says, verdict)
        return await self._store(
            intent, plan, chosen, key, verdict, actor=actor, now=now, expires_at=expires_at, action=action
        )

    async def _checked(  # noqa: PLR0911  # one return per reason, read top to bottom
        self,
        intent: Intent,
        connector: str,
        settings: Mapping[str, SettingValue] | None,
        key: SecretStr,
        *,
        attested: bool,
    ) -> tuple[ConnectPlan, Mapping[str, SettingValue]] | _Why:
        """The plan and the settings to use, or why not (all checked before anything is sent)."""
        plan = self._plans(connector)
        if plan is None or plan.connector != connector:
            return _Why(ConnectVerdict.UNKNOWN_CONNECTOR)
        applies = plan.spec.applies_to
        if applies != "any" and self._project not in applies:
            return _Why(ConnectVerdict.NOT_FOR_PROJECT)
        if plan.spec.keyless:
            if key.get_secret_value():
                return _Why(ConnectVerdict.BAD_KEY, "this service needs no key: leave the key empty")
            if intent == "rotate":
                return _Why(ConnectVerdict.NO_KEY_TO_REPLACE)
        elif (problem := key_problem(plan.spec, key)) is not None:
            return _Why(ConnectVerdict.BAD_KEY, problem)
        elif plan.spec.needs_attestation and not attested:
            return _Why(ConnectVerdict.NEEDS_ATTESTATION, plan.spec.unverified_reason)
        row = await self._connections.get(connector)
        working = row is not None and row.status in _WORKING
        if intent == "connect" and working:
            return _Why(ConnectVerdict.ALREADY_CONNECTED)
        if intent == "rotate" and (row is None or not working):
            return _Why(ConnectVerdict.NOT_CONNECTED)
        kept = _kept(row.settings) if row is not None else {}
        chosen: Mapping[str, SettingValue] = kept if settings is None else settings
        if (bad := settings_problem(plan.spec, chosen, key)) is not None:
            return _Why(*bad)
        if (far := await public_problem(plan, chosen)) is not None:
            return _Why(ConnectVerdict.BAD_SETTINGS, far)
        return plan, chosen

    async def _probes(
        self, plan: ConnectPlan, settings: Mapping[str, SettingValue], key: SecretStr
    ) -> tuple[ProbeResult, ProbeResult]:
        """Run the read probe, then the write probe, through a client that can send only those two."""
        given = _for_probe(settings)
        try:
            routes = plan.spec.probe_routes(given)
        except ValueError:  # the settings were checked first, so this is a manifest or connector mistake
            return probe_failed(ProbeKind.READ, "connect.bad_route"), probe_failed(
                ProbeKind.WRITE, "connect.bad_route"
            )
        try:
            async with self._opener(plan, key, routes) as http:
                read = await _probe(ProbeKind.READ, plan.connectable.read_probe(http, given))
                if plan.spec.write_provable:
                    write = await _every_write(plan, given, http, routes)
                else:  # the vendor allows no harmless write: nothing is sent
                    write = write_unverified()
        except SourceError as exc:  # the client could not be made or closed: nothing proven
            failed = exc.reason_code
            return probe_failed(ProbeKind.READ, failed), probe_failed(ProbeKind.WRITE, failed)
        return read, write

    async def _store(  # noqa: PLR0913  # what was proven, then who, when and an end date
        self,
        intent: Intent,
        plan: ConnectPlan,
        settings: Mapping[str, SettingValue],
        key: SecretStr,
        verdict: KeyVerdict,
        *,
        actor: str,
        now: datetime,
        expires_at: datetime | None,
        action: str | None = None,
    ) -> ConnectOutcome:
        """Seal the key, connect and audit, all in one transaction (the probes have passed)."""
        if self._sealer is None:  # checked before the probes; never sealed without the vault
            raise RuntimeError("the vault is not ready, so no key is sealed")
        ends = verdict.read.key_expires_at or expires_at or now + timedelta(days=self._default_days(plan))
        slot = SlotKey(self._tenant, self._workspace, plan.connector, KEY_NAME, ENVIRONMENT)
        sealed = self._sealer.seal(slot, key, expires_at=ends, access="read_only")
        action = action or f"connections.{intent}"
        draft = self._draft(action, ConnectVerdict.DONE, actor, plan.connector, now, key=verdict)
        done = await self._connections.connect_sealed(
            plan.connector,
            key=sealed,
            settings=_stored(settings),
            probe_codes=probe_codes(verdict.read, verdict.write),
            probed_at=now,
            by=actor,
            at=now,
            audit=self._ledger.chained(draft),
        )
        self._said_decision(action, ConnectVerdict.DONE, actor, plan.connector)
        if done == "rotated":
            say(self._log, "connector_rotated", source=plan.connector, project=self._project, actor=actor)
        else:
            say(self._log, "connector_connected", source=plan.connector, project=self._project, actor=actor)
        return ConnectOutcome(ConnectVerdict.DONE, verdict.says, verdict)

    async def _store_keyless(
        self, plan: ConnectPlan, settings: Mapping[str, SettingValue], *, actor: str, now: datetime
    ) -> ConnectOutcome:
        """Connect a service with no key: the settings, the connection and the audit, in one transaction.

        Nothing is sealed (there is no key) and no probe is sent; Windows Hello signed these settings.
        """
        action = "connections.connect"
        public = any(setting.public for setting in plan.spec.settings)
        codes = [KEYLESS_CODE, PUBLIC_CODE] if public else [KEYLESS_CODE]
        draft = self._draft(action, ConnectVerdict.DONE, actor, plan.connector, now)
        await self._connections.connect_plain(
            plan.connector,
            settings=_stored(settings),
            probe_codes=codes,
            probed_at=now,
            by=actor,
            at=now,
            audit=self._ledger.chained(draft),
        )
        self._said_decision(action, ConnectVerdict.DONE, actor, plan.connector)
        say(self._log, "connector_connected_keyless", source=plan.connector, project=self._project,
            actor=actor)  # fmt: skip
        return ConnectOutcome(ConnectVerdict.DONE, KEYLESS_SAYS)

    async def _take_away(
        self,
        connector: str,
        status: Literal["disconnected", "removed"],
        *,
        principal: Principal,
        channel: Channel,
        now: datetime,
    ) -> ConnectOutcome:
        operation = Operation.DISCONNECT_CONNECTOR if status == "disconnected" else Operation.REMOVE_CONNECTOR
        action = "connections.disconnect" if status == "disconnected" else "connections.remove"
        actor = principal.actor
        if not authorize(principal.role, operation, channel, step_up_at=None, now=now).allowed:
            return await self._refused(action, ConnectVerdict.NOT_ALLOWED, actor, connector, now)
        if _shown(connector) != connector:
            return await self._refused(action, ConnectVerdict.NOT_CONNECTED, actor, connector, now)
        slot = SlotKey(self._tenant, self._workspace, connector, KEY_NAME, ENVIRONMENT)
        draft = self._draft(action, ConnectVerdict.DONE, actor, connector, now)
        taken = await self._connections.take_away(
            connector, status, slot=slot, by=actor, at=now, audit=self._ledger.chained(draft)
        )
        if not taken:
            return await self._refused(action, ConnectVerdict.NOT_CONNECTED, actor, connector, now)
        self._said_decision(action, ConnectVerdict.DONE, actor, connector)
        if status == "disconnected":
            say(self._log, "connector_disconnected", source=connector, project=self._project, actor=actor)
        else:
            say(self._log, "connector_removed", source=connector, project=self._project, actor=actor)
        return ConnectOutcome(ConnectVerdict.DONE, _SAYS[ConnectVerdict.DONE])

    # ---- what is said and kept ------------------------------------------------------------------

    def _default_days(self, plan: ConnectPlan) -> int:
        expiry = plan.spec.expiry
        if expiry is not None and expiry.kind == "default" and expiry.days is not None:
            return expiry.days
        return DEFAULT_KEY_DAYS

    def _said_probes(self, connector: str, verdict: KeyVerdict) -> None:
        good = {ProbeKind.READ: ProbeVerdict.PASSED, ProbeKind.WRITE: ProbeVerdict.REFUSED_AS_EXPECTED}
        for result in (verdict.read, verdict.write):
            if result.verdict is good[result.probe]:
                say(self._log, "connector_probe_passed", kind=result.probe.value, source=connector,
                    project=self._project, status=result.status, verdict=result.verdict.value)  # fmt: skip
        if verdict.write_unverified:
            say(self._log, "connector_write_unverified", source=connector, project=self._project)
        if verdict.accepted:
            return
        failed = verdict.read if verdict.reason in _READ_REASONS else verdict.write
        say(self._log, "connector_probe_refused", source=connector, project=self._project,
            reason=verdict.reason.value, kind=failed.probe.value, status=failed.status or "none",
            code=failed.code or "no code")  # fmt: skip
        if verdict.alarm:
            say(self._log, "connector_write_went_through", source=connector, project=self._project,
                status=verdict.write.status)  # fmt: skip

    def _said_decision(self, action: str, verdict: ConnectVerdict, actor: str, connector: str) -> None:
        say(self._log, "connections_decided", action=action, actor=actor, source=_shown(connector),
            project=self._project, verdict=verdict.value)  # fmt: skip

    async def _refused(  # noqa: PLR0913  # each is a separate audit field
        self,
        action: str,
        verdict: ConnectVerdict,
        actor: str,
        connector: str,
        now: datetime,
        *,
        why: str | None = None,
    ) -> ConnectOutcome:
        """Audit a refusal that came before any probe, and say it plainly. Nothing was sent or stored."""
        await self._audit(action, verdict, actor, connector, now)
        says = _SAYS[verdict] if why is None else f"{_SAYS[verdict]} ({why[0].upper()}{why[1:]}.)"
        return ConnectOutcome(verdict, says)

    async def _audit(  # noqa: PLR0913  # each is a separate audit field
        self,
        action: str,
        verdict: ConnectVerdict,
        actor: str,
        connector: str,
        now: datetime,
        *,
        key: KeyVerdict | None = None,
    ) -> None:
        self._said_decision(action, verdict, actor, connector)
        await self._ledger.record(self._draft(action, verdict, actor, connector, now, key=key))

    def _draft(  # noqa: PLR0913  # each is a separate audit field
        self,
        action: str,
        verdict: ConnectVerdict,
        actor: str,
        connector: str,
        now: datetime,
        *,
        key: KeyVerdict | None = None,
    ) -> AuditDraft:
        details: dict[str, str | int | bool | None] = {"verdict": verdict.value, "project": self._project}
        if key is not None:
            details |= {
                "key_reason": key.reason.value,
                "read_status": key.read.status,
                "read_code": key.read.code,
                "write_status": key.write.status,
                "write_code": key.write.code,
                "write_unverified": key.write.verdict is ProbeVerdict.UNVERIFIED,
                # The probes proved writes refused on the listed routes; the rest rests on the owner's word.
                "write_attested_for_rest": key.reason is KeyReason.ACCEPTED_PROVEN_AND_ATTESTED,
                "alarm": key.alarm,
            }
        return AuditDraft(
            at=now,
            actor=actor,
            action=action,
            outcome=AuditOutcome.ALLOW if verdict is ConnectVerdict.DONE else AuditOutcome.DENY,
            reason_code=verdict.value,
            correlation_id=uuid4(),
            project_id=self._workspace,
            target_ref=f"connector:{_shown(connector)}",
            details=details,
        )


def _may(principal: Principal, operation: Operation, channel: Channel, at: datetime, *, saved: bool) -> bool:
    """Whether ``principal`` may do ``operation`` from ``channel`` with a passkey signed at ``at``.

    With ``saved`` (a key already saved on this server) they must also be allowed to change the
    service keys themselves: the owner alone. An admin may paste a key of their own, never use the owner's.
    """
    if not authorize(principal.role, operation, channel, step_up_at=at, now=at).allowed:
        return False
    if not saved:
        return True
    return authorize(principal.role, Operation.EDIT_TENANT_SETTINGS, channel, step_up_at=at, now=at).allowed


@dataclass(frozen=True)
class _Why:
    """A refusal with its plain reason."""

    verdict: ConnectVerdict
    why: str | None = None


def _kept(stored: Mapping[str, object]) -> dict[str, SettingValue]:
    """A connection's stored settings, as settings again (anything odd is dropped and then checked)."""
    out: dict[str, SettingValue] = {}
    for name, value in stored.items():
        if isinstance(value, str):
            out[name] = value
        elif isinstance(value, list) and all(isinstance(item, str) for item in value):
            out[name] = tuple(value)
    return out


def _shown(connector: str) -> str:
    """The connector id as it may be logged: a usable id, or a placeholder."""
    try:
        return check_connector(connector)
    except ValueError:
        return "(not a usable id)"


async def _probe(kind: ProbeKind, call: Awaitable[ProbeResult]) -> ProbeResult:
    """One probe's result; no answer, or a connector mistake, counts as proving nothing."""
    try:
        result = await call
    except SourceError as exc:
        return probe_failed(kind, exc.reason_code)
    except ValueError:  # a connector built a result its rules refuse
        return probe_failed(kind, "connect.probe_error")
    if result.probe is not kind:
        return probe_failed(kind, "connect.probe_mixed_up")
    return result
