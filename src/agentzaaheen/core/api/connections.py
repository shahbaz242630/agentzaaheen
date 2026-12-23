"""The Customize page's Connectors: connect a service to a project with a read-only key (F21 slice 6).

``GET /api/connections`` lists, for each project, every service that can be
connected to it (the registry's ``connect:`` blocks) and how each stands:
``not_connected``, ``live``, ``failing``, ``refused_now_writes`` or
``disconnected``, with its last read, its last probe codes and its key's end
date. Never a key, never a piece of one.

``GET /api/connections/{slug}/{connector}/guide`` says how to make the key:
the steps, a link to the vendor's page, the exact read permissions to tick,
the settings to fill in, and what the key looks like.

``POST .../options`` gives Windows Hello options that sign exactly this change
(``step:conn:{workspace}:{connector}:{settings hash}:{key hash}``, made by
:class:`~agentzaaheen.core.policy.ConnectorControl`), so the signature fits no
other key, settings, service or project. ``POST .../connect`` and
``POST .../rotate`` then send the settings, the key and the signed answer; the
key is a ``SecretStr``, never echoed, logged or sent back. The answer is the
probes' results in plain words and the verdict: a key that is not proven
read-only is not saved. ``POST .../disconnect`` and ``POST .../remove`` need no
passkey (they only take power away).

A connect may instead ask for the key **already saved on this server**
(``use_saved_key``, with the key left empty): the Healthchecks read key the
Monitoring agent uses, or, for GitHub, the key of another project's connection
that covers the repository saved for this one. The guide says whether one is
saved for this project (``saved_key``, never the key). The server picks the key
up itself (:class:`SavedKeys`), so it never passes through the browser;
everything after is a connect's (Windows Hello, both probes, the sealing, the
audit), and only the owner may do it.
``connect.no_saved_key`` says none is saved.

Every refusal is a plain code ``connect.*`` the page explains (the policy's
``connections.*`` verdicts, renamed for the page). One
:class:`~agentzaaheen.core.policy.AttemptLimiter` serves every project of the
app, so the limit of tries is the tenant's, not a project's. All of it as the
signed-in owner, from our own page only (``refuse_foreign``).
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal, NamedTuple, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Path
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr

from agentzaaheen.core.api.agents import StepUpOptions
from agentzaaheen.core.api.assignments import AssignmentsDesk, assignment_routes
from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.workspaces import InWorkspace, WorkspaceDirectory
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import (
    AttemptLimiter,
    Channel,
    ConnectorControl,
    ConnectOutcome,
    ConnectPlan,
    ConnectVerdict,
    Operation,
    Principal,
    may_on_dashboard,
)
from agentzaaheen.core.policy.connections import ProbeOpener, Sealer
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.email_connect import CALLBACK_PATH, RECONNECT_CODE, MailStatus, OAuthVerdict
from agentzaaheen.core.registry.connectors import ConnectSpec
from agentzaaheen.core.sdk import ProbeKind, ProbeResult, ProbeVerdict, SourceError, get_logger, say
from agentzaaheen.core.store import ConnectionRow, Database, StoreError, WorkspaceRow

if TYPE_CHECKING:
    from agentzaaheen.core.api.connection_import import KeyImports
    from agentzaaheen.core.api.email_connect import OAuthDesk

CONNECTOR = r"^[a-z][a-z0-9_-]{0,63}$"
MAX_SETTINGS = 8
MAX_SETTING_CHARS = 2_000
MAX_LIST_ITEMS = 20
MAX_WHY_CHARS = 200  # the page drops a reason longer than this
_PREFIX_STOP = re.compile(r"[\\.^$*+?()\[\]{}|]")
_MIN_PREFIX = 2

type Shown = Literal["not_connected", "live", "failing", "refused_now_writes", "disconnected"]
type Intent = Literal["connect", "rotate"]
# "probe": the write probe proves the key cannot change anything. "unavailable": the vendor gives no way to
# prove it (Paddle checks a request's fields before its permissions), so the owner says so before connecting.
# "none": the service needs no key (uptime), so there is nothing to prove.
# "scopes": the customer signs in (Gmail); the grant's scopes are proven exactly read-only (ADR-045).
type WriteProof = Literal["probe", "unavailable", "none", "scopes"]
type SettingIn = Annotated[str, Field(max_length=MAX_SETTING_CHARS)]
type SettingValue = SettingIn | Annotated[list[SettingIn], Field(max_length=MAX_LIST_ITEMS)]

_REFUSED_STATUS: Mapping[ConnectVerdict, int] = {
    ConnectVerdict.NOT_ALLOWED: 403,
    ConnectVerdict.RATE_LIMITED: 429,
    ConnectVerdict.UNKNOWN_CONNECTOR: 404,
    ConnectVerdict.NOT_FOR_PROJECT: 404,
    ConnectVerdict.NO_VAULT: 409,
    ConnectVerdict.BAD_KEY: 422,
    ConnectVerdict.BAD_SETTINGS: 422,
    ConnectVerdict.SECRET_IN_SETTINGS: 422,
    ConnectVerdict.BAD_EXPIRY: 422,
    ConnectVerdict.ALREADY_CONNECTED: 409,
    ConnectVerdict.NOT_CONNECTED: 409,
    ConnectVerdict.NEEDS_PASSKEY: 409,
    ConnectVerdict.PASSKEY_FAILED: 409,
    ConnectVerdict.NO_KEY_TO_REPLACE: 409,
}
NO_SAVED_KEY = "connect.no_saved_key"  # the page asked for the saved key, and none is saved for that service
KEY_AND_SAVED = "connect.key_and_saved_key"  # both a pasted key and the saved one: which was meant is unclear
UNANSWERED = "connect.read_failed"  # the service did not say whether a saved key fits this project
KEYLESS_CODE = "connect.keyless"  # connected with no key: nothing to test, nothing sealed
# The probes ran and the key was not proven read-only: an answer to show, not an error.
_PROBED = frozenset({ConnectVerdict.DONE, ConnectVerdict.KEY_REFUSED, ConnectVerdict.WRITE_WENT_THROUGH})
# Refusals whose plain reason (the policy's own words, never the key) is worth showing.
_WITH_WHY = frozenset(
    {ConnectVerdict.BAD_KEY, ConnectVerdict.BAD_SETTINGS, ConnectVerdict.SECRET_IN_SETTINGS}
)


def page_code(code: str) -> str:
    """A policy code as the page knows it: ``connections.bad_key`` becomes ``connect.bad_key``."""
    head, dot, rest = code.partition(".")
    return f"connect.{rest}" if dot and head == "connections" else code


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class MailboxView(_View):
    """A connected mailbox on its card (ADR-045): its address and counts only, never an email's words."""

    address: str | None
    read_today: int
    last_poll_at: AwareDatetime | None = None
    last_poll_code: str | None = None
    needs_reconnecting: bool = False
    # Today's emails by class on the escalation ladder, L0 to L4 (ADR-045 E3): counts only. None: not counted.
    classes: dict[str, int] | None = None
    # Its sender beside the reader (ADR-SEC-002): live, failing, refused_now_writes, disconnected; None: none.
    sender: str | None = None
    sender_check_code: str | None = None
    # The reader reads shared mailboxes (ADR-SEC-020); its sender may reply from them (ADR-SEC-002 b).
    shared_read: bool = False
    sender_shared: bool = False


class OAuthGuideView(_View):
    """The sign-in part of a guide: the provider, the exact scopes to allow, the redirect path to register."""

    provider: str
    scopes: tuple[str, ...]
    callback_path: str = CALLBACK_PATH


class ServiceAbout(NamedTuple):
    """A connector's category and one-line description, as its manifest's ``interface`` block says."""

    category: str
    description: str


class ServiceView(_View):
    """One service a project can have, and how it stands. Nothing secret."""

    connector: str
    display_name: str
    status: Shown
    connected_at: AwareDatetime | None = None
    rotated_at: AwareDatetime | None = None
    status_at: AwareDatetime | None = None
    last_read_at: AwareDatetime | None = None
    last_read_code: str | None = None
    last_probe_at: AwareDatetime | None = None
    last_probe_codes: tuple[str, ...] = ()
    key_expires_at: AwareDatetime | None = None
    settings: dict[str, str | tuple[str, ...]] = Field(default_factory=dict)
    write_proof: WriteProof = "probe"
    needs_key: bool = True  # False: connected with settings alone (no key, no "new key")
    mailbox: MailboxView | None = None  # a connected mailbox's card facts (sign-in services only)
    # Where a sign-in service signs in (``google``, ``microsoft``), so its card names the right one (ADR-045).
    provider: str | None = None
    # The registry's words for it (``interface.category`` and ``.description``), for the "Add a service" list.
    category: str | None = None
    description: str | None = None


class ProjectConnectionsView(_View):
    """One project's services."""

    slug: str
    name: str
    services: tuple[ServiceView, ...]


class ConnectionsPage(_View):
    """The Connectors grid. ``available``: services can be connected here (the laptop database is there)."""

    available: bool
    projects: tuple[ProjectConnectionsView, ...] = ()


class SettingView(_View):
    """One non-secret setting to fill in."""

    name: str
    label: str
    kind: Literal["string", "url", "list"]
    required: bool
    pattern: str | None = None
    public: bool = False  # each value is an address that must be on the public internet


class KeyRefusalView(_View):
    """A kind of key refused with its own words (``sk_`` for Stripe), so the page can say why at once."""

    pattern: str
    says: str


class GuideView(_View):
    """How to make a read-only key for one service on one project (or, with no key, what to fill in).

    ``needs_key`` False (``key_format: none``): no key box, link, permissions or end date; the
    settings alone are confirmed with Windows Hello.
    """

    connector: str
    display_name: str
    steps: tuple[str, ...]
    deep_link: str | None
    required_read_permissions: tuple[str, ...]
    settings: tuple[SettingView, ...]
    key_label: str | None
    key_format: str
    key_prefix: str | None
    expiry: Literal["header", "ask", "default", "none"]
    default_days: int | None
    write_proof: WriteProof = "probe"
    unverified_reason: str | None = None
    needs_key: bool = True
    key_refusals: tuple[KeyRefusalView, ...] = ()
    # The probes run, and the owner must also confirm the key has no write permission anywhere.
    attest_required: bool = False
    # A service connected by signing in with the customer's own OAuth app (ADR-045): no key box at all.
    oauth: OAuthGuideView | None = None
    # A key for this service is already saved on this server (never the key): the owner may use it.
    saved_key: bool = False


class ConnectIn(_View):
    """What the page sends to connect: settings, the key, maybe its end date.

    Every field but the key has a default, so a refused body never echoes the
    key back (a missing field's error would quote the whole body).
    """

    settings: dict[Annotated[str, Field(max_length=32)], SettingValue] = Field(
        default_factory=dict, max_length=MAX_SETTINGS
    )
    key: SecretStr  # sent empty ("") for a service with no key
    expires_at: AwareDatetime | None = None
    attest_read_only: bool = False  # the owner made the key with only the read permissions listed
    use_saved_key: bool = False  # use the key already saved on this server (``key`` left empty)


class SignedConnectIn(ConnectIn):
    """The same, with Windows Hello's signed answer once the change asked for one."""

    credential: dict[str, Any] | None = None


class RotateIn(_View):
    """A new key for a connection there is; ``settings`` left out keeps the ones saved."""

    settings: dict[Annotated[str, Field(max_length=32)], SettingValue] | None = Field(
        default=None, max_length=MAX_SETTINGS
    )
    key: SecretStr
    expires_at: AwareDatetime | None = None
    attest_read_only: bool = False  # the owner made the key with only the read permissions listed


class SignedRotateIn(RotateIn):
    """The same, with Windows Hello's signed answer."""

    credential: dict[str, Any] | None = None


class ProbeLine(_View):
    """One probe, in plain words: ``good`` is what a read-only key must give."""

    kind: Literal["read", "write"]
    good: bool
    status: int | None
    says: str


class ConnectResult(_View):
    """What a connect or new key came to. ``code`` is ``connect.accepted`` or why the key was refused."""

    accepted: bool
    alarm: bool
    code: str
    says: str
    probes: tuple[ProbeLine, ...]
    key_expires_at: AwareDatetime | None = None
    page: ConnectionsPage


def probe_line(result: ProbeResult) -> ProbeLine:
    """A probe's result as one plain line (status and verdict only, never the vendor's words)."""
    status = "no answer" if result.status is None else f"http {result.status}"
    if result.probe is ProbeKind.READ:
        good = result.verdict is ProbeVerdict.PASSED
        says = "Read ✓: the key can read." if good else f"Read failed ({status}): the key could not read."
        return ProbeLine(kind="read", good=good, status=result.status, says=says)
    good = result.verdict is ProbeVerdict.REFUSED_AS_EXPECTED
    if good:
        says = "Write refused ✓: the key cannot change anything."
    elif result.status is not None and 200 <= result.status < 300:  # the 2xx range
        says = f"Write went through ✗ ({status}): the key changed something."
    elif result.verdict is ProbeVerdict.KEY_CAN_WRITE:
        says = f"Write allowed ✗ ({status}): the key is allowed to change things."
    else:
        says = f"Write gave no clear answer ({status}): we could not prove it is read-only."
    return ProbeLine(kind="write", good=good, status=result.status, says=says)


def key_prefix(pattern: str) -> str | None:
    """The plain letters every key starts with (``rk_`` for ``^rk_(live|test)_...``), if there are some."""
    body = pattern.removeprefix("\\A").removeprefix("^")
    stop = _PREFIX_STOP.search(body)
    prefix = body if stop is None else body[: stop.start()]
    if stop is not None and stop.group() in "*?{" and prefix:
        prefix = prefix[:-1]  # the last letter may be repeated or left out
    return prefix if len(prefix) >= _MIN_PREFIX else None


def offered(spec: ConnectSpec, slug: str) -> bool:
    """Whether a service is offered to the project ``slug``."""
    return spec.applies_to == "any" or slug in spec.applies_to


def write_proof(spec: ConnectSpec) -> tuple[WriteProof, str | None]:
    """Whether the key's write probe can prove it read-only, and if not, the manifest's reason why.

    From the ``connect:`` block's ``write_probe: unavailable`` and its ``unverified_reason``.
    """
    if spec.keyless:
        return "none", None
    if spec.uses_oauth:
        return "scopes", None
    if not spec.write_provable:
        return "unavailable", spec.unverified_reason
    return "probe", None


def guide_view(connector: str, spec: ConnectSpec, *, saved_key: bool = False) -> GuideView:
    """The guide for one service, from its manifest's ``connect:`` block (``saved_key``: one is here)."""
    return GuideView(
        connector=connector,
        display_name=spec.display_name,
        steps=spec.guide.steps,
        deep_link=spec.guide.deep_link,
        required_read_permissions=spec.required_read_permissions,
        settings=tuple(
            SettingView(
                name=s.name,
                label=s.label,
                kind=s.kind,
                required=s.required,
                pattern=s.pattern,
                public=s.public,
            )
            for s in spec.settings
        ),
        key_label=spec.key_label,
        key_format=spec.key_format,
        key_prefix=None if spec.keyless or spec.uses_oauth else key_prefix(spec.key_format),
        expiry=spec.expiry_kind,
        default_days=None if spec.expiry is None else spec.expiry.days,
        write_proof=write_proof(spec)[0],
        unverified_reason=write_proof(spec)[1],
        needs_key=not spec.keyless and not spec.uses_oauth,
        key_refusals=tuple(KeyRefusalView(pattern=r.pattern, says=r.says) for r in spec.key_refusals),
        attest_required=spec.write_provable and spec.needs_attestation,
        oauth=oauth_guide(spec),
        saved_key=saved_key and not spec.keyless and not spec.uses_oauth,
    )


def oauth_guide(spec: ConnectSpec) -> OAuthGuideView | None:
    """The sign-in part of a service's guide, if it is connected by signing in."""
    if spec.oauth is None:
        return None
    return OAuthGuideView(provider=spec.oauth.provider, scopes=tuple(sorted(spec.oauth.reader_scopes)))


def mailbox_view(status: MailStatus, row: ConnectionRow) -> MailboxView:
    """One mailbox's card facts; ``needs_reconnecting`` when the reader stopped it for that reason."""
    return MailboxView(
        address=status.address,
        read_today=status.read_since,
        last_poll_at=status.last_poll_at,
        last_poll_code=status.last_poll_code,
        needs_reconnecting=row.status == "failing" and row.last_read_code == RECONNECT_CODE,
        classes=dict(status.classes) if status.classes else None,
        sender=status.sender_status,
        sender_check_code=status.sender_check_code,
        shared_read=status.shared_read,
        sender_shared=status.sender_shared,
    )


def _settings_shown(stored: Mapping[str, object]) -> dict[str, str | tuple[str, ...]]:
    out: dict[str, str | tuple[str, ...]] = {}
    for name, value in stored.items():
        if isinstance(value, str):
            out[name] = value
        elif isinstance(value, list) and all(isinstance(item, str) for item in value):
            out[name] = tuple(value)
    return out


def services_view(  # noqa: PLR0913  # the project, its catalogue and rows, then optional facts
    slug: str,
    catalogue: Mapping[str, ConnectSpec],
    rows: Sequence[ConnectionRow],
    key_ends: Mapping[str, datetime | None],
    mail: Mapping[str, MailStatus] | None = None,
    *,
    about: Mapping[str, ServiceAbout] | None = None,
) -> tuple[ServiceView, ...]:
    """Every service offered to ``slug``, and any connection it still has to a service no longer offered.

    ``mail`` holds each connected mailbox's card facts (sign-in services, ADR-045), by connector;
    ``about`` each connector's category and one-line description, from the registry.
    """
    by_connector = {row.connector: row for row in rows}
    names = [c for c, spec in sorted(catalogue.items()) if offered(spec, slug)]
    names += sorted(c for c in by_connector if c not in names)
    out = []
    for connector in names:
        spec = catalogue.get(connector)
        display = spec.display_name if spec is not None else connector
        proof: WriteProof = write_proof(spec)[0] if spec is not None else "probe"
        needs_key = spec is None or not (spec.keyless or spec.uses_oauth)
        provider = None if spec is None or spec.oauth is None else spec.oauth.provider
        words = (about or {}).get(connector)
        category = None if words is None else words.category
        description = None if words is None else words.description
        row = by_connector.get(connector)
        if row is None or row.status == "removed":
            out.append(
                ServiceView(
                    connector=connector,
                    display_name=display,
                    status="not_connected",
                    write_proof=proof,
                    needs_key=needs_key,
                    provider=provider,
                    category=category,
                    description=description,
                )
            )
            continue
        out.append(
            ServiceView(
                connector=connector,
                display_name=display,
                status=row.status,
                connected_at=row.connected_at,
                rotated_at=row.rotated_at,
                status_at=row.status_at,
                last_read_at=row.last_read_at,
                last_read_code=row.last_read_code,
                last_probe_at=row.last_probe_at,
                last_probe_codes=row.last_probe_codes,
                key_expires_at=key_ends.get(connector),
                settings=_settings_shown(row.settings),
                write_proof=proof,
                needs_key=needs_key,
                mailbox=mailbox_view(mail[connector], row) if mail and connector in mail else None,
                provider=provider,
                category=category,
                description=description,
            )
        )
    return tuple(out)


class ProjectConnections(Protocol):
    """One project's connections (a :class:`~agentzaaheen.core.policy.ConnectorControl` in real use)."""

    async def connections(self) -> list[ConnectionRow]:
        """The project's connections that are not removed."""
        ...

    async def key_ends(self, rows: Sequence[ConnectionRow]) -> dict[str, datetime | None]:
        """When each working connection's key ends."""
        ...

    async def connect_options(
        self,
        connector: str,
        settings: Mapping[str, str | Sequence[str]],
        key: SecretStr,
        *,
        attested: bool = False,
        saved: bool = False,
    ) -> dict[str, object]:
        """Windows Hello options for connecting exactly this."""
        ...

    async def rotate_options(
        self,
        connector: str,
        key: SecretStr,
        settings: Mapping[str, str | Sequence[str]] | None = None,
        *,
        attested: bool = False,
    ) -> dict[str, object]:
        """Windows Hello options for exactly this new key."""
        ...

    async def connect(  # noqa: PLR0913  # as ConnectorControl.connect
        self,
        connector: str,
        settings: Mapping[str, str | Sequence[str]],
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
        """Connect once signed and proven read-only."""
        ...

    async def rotate(  # noqa: PLR0913  # as ConnectorControl.rotate
        self,
        connector: str,
        key: SecretStr,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        channel: Channel,
        now: datetime,
        settings: Mapping[str, str | Sequence[str]] | None = None,
        expires_at: datetime | None = None,
        attested: bool = False,
    ) -> ConnectOutcome:
        """A new key once signed and proven read-only."""
        ...

    async def disconnect(
        self, connector: str, *, principal: Principal, channel: Channel, now: datetime
    ) -> ConnectOutcome:
        """Stop reading and delete the key."""
        ...

    async def remove(
        self, connector: str, *, principal: Principal, channel: Channel, now: datetime
    ) -> ConnectOutcome:
        """End the connection for good."""
        ...


@dataclass(frozen=True)
class SavedKey:
    """A key already saved on this server, and when it ends if that is known."""

    key: SecretStr
    expires_at: datetime | None = None


class SavedKeys(Protocol):
    """The keys already saved on this server that a project may be connected with (the server reads them)."""

    async def saved(
        self, connector: str, workspace: WorkspaceRow, settings: Mapping[str, str | Sequence[str]] | None
    ) -> SavedKey | None:
        """The key saved for connecting ``connector`` to ``workspace`` with ``settings``, if one is.

        ``settings`` ``None``: the guide only asks whether there is one for this project. Never sent
        to the page, logged or audited. Raises ``SourceError`` or ``StoreError`` if it cannot be told now.
        """
        ...


# One project's control, given the app's one limiter.
type ControlFor = Callable[[WorkspaceRow, AttemptLimiter], ProjectConnections]


def control_maker(  # noqa: PLR0913  # the store, the tenant, then each part handed to every control
    db: Database,
    tenant_id: UUID,
    *,
    plans: Mapping[str, ConnectPlan],
    opener: ProbeOpener,
    sealer: Sealer | None,
    passkeys: StepUp | None,
) -> ControlFor:
    """Make each project's :class:`ConnectorControl`; the workspace comes from the API door's address."""

    def make(workspace: WorkspaceRow, limiter: AttemptLimiter) -> ProjectConnections:
        return ConnectorControl(
            db,
            tenant_id,
            workspace.workspace_id,
            project=workspace.slug,
            plans=plans.get,
            opener=opener,
            limiter=limiter,
            sealer=sealer,
            passkeys=passkeys,
        )

    return make


class ConnectionsDesk:
    """The Connectors tab's actions: the dashboard on this laptop acts as the owner (signed in).

    Holds the app's one :class:`AttemptLimiter`, handed to every project's control.
    ``importer`` (F21 slice 7) is the banner that imports the keys kept in environment
    variables into the vault; without it the banner is not shown. ``oauth`` (ADR-045) is
    the services connected by signing in (Gmail): their manifests join the catalogue.
    ``about`` is each connector's category and one-line description (the registry's words).
    ``saved_keys`` are the keys already saved on this server a project may be connected with.
    ``assignments`` lists a shared account's items that belong to no project, and saves the owner's
    "Belongs to" (``core.api.assignments``).
    """

    def __init__(  # noqa: PLR0913  # what can be connected, then each optional part
        self,
        catalogue: Mapping[str, ConnectSpec],
        control_for: ControlFor,
        clock: Callable[[], datetime],
        limiter: AttemptLimiter | None = None,
        importer: KeyImports | None = None,
        *,
        oauth: OAuthDesk | None = None,
        about: Mapping[str, ServiceAbout] | None = None,
        saved_keys: SavedKeys | None = None,
        assignments: AssignmentsDesk | None = None,
    ) -> None:
        self.catalogue = dict(catalogue) | ({} if oauth is None else oauth.catalogue)
        self.assignments = assignments
        self.about: dict[str, ServiceAbout] = dict(about or {})
        self.limiter = limiter or AttemptLimiter()
        self.importer = importer
        self.oauth = oauth
        self.saved_keys = saved_keys
        self._control_for = control_for
        self._clock = clock

    def control(self, workspace: WorkspaceRow) -> ProjectConnections:
        """One project's control, with the shared limiter."""
        return self._control_for(workspace, self.limiter)

    def now(self) -> datetime:
        """The time now."""
        return self._clock()

    async def saved_key(
        self,
        connector: str,
        workspace: WorkspaceRow,
        settings: Mapping[str, str | Sequence[str]] | None = None,
    ) -> SavedKey | None:
        """The key already saved on this server for connecting ``connector`` to ``workspace``, if any."""
        if self.saved_keys is None:
            return None
        return await self.saved_keys.saved(connector, workspace, settings)


def _detail(outcome: ConnectOutcome) -> str | dict[str, str]:
    code = page_code(outcome.verdict.value)
    if outcome.verdict in _WITH_WHY and len(outcome.says) <= MAX_WHY_CHARS:
        return {"code": code, "why": outcome.says}
    return code


def connection_routes(  # noqa: PLR0915  # one small function per route
    app: FastAPI,
    desk: ConnectionsDesk | None,
    directory: WorkspaceDirectory,
    refuse_foreign: Callable[..., Any],
) -> None:
    """The Connectors routes. Without ``desk`` (no database or vault) the tab says it cannot connect here."""
    log = get_logger("agentzaaheen.api")
    connector_path = Path(pattern=CONNECTOR, max_length=64)

    def ready() -> ConnectionsDesk:
        if desk is None:
            raise HTTPException(status_code=503, detail="connect.not_available")
        return desk

    async def guarded[T](call: Callable[[], Awaitable[T]]) -> T:
        try:
            return await call()
        except StoreError as exc:
            say(log, "connections_store_failed", code=exc.code.value)
            raise HTTPException(status_code=503, detail="connect.store_unavailable") from None
        except PasskeyError as exc:  # a code only (``connections.*`` or ``passkey.*``)
            raise HTTPException(status_code=409, detail=page_code(exc.code)) from None

    async def project_view(here: ConnectionsDesk, workspace: WorkspaceRow) -> ProjectConnectionsView:
        control = here.control(workspace)
        rows = await control.connections()
        ends = await control.key_ends(rows)
        mail: dict[str, MailStatus] = {}
        if here.oauth is not None and any(row.connector in here.oauth.catalogue for row in rows):
            today = here.now().replace(hour=0, minute=0, second=0, microsecond=0)
            mail = await here.oauth.control(workspace, here.limiter).mail_status(rows, today)
        services = services_view(workspace.slug, here.catalogue, rows, ends, mail, about=here.about)
        return ProjectConnectionsView(slug=workspace.slug, name=workspace.name, services=services)

    async def signed_in_service(
        here: ConnectionsDesk,
        workspace: WorkspaceRow,
        connector: str,
        status: Literal["disconnected", "removed"],
    ) -> ConnectionsPage | None:
        """Disconnect or remove a service connected by signing in (it revokes too); None if it is not one."""
        if here.oauth is None or connector not in here.oauth.catalogue:
            return None
        control = here.oauth.control(workspace, here.limiter)
        take = control.disconnect if status == "disconnected" else control.remove
        outcome = await guarded(lambda: take(connector, principal=acting(), channel=Channel.DASHBOARD,
                                             now=here.now()))  # fmt: skip
        if outcome.verdict is not OAuthVerdict.DONE:
            status_code = 403 if outcome.verdict is OAuthVerdict.NOT_ALLOWED else 409
            raise HTTPException(status_code=status_code, detail=page_code(outcome.verdict.value))
        return await page()

    async def page() -> ConnectionsPage:
        if desk is None:
            return ConnectionsPage(available=False)
        try:
            projects = [await project_view(desk, workspace) for workspace in directory.all()]
        except StoreError as exc:
            say(log, "connections_store_failed", code=exc.code.value)
            raise HTTPException(status_code=503, detail="connect.store_unavailable") from None
        return ConnectionsPage(available=True, projects=tuple(projects))

    def offered_spec(here: ConnectionsDesk, workspace: WorkspaceRow, connector: str) -> ConnectSpec:
        spec = here.catalogue.get(connector)
        if spec is None:
            raise HTTPException(status_code=404, detail="connect.unknown_connector")
        if not offered(spec, workspace.slug):
            raise HTTPException(status_code=404, detail="connect.not_for_project")
        return spec

    async def answered(outcome: ConnectOutcome) -> ConnectResult:
        if outcome.verdict is ConnectVerdict.DONE and outcome.key is None:  # no key: nothing was tested
            return ConnectResult(
                accepted=True, alarm=False, code=KEYLESS_CODE, says=outcome.says, probes=(), page=await page()
            )
        if outcome.verdict not in _PROBED or outcome.key is None:
            raise HTTPException(status_code=_REFUSED_STATUS[outcome.verdict], detail=_detail(outcome))
        verdict = outcome.key
        return ConnectResult(
            accepted=verdict.accepted,
            alarm=verdict.alarm,
            code=verdict.reason.value,
            says=verdict.says,
            probes=(probe_line(verdict.read), probe_line(verdict.write)),
            key_expires_at=verdict.read.key_expires_at,
            page=await page(),
        )

    async def taken(outcome: ConnectOutcome) -> ConnectionsPage:
        if outcome.verdict is not ConnectVerdict.DONE:
            raise HTTPException(status_code=_REFUSED_STATUS[outcome.verdict], detail=_detail(outcome))
        return await page()

    def attested(here: ConnectionsDesk, connector: str, attest: bool) -> None:
        """A service whose key cannot be (fully) proven read-only needs the owner to say it was made so."""
        spec = here.catalogue.get(connector)
        if spec is not None and spec.needs_attestation and not attest:
            raise HTTPException(status_code=422, detail="connect.needs_attestation")

    async def key_of(
        here: ConnectionsDesk, workspace: WorkspaceRow, connector: str, body: ConnectIn
    ) -> SavedKey | None:
        """The key saved on this server to connect with (never from the page); ``None``: the pasted one."""
        if not body.use_saved_key:
            return None
        if body.key.get_secret_value():
            raise HTTPException(status_code=422, detail=KEY_AND_SAVED)
        try:
            saved = await guarded(lambda: here.saved_key(connector, workspace, chosen(body.settings)))
        except SourceError as exc:
            say(log, "connector_saved_key_unchecked", source=connector, project=workspace.slug,
                code=exc.code.value)  # fmt: skip
            raise HTTPException(status_code=503, detail=UNANSWERED) from None
        if saved is None:
            raise HTTPException(status_code=409, detail=NO_SAVED_KEY)
        return saved

    async def offers_saved(here: ConnectionsDesk, workspace: WorkspaceRow, connector: str) -> bool:
        """Whether the guide offers the saved key; if that cannot be told now, a key can still be pasted."""
        try:
            return await here.saved_key(connector, workspace) is not None
        except (SourceError, StoreError) as exc:
            say(log, "connector_saved_key_unchecked", source=connector, project=workspace.slug,
                code=exc.code.value)  # fmt: skip
            return False

    def chosen(settings: Mapping[str, str | list[str]] | None) -> dict[str, str | tuple[str, ...]] | None:
        if settings is None:
            return None
        return {name: value if isinstance(value, str) else tuple(value) for name, value in settings.items()}

    # The import banner first: its paths must never be read as a project and a service.
    from agentzaaheen.core.api.connection_import import import_routes  # noqa: PLC0415  # it imports this module

    import_routes(
        app,
        None if desk is None else desk.importer,
        catalogue={} if desk is None else desk.catalogue,
        directory=directory,
        page=page,
        now=lambda: ready().now(),
        refuse_foreign=refuse_foreign,
    )
    # The sign-in routes (ADR-045): their own paths, so they too come before any project and service.
    from agentzaaheen.core.api.email_connect import oauth_routes  # noqa: PLC0415  # it imports this module

    oauth_routes(
        app,
        None if desk is None else desk.oauth,
        directory,
        refuse_foreign,
        limiter=lambda: ready().limiter,
        now=lambda: ready().now(),
        page=page,
    )

    # A shared account's items that belong to no project, and the owner's "Belongs to".
    assignment_routes(app, None if desk is None else desk.assignments, directory, refuse_foreign)

    @app.get("/api/connections")
    async def get_connections() -> ConnectionsPage:
        return await page()

    @app.get("/api/connections/{slug}/{connector}/guide")
    async def get_guide(workspace: InWorkspace, connector: str = connector_path) -> GuideView:
        here = ready()
        spec = offered_spec(here, workspace, connector)
        return guide_view(connector, spec, saved_key=await offers_saved(here, workspace, connector))

    @app.post("/api/connections/{slug}/{connector}/options", dependencies=[Depends(refuse_foreign)])
    async def options(
        workspace: InWorkspace, body: ConnectIn, connector: str = connector_path
    ) -> StepUpOptions:
        here = ready()
        attested(here, connector, body.attest_read_only)
        saved = await key_of(here, workspace, connector, body)
        key = body.key if saved is None else saved.key
        control = here.control(workspace)
        settings = chosen(body.settings) or {}
        found = await guarded(
            lambda: control.connect_options(
                connector, settings, key, attested=body.attest_read_only, saved=saved is not None
            )
        )
        return StepUpOptions(options=dict(found))

    @app.post("/api/connections/{slug}/{connector}/rotate/options", dependencies=[Depends(refuse_foreign)])
    async def rotate_options(
        workspace: InWorkspace, body: RotateIn, connector: str = connector_path
    ) -> StepUpOptions:
        here = ready()
        attested(here, connector, body.attest_read_only)
        control = here.control(workspace)
        found = await guarded(
            lambda: control.rotate_options(
                connector, body.key, chosen(body.settings), attested=body.attest_read_only
            )
        )
        return StepUpOptions(options=dict(found))

    @app.post("/api/connections/{slug}/{connector}/connect", dependencies=[Depends(refuse_foreign)])
    async def connect(
        workspace: InWorkspace, body: SignedConnectIn, connector: str = connector_path
    ) -> ConnectResult:
        here = ready()
        attested(here, connector, body.attest_read_only)
        # The saved key is the owner's alone: for anyone else none is looked up, and the control refuses
        # and audits the attempt.
        owner = may_on_dashboard(acting().role, Operation.EDIT_TENANT_SETTINGS, here.now())
        looked_up = owner or not body.use_saved_key
        saved = await key_of(here, workspace, connector, body) if looked_up else SavedKey(SecretStr(""))
        control = here.control(workspace)
        outcome = await guarded(
            lambda: control.connect(
                connector,
                chosen(body.settings) or {},
                body.key if saved is None else saved.key,
                body.credential,
                principal=acting(),
                channel=Channel.DASHBOARD,
                now=here.now(),
                # The saved key's own known end date, so the new connection warns when the first one does.
                expires_at=body.expires_at if saved is None else saved.expires_at or body.expires_at,
                attested=body.attest_read_only,
                saved=saved is not None,
            )
        )
        return await answered(outcome)

    @app.post("/api/connections/{slug}/{connector}/rotate", dependencies=[Depends(refuse_foreign)])
    async def rotate(
        workspace: InWorkspace, body: SignedRotateIn, connector: str = connector_path
    ) -> ConnectResult:
        here = ready()
        attested(here, connector, body.attest_read_only)
        control = here.control(workspace)
        outcome = await guarded(
            lambda: control.rotate(
                connector,
                body.key,
                body.credential,
                principal=acting(),
                channel=Channel.DASHBOARD,
                now=here.now(),
                settings=chosen(body.settings),
                expires_at=body.expires_at,
                attested=body.attest_read_only,
            )
        )
        return await answered(outcome)

    @app.post("/api/connections/{slug}/{connector}/disconnect", dependencies=[Depends(refuse_foreign)])
    async def disconnect(workspace: InWorkspace, connector: str = connector_path) -> ConnectionsPage:
        here = ready()
        if (signed_in := await signed_in_service(here, workspace, connector, "disconnected")) is not None:
            return signed_in
        control = here.control(workspace)
        outcome = await guarded(
            lambda: control.disconnect(
                connector, principal=acting(), channel=Channel.DASHBOARD, now=here.now()
            )
        )
        return await taken(outcome)

    @app.post("/api/connections/{slug}/{connector}/remove", dependencies=[Depends(refuse_foreign)])
    async def remove(workspace: InWorkspace, connector: str = connector_path) -> ConnectionsPage:
        here = ready()
        if (signed_in := await signed_in_service(here, workspace, connector, "removed")) is not None:
            return signed_in
        control = here.control(workspace)
        outcome = await guarded(
            lambda: control.remove(connector, principal=acting(), channel=Channel.DASHBOARD, now=here.now())
        )
        return await taken(outcome)
