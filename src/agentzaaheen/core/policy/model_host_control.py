"""Customize → Models: add, test, mark private, move a job, remove (ADR-046 slice 4).

Each change follows the direction of risk (ADR-042's access table):

- **Test** (admin): runs the Test on values not saved yet, or again on a saved
  host. It sends only the Test's fixed words, at most 5 per 10 minutes per
  tenant. A refusal carries our own codes, never a body.
- **Add** (admin or owner, with their own passkey): a new host, **``cloud``**
  until the owner says otherwise. Its values must have **passed a Test** in the
  last 10 minutes, exactly as given (key included); the passkey signs those
  exact values. A key or Cloudflare token is sealed in the vault under the
  connector ``model-<host id>`` (``api_key``, ``access_token``); the row names
  the slots, never the secret, and the page never gets it back.
- **Mark private** (the owner alone, with their passkey): Decision 3. The host's
  last test passed within the hour, it is no cloud door and not on the
  known-cloud list, the owner ticked the attestation, and the passkey signs this
  host's id, address hash and model name. What a host is never changes in place,
  so this writes a **new row** (a new id) and removes the old one; its jobs move
  with it. Nothing that named the old row (a folder's approval) carries over.
- **Stop trusting** (admin): the same, back to ``cloud``. It only takes power away.
- **Move a job** (admin, with a passkey): level 2, level 2b, level 3, level 4,
  meaning or search to a live host that is used for it and whose last test
  passed.

Slice 6 (the model map's levels on the owner's hosts, the OpenAI door):

- **The OpenAI door** (``openai_cloud``) may be added: always
  ``https://api.openai.com``, chat only, a key, and the owner's **price** per
  million tokens in and out. It is tested like any OpenAI-compatible host.
- **No price, no cloud model.** A host on the known-cloud list used for chat
  needs a price too (Decision 2: a generic cloud only with the owner's price).
  The price is part of what the passkey signs and never changes in place.
- **Levels 3 and 4** may be moved to a host used for chat whose last test
  passed. A host customer data may not go to right now needs a price (the
  caps count it); one that may (a private host, fresh test) costs nothing.
  An unassigned level 3 or 4 stays "did not run".
- **Levels 2 and 2b** are the dashboard's own chat, which the spend caps do
  not count, so a paid host (a cloud door, or any host with a price) may not
  do them.
- **Remove** (admin): refused while a job still uses the host (move the job
  first); its own vault slots are deleted.

Every change and every refusal is audited with the person acting
(``user:<uuid>``); log lines name the host's label and our codes, never an
address's path, a key or a slot.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Literal, Protocol, get_args
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.net import OPENAI_BASE
from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome, DetailValue
from agentzaaheen.core.policy.claude_key import KeySlot
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.model_hosts import SEARXNG_MODEL as SEARCH_MODEL
from agentzaaheen.core.policy.model_hosts import HostSummary
from agentzaaheen.core.policy.model_routes import (
    CLOUD_DOORS,
    LEVEL_JOBS,
    PASSED,
    ModelHost,
    data_allowed,
    host_from_row,
    host_price,
)
from agentzaaheen.core.policy.model_test import (
    WARN_CONTEXT,
    WARN_CONTEXT_NOT_MEASURED,
    WARN_CONTEXT_SMALL,
    HostTestLimit,
    HostTestReport,
    ModelHostTest,
    Probe,
    record_test,
)
from agentzaaheen.core.policy.model_trust import (
    host_is_known_cloud,
    is_known_cloud,
    short_hash,
    trust_purpose,
)
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.policy.server_token import sealed_token, token_problem
from agentzaaheen.core.sdk import SourceError, SourceErrorCode, get_logger, say
from agentzaaheen.core.store import (
    Database,
    HostAuth,
    HostUse,
    ModelHostRow,
    ModelHostRows,
    ModelJob,
    StoreError,
)

AddableKind = Literal["openai_compatible", "searxng", "openai_cloud"]
ADDABLE_KINDS: tuple[AddableKind, ...] = get_args(AddableKind)  # the Anthropic door: a later slice
USES: tuple[HostUse, ...] = get_args(HostUse)
JOBS: tuple[ModelJob, ...] = get_args(ModelJob)
ASSIGNABLE: tuple[ModelJob, ...] = ("level2", "level2b", "level3", "level4", "embed", "search")
JOB_USE: dict[ModelJob, HostUse] = {
    "level2": "chat",
    "level2b": "chat",
    "level3": "chat",
    "level4": "chat",
    "embed": "embed",
    "search": "search",
}
CHAT_LEVELS: frozenset[ModelJob] = frozenset({"level2", "level2b"})  # the dashboard chat: not counted by caps
CAPPED_LEVELS: frozenset[ModelJob] = frozenset(LEVEL_JOBS[level] for level in LEVEL_JOBS) - CHAT_LEVELS
MAX_PRICE = Decimal(1000)  # USD per million tokens: the database's own ceiling (0055)
PRICE_PLACES = Decimal("0.0001")
SEARXNG_MODEL = SEARCH_MODEL  # a search engine has no model: the row still names one (0037)
LABEL_RULE = re.compile(r"^[a-z0-9][a-z0-9.-]{0,63}$")
_URL_RULE = re.compile(r"^https?://[a-z0-9.\[\]:-]+$")  # the database's own check (0037)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
MAX_URL_CHARS = 300
MAX_MODEL_CHARS = 200
MIN_KEY_CHARS = 8
MAX_KEY_CHARS = 512
TEST_FRESH_FOR = timedelta(minutes=10)  # a passed test of exactly these values lets them be added
TRUST_TEST_MAX_AGE = timedelta(hours=1)  # marking private needs a test this fresh
KEY_NAME = "api_key"
ACCESS_NAME = "access_token"  # a slot's name, not a secret
SLOT_NAMES = frozenset({KEY_NAME, ACCESS_NAME})
_DEFAULT_PORTS = {"http": 80, "https": 443}
_SLOT_PREFIX = "model-"  # a vault connector name has no colon


class HostVerdict(StrEnum):
    """How one change ended. Safe to log, audit and show."""

    DONE = "model_hosts.done"
    NOT_ALLOWED = "model_hosts.not_allowed"  # this person's role may not make this change
    NEEDS_PASSKEY = "model_hosts.needs_passkey"  # sign this exact change with Windows Hello
    PASSKEY_FAILED = "model_hosts.passkey_failed"
    BAD_LABEL = "model_hosts.bad_label"
    BAD_KIND = "model_hosts.bad_kind"
    BAD_ADDRESS = "model_hosts.bad_address"
    BAD_MODEL = "model_hosts.bad_model"
    BAD_USES = "model_hosts.bad_uses"
    BAD_AUTH = "model_hosts.bad_auth"
    BAD_KEY = "model_hosts.bad_key"
    NO_VAULT = "model_hosts.no_vault"  # the vault's master key was not found at start
    LABEL_TAKEN = "model_hosts.label_taken"
    NEEDS_TEST = "model_hosts.needs_test"  # test these exact values (or the host again) first
    RATE_LIMITED = "model_hosts.rate_limited"
    UNKNOWN_HOST = "model_hosts.unknown_host"
    ALREADY_PRIVATE = "model_hosts.already_private"
    NOT_PRIVATE = "model_hosts.not_private"
    KNOWN_CLOUD = "model_hosts.known_cloud"  # a public model API is never marked private
    NEEDS_ATTESTATION = "model_hosts.needs_attestation"
    STILL_ASSIGNED = "model_hosts.still_assigned"  # move its jobs to another host first
    BAD_JOB = "model_hosts.bad_job"
    WRONG_USE = "model_hosts.wrong_use"  # the host is not used for that job
    ALREADY_ASSIGNED = "model_hosts.already_assigned"
    BAD_PRICE = "model_hosts.bad_price"  # both prices, each above 0 and at most 1,000, 4 decimals at most
    NEEDS_PRICE = "model_hosts.needs_price"  # a cloud model needs the owner's price, so the caps count it
    PAID_CHAT = "model_hosts.paid_chat"  # levels 2 and 2b are not counted by the caps: no paid host there


@dataclass(frozen=True)
class HostSecrets:
    """What a call to a host carries, pasted once: a key, and Cloudflare Access's two parts. Never shown."""

    api_key: SecretStr | None = None
    access_id: str | None = None
    access_secret: SecretStr | None = None


@dataclass(frozen=True)
class HostDraft:
    """A host as the Add form gives it, before anything is saved."""

    label: str
    kind: str
    base_url: str
    upstream_model: str
    uses: frozenset[str]
    auth: str
    secrets: HostSecrets = field(default_factory=HostSecrets)
    price_in: str = ""  # USD per million tokens, as typed: both or neither (slice 6)
    price_out: str = ""


class HostSlot(KeySlot, Protocol):
    """One sealed slot of a host (the broker's ``SealedSlot`` in real use)."""

    async def forget(self) -> bool:
        """Delete the sealed value; False if there was none."""
        ...


class StepUp(Protocol):
    """Windows Hello signing one exact change (``PasskeyApprovals`` in real use)."""

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        """Options to sign exactly ``purpose``."""
        ...

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        """When ``by``'s good signature for exactly ``purpose`` was checked, or None."""
        ...


SlotFactory = Callable[[UUID, str], HostSlot]  # a host's id and a slot's name → its sealed slot
HostOpener = Callable[[ModelHost, HostSecrets | None], Awaitable[Probe]]
"""Opens the Test's probe: with pasted ``HostSecrets`` (values not saved yet), or ``None`` (the row's)."""


def slot_connector(host_id: UUID) -> str:
    """The vault connector a host's own secrets are sealed under: its row id, never its label."""
    return f"{_SLOT_PREFIX}{host_id}"


def slot_ref(host_id: UUID, name: str) -> str:
    """A row's ``key_ref`` / ``access_ref``: ``model-<host id>/<name>``."""
    return f"{slot_connector(host_id)}/{name}"


def slot_of(ref: str | None) -> tuple[UUID, str] | None:
    """The host id and slot name a ``model-<host id>/<name>`` reference names; ``None`` for anything else."""
    if ref is None or not ref.startswith(_SLOT_PREFIX):
        return None
    connector, _, name = ref.partition("/")
    try:
        host_id = UUID(connector.removeprefix(_SLOT_PREFIX))
    except ValueError:
        return None
    if name not in SLOT_NAMES or slot_connector(host_id) != connector:
        return None
    return host_id, name


def clean_base_url(raw: str) -> str | None:
    """A host's address as it is kept (scheme, lower-case host, port unless default), or ``None``.

    Only the shape: no user, password, path, query or fragment. Whether the address may be reached is
    the Test's probe's own check, made before any byte leaves.
    """
    parts = urlsplit(raw.strip())
    try:
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in _DEFAULT_PORTS or parts.username is not None or parts.password is not None:
        return None
    if parts.query or parts.fragment or parts.path.strip("/") or "@" in parts.netloc:
        return None
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return None
    name = f"[{host}]" if ":" in host else host
    shown = "" if port is None or port == _DEFAULT_PORTS[parts.scheme] else f":{port}"
    base = f"{parts.scheme}://{name}{shown}"
    return base if len(base) <= MAX_URL_CHARS and _URL_RULE.match(base) else None


def key_problem(raw: str) -> str | None:
    """Why ``raw`` cannot be a model host's key, in a few words; ``None`` if it may be one."""
    if not MIN_KEY_CHARS <= len(raw) <= MAX_KEY_CHARS:
        return "it is too short or too long"
    if not raw.isascii() or not raw.isprintable() or " " in raw:
        return "it contains spaces or control characters"
    return None


def _secrets_problem(auth: str, secrets: HostSecrets) -> HostVerdict | None:
    """Whether the secrets fit the auth: a key with bearer, and the Access token too with bearer + Access."""
    has_key = secrets.api_key is not None
    has_access = secrets.access_id is not None or secrets.access_secret is not None
    wanted = {"none": (False, False), "bearer": (True, False), "bearer_access": (True, True)}.get(auth)
    if wanted is None or (has_key, has_access) != wanted:
        return HostVerdict.BAD_AUTH
    if secrets.api_key is not None and key_problem(secrets.api_key.get_secret_value()) is not None:
        return HostVerdict.BAD_KEY
    if not has_access:
        return None
    if secrets.access_id is None or secrets.access_secret is None:
        return HostVerdict.BAD_AUTH
    if token_problem(secrets.access_id, secrets.access_secret.get_secret_value()) is not None:
        return HostVerdict.BAD_KEY
    return None


def parse_price(raw: str) -> Decimal | None:
    """A price as typed (USD per million tokens), or ``None``: above 0, at most 1,000, 4 decimals at most."""
    try:
        value = Decimal(raw.strip())
    except InvalidOperation:
        return None
    if not value.is_finite() or not Decimal(0) < value <= MAX_PRICE or value != value.quantize(PRICE_PLACES):
        return None
    return value


def draft_prices(draft: HostDraft) -> tuple[Decimal, Decimal] | HostVerdict | None:
    """The draft's two prices, ``None`` when it has none, or ``BAD_PRICE`` (one alone, or not a price)."""
    given_in, given_out = draft.price_in.strip(), draft.price_out.strip()
    if not given_in and not given_out:
        return None
    price_in, price_out = parse_price(given_in), parse_price(given_out)
    if price_in is None or price_out is None:
        return HostVerdict.BAD_PRICE
    return price_in, price_out


def _base_of(draft: HostDraft) -> str | None:
    """The address as kept: the OpenAI door's fixed one (nothing else may be typed for it), or cleaned."""
    if draft.kind == "openai_cloud":
        return OPENAI_BASE if draft.base_url.strip().rstrip("/") in ("", OPENAI_BASE) else None
    return clean_base_url(draft.base_url)


def _door_problem(draft: HostDraft, base: str, prices: tuple[Decimal, Decimal] | None) -> HostVerdict | None:
    """What the OpenAI door, or a known cloud, needs beyond any host: chat only, a key, and a price."""
    if draft.kind == "openai_cloud":
        if draft.uses != {"chat"}:
            return HostVerdict.BAD_USES
        if draft.auth != "bearer":
            return HostVerdict.BAD_AUTH
    known = draft.kind == "openai_cloud" or is_known_cloud(urlsplit(base).hostname or "")
    if known and "chat" in draft.uses and prices is None:
        return HostVerdict.NEEDS_PRICE
    return None


def normalized(draft: HostDraft) -> HostDraft | HostVerdict:  # noqa: PLR0911  # one return per reason
    """The draft as it would be kept (address cleaned, a search engine's model named), or why not."""
    if not LABEL_RULE.match(draft.label):
        return HostVerdict.BAD_LABEL
    if draft.kind not in ADDABLE_KINDS:
        return HostVerdict.BAD_KIND
    base = _base_of(draft)
    if base is None:
        return HostVerdict.BAD_ADDRESS
    model = SEARXNG_MODEL if draft.kind == "searxng" else draft.upstream_model.strip()
    if not 1 <= len(model) <= MAX_MODEL_CHARS or _CONTROL.search(model):
        return HostVerdict.BAD_MODEL
    if not draft.uses or not draft.uses <= set(USES):
        return HostVerdict.BAD_USES
    if draft.kind == "searxng" and draft.uses != {"search"}:
        return HostVerdict.BAD_USES
    prices = draft_prices(draft)
    if isinstance(prices, HostVerdict):
        return prices
    problem = _door_problem(draft, base, prices) or _secrets_problem(draft.auth, draft.secrets)
    if problem is not None:
        return problem
    shown_in, shown_out = ("", "") if prices is None else (str(prices[0]), str(prices[1]))
    return replace(draft, base_url=base, upstream_model=model, price_in=shown_in, price_out=shown_out)


# A key made fresh for each run: a fingerprint only has to match within this process (a passed Test, then
# the add it allows, minutes apart), so a pasted secret is never hashed in a way anyone could test guesses
# against outside it.
_RUN_KEY = secrets.token_bytes(32)
_KDF_ROUNDS = 60_000


def _secret_hash(value: str | SecretStr | None) -> str:
    if value is None:
        return "-"
    plain = value if isinstance(value, str) else value.get_secret_value()
    # A slow key derivation (salted with the run key), so even a short pasted secret cannot be guessed back.
    return hashlib.pbkdf2_hmac("sha256", plain.encode("utf-8"), _RUN_KEY, _KDF_ROUNDS).hex()


def fingerprint(draft: HostDraft) -> str:
    """SHA-256 over every value of a (normalized) draft, the secrets as hashes: names these exact values."""
    parts = [
        draft.label,
        draft.kind,
        draft.base_url,
        draft.upstream_model,
        ",".join(u for u in USES if u in draft.uses),
        draft.auth,
        _secret_hash(draft.secrets.api_key),
        _secret_hash(draft.secrets.access_id),
        _secret_hash(draft.secrets.access_secret),
        f"{draft.price_in}/{draft.price_out}",
    ]
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def add_purpose(draft: HostDraft) -> str:
    """The passkey purpose for adding exactly these values (its label, and a hash of all of them)."""
    return f"step:model-host-add:{draft.label}:{fingerprint(draft)[:16]}"


def assign_purpose(job: str, host_id: UUID) -> str:
    """The passkey purpose for moving ``job`` to exactly this host."""
    return f"step:model-job:{job}:{host_id}"


def _kind(kind: str) -> AddableKind:
    if kind == "searxng":
        return "searxng"
    return "openai_cloud" if kind == "openai_cloud" else "openai_compatible"


def _prices(draft: HostDraft) -> tuple[Decimal | None, Decimal | None]:
    """A normalized draft's prices as kept (both or neither)."""
    if not draft.price_in:
        return None, None
    return Decimal(draft.price_in), Decimal(draft.price_out)


def draft_host(draft: HostDraft) -> ModelHost:
    """A (normalized) draft as the Test needs it: ``cloud``, not stored (no id), its secrets handed apart."""
    price_in, price_out = _prices(draft)
    return ModelHost(
        label=draft.label,
        kind=_kind(draft.kind),
        base_url=draft.base_url,
        upstream_model=draft.upstream_model,
        trust="cloud",
        uses=frozenset(u for u in USES if u in draft.uses),
        price_in_usd=price_in,
        price_out_usd=price_out,
    )


def warnings_of(row: ModelHostRow) -> tuple[str, ...]:
    """What the page warns about from a host's last passed test (its context window)."""
    if row.verdict != PASSED or "chat" not in row.uses:
        return ()
    if row.context_tokens is None:
        return (WARN_CONTEXT_NOT_MEASURED,)
    return (WARN_CONTEXT_SMALL,) if row.context_tokens < WARN_CONTEXT else ()


def summary(row: ModelHostRow, assigned: dict[ModelJob, UUID], now: datetime) -> HostSummary:
    """One host as the page shows it: never a key, a slot's name, a path or a full address."""
    host = host_from_row(row)
    return HostSummary(
        label=row.label,
        kind=row.kind,
        host=host.host,
        trust=row.trust,
        uses=tuple(u for u in USES if u in row.uses),
        jobs=tuple(j for j in JOBS if assigned.get(j) == row.host_id),
        context_tokens=row.context_tokens,
        embed_dims=row.embed_dims,
        verdict=row.verdict,
        tested_at=row.tested_at,
        warnings=warnings_of(row),
        data_allowed=data_allowed(host, "customer_data", now=now),
        known_cloud=host_is_known_cloud(host),
        imported=host.imported,
        price_in_usd=None if row.price_in_usd is None else str(row.price_in_usd),
        price_out_usd=None if row.price_out_usd is None else str(row.price_out_usd),
    )


class ModelHostControl:
    """One tenant's model hosts, changed by the person acting (the Customize page's Models panel)."""

    def __init__(  # noqa: PLR0913  # the store, the passkey, the vault, the probe, the limit, the time
        self,
        db: Database,
        tenant_id: UUID,
        *,
        passkeys: StepUp,
        slots: SlotFactory | None,
        opener: HostOpener,
        limit: HostTestLimit,
        clock: Callable[[], datetime],
    ) -> None:
        self._db = db
        self._tenant = tenant_id
        self._rows = ModelHostRows(db.scoped(tenant_id))
        self._ledger = Ledger(db, tenant_id)
        self._passkeys = passkeys
        self._slots = slots
        self._open = opener
        self._limit = limit
        self._clock = clock
        self._passed: dict[str, HostTestReport] = {}  # fingerprint → a passed test of exactly those values
        self._log = get_logger("agentzaaheen.model_hosts")

    # ---------------------------------------------------------------- reading

    async def hosts(self) -> list[HostSummary]:
        """Every host that is not removed, oldest first, with its jobs and what may go to it now."""
        rows = await self._rows.hosts()
        assigned = await self._rows.assignments()
        now = self._clock()
        return [summary(row, assigned, now) for row in rows if row.removed_at is None]

    async def _live(self, label: str) -> ModelHostRow | None:
        for row in await self._rows.hosts():
            if row.removed_at is None and row.label == label:
                return row
        return None

    async def _found(self, label: str) -> ModelHostRow | HostVerdict:
        row = await self._live(label)
        return HostVerdict.UNKNOWN_HOST if row is None else row

    # ---------------------------------------------------------------- the Test

    async def test(
        self, draft: HostDraft, *, principal: Principal
    ) -> tuple[HostVerdict, HostTestReport | None]:
        """Test values not saved yet (key included, never kept); DONE means it ran, whatever it found."""
        now = self._clock()
        cleaned = self._judge(Operation.TEST_MODEL_HOST, principal, now) or normalized(draft)
        if isinstance(cleaned, HostVerdict):
            await self._refused("model_host.test", cleaned, principal, now, draft.label)
            return cleaned, None
        secrets = cleaned.secrets
        report = await self._tester(lambda host: self._open(host, secrets)).run(
            draft_host(cleaned), tenant_id=self._tenant, source="owner"
        )
        if report.verdict is None:
            return HostVerdict.RATE_LIMITED, report
        if report.passed:
            self._forget_old(now)
            self._passed[fingerprint(cleaned)] = report
        await self._tested(cleaned.label, report, principal, now, saved=False)
        return HostVerdict.DONE, report

    async def retest(self, label: str, *, principal: Principal) -> tuple[HostVerdict, HostTestReport | None]:
        """Test a saved host again with its own sealed key, and keep the result on its row."""
        now = self._clock()
        row = self._judge(Operation.TEST_MODEL_HOST, principal, now) or await self._found(label)
        if isinstance(row, HostVerdict):
            await self._refused("model_host.test", row, principal, now, label)
            return row, None
        host = host_from_row(row)
        report = await self._tester(lambda h: self._open(h, None)).run(
            host, tenant_id=self._tenant, source="owner"
        )
        if report.verdict is None:
            return HostVerdict.RATE_LIMITED, report
        await record_test(self._db, self._tenant, host, report)
        await self._tested(label, report, principal, now, saved=True)
        return HostVerdict.DONE, report

    def _tester(self, opener: Callable[[ModelHost], Awaitable[Probe]]) -> ModelHostTest:
        return ModelHostTest(opener, clock=self._clock, limit=self._limit)

    def _forget_old(self, now: datetime) -> None:
        for key, report in list(self._passed.items()):
            if report.tested_at is None or now - report.tested_at > TEST_FRESH_FOR:
                del self._passed[key]

    def _fresh_pass(self, draft: HostDraft, now: datetime) -> HostTestReport | None:
        report = self._passed.get(fingerprint(draft))
        if report is None or report.tested_at is None or now - report.tested_at > TEST_FRESH_FOR:
            return None
        return report

    # ---------------------------------------------------------------- adding

    def _addable(self, draft: HostDraft, now: datetime) -> tuple[HostDraft, HostTestReport] | HostVerdict:
        """The normalized draft and its fresh passed test, or why it cannot be added."""
        cleaned = normalized(draft)
        if isinstance(cleaned, HostVerdict):
            return cleaned
        if cleaned.auth != "none" and (self._slots is None or not self._slots(uuid4(), KEY_NAME).ready):
            return HostVerdict.NO_VAULT
        report = self._fresh_pass(cleaned, now)
        if report is None:
            return HostVerdict.NEEDS_TEST
        return cleaned, report

    async def add_options(self, draft: HostDraft) -> dict[str, object]:
        """Windows Hello options to sign adding exactly these values; refused first if they cannot be."""
        found = self._addable(draft, self._clock())
        if isinstance(found, HostVerdict):
            raise PasskeyError(found.value)
        return await self._passkeys.step_up_options(add_purpose(found[0]))

    async def add(
        self, draft: HostDraft, credential: dict[str, object] | None, *, principal: Principal
    ) -> HostVerdict:
        """Add a host (``cloud``) once ``principal`` signed exactly these values; audited (never a key)."""
        now = self._clock()
        found = self._judge(Operation.ADD_MODEL_HOST, principal, now) or self._addable(draft, now)
        if isinstance(found, HostVerdict):
            await self._refused("model_host.add", found, principal, now, draft.label)
            return found
        cleaned, report = found
        if credential is None:
            return HostVerdict.NEEDS_PASSKEY
        signed = await self._passkeys.step_up(add_purpose(cleaned), credential, by=principal)
        verdict = self._signed(Operation.ADD_MODEL_HOST, principal, signed)
        if verdict is not None or signed is None:
            await self._refused("model_host.add", verdict or HostVerdict.PASSKEY_FAILED, principal, now,
                                cleaned.label)  # fmt: skip
            return verdict or HostVerdict.PASSKEY_FAILED
        row = await self._sealed_row(cleaned, report, principal, signed, now)
        draft_audit = self._draft("model_host.added", HostVerdict.DONE, principal, now, row.label,
                                  target=row.host_id, details={"kind": row.kind, "auth": row.auth,
                                  "uses": ",".join(u for u in USES if u in row.uses)})  # fmt: skip
        if not await self._rows.add(row, self._ledger.chained(draft_audit)):
            await self._forget_slots(row, others=())
            await self._refused("model_host.add", HostVerdict.LABEL_TAKEN, principal, now, row.label)
            return HostVerdict.LABEL_TAKEN
        self._passed.pop(fingerprint(cleaned), None)  # one passed test adds one host
        self._said("model_host.added", HostVerdict.DONE, principal, row.label)
        return HostVerdict.DONE

    async def _sealed_row(
        self, draft: HostDraft, report: HostTestReport, principal: Principal, signed: datetime, now: datetime
    ) -> ModelHostRow:
        """The new row, its secrets sealed first under its own id (named by the row, never copied into it)."""
        host_id = uuid4()
        key_ref = access_ref = None
        secrets = draft.secrets
        if secrets.api_key is not None and self._slots is not None:
            await self._slots(host_id, KEY_NAME).save(secrets.api_key)
            key_ref = slot_ref(host_id, KEY_NAME)
        if secrets.access_id is not None and secrets.access_secret is not None and self._slots is not None:
            await self._slots(host_id, ACCESS_NAME).save(
                sealed_token(secrets.access_id, secrets.access_secret)
            )
            access_ref = slot_ref(host_id, ACCESS_NAME)
        price_in, price_out = _prices(draft)
        return ModelHostRow(
            host_id=host_id,
            label=draft.label,
            kind=_kind(draft.kind),
            base_url=draft.base_url,
            upstream_model=draft.upstream_model,
            uses=frozenset(u for u in USES if u in draft.uses),
            trust="cloud",
            auth=_auth(draft.auth),
            key_ref=key_ref,
            access_ref=access_ref,
            context_tokens=report.context_tokens,
            embed_dims=report.embed_dims,
            verdict=report.verdict,
            tested_at=report.tested_at,
            answered_model=report.answered_model,
            changed_by=principal.actor,
            changed_at=now,
            step_up_at=signed,
            created_at=now,
            price_in_usd=price_in,
            price_out_usd=price_out,
        )

    # ---------------------------------------------------------------- trust

    async def _trustable(self, label: str, attested: bool, now: datetime) -> ModelHostRow | HostVerdict:
        """The host that may be marked private now, or why not (Decision 3, a to c)."""
        row = await self._live(label)
        if row is None:
            return HostVerdict.UNKNOWN_HOST
        if row.trust == "private":
            return HostVerdict.ALREADY_PRIVATE
        if host_is_known_cloud(host_from_row(row)):
            return HostVerdict.KNOWN_CLOUD
        if not attested:
            return HostVerdict.NEEDS_ATTESTATION
        if row.verdict != PASSED or row.tested_at is None or now - row.tested_at > TRUST_TEST_MAX_AGE:
            return HostVerdict.NEEDS_TEST
        return row

    async def trust_options(self, label: str, *, attested: bool) -> dict[str, object]:
        """Windows Hello options to sign marking exactly this host private; refused first if it cannot be."""
        found = await self._trustable(label, attested, self._clock())
        if isinstance(found, HostVerdict):
            raise PasskeyError(found.value)
        return await self._passkeys.step_up_options(
            trust_purpose(found.host_id, found.base_url, found.upstream_model)
        )

    async def trust(
        self, label: str, *, attested: bool, credential: dict[str, object] | None, principal: Principal
    ) -> HostVerdict:
        """Mark a host private (the owner alone, with the attestation and a passkey): a new row, a new id."""
        now = self._clock()
        found: ModelHostRow | HostVerdict = self._judge(Operation.TRUST_MODEL_HOST, principal, now) or (
            await self._trustable(label, attested, now)
        )
        if isinstance(found, HostVerdict):
            await self._refused("model_host.trust", found, principal, now, label)
            return found
        if credential is None:
            return HostVerdict.NEEDS_PASSKEY
        purpose = trust_purpose(found.host_id, found.base_url, found.upstream_model)
        signed = await self._passkeys.step_up(purpose, credential, by=principal)
        verdict = self._signed(Operation.TRUST_MODEL_HOST, principal, signed)
        if verdict is not None or signed is None:
            await self._refused(
                "model_host.trust", verdict or HostVerdict.PASSKEY_FAILED, principal, now, label
            )
            return verdict or HostVerdict.PASSKEY_FAILED
        return await self._replace(
            found, "private", principal, now=now, signed=signed, action="model_host.trusted"
        )

    async def distrust(self, label: str, *, principal: Principal) -> HostVerdict:
        """Take a host's private trust away (it only closes doors): a new ``cloud`` row, a new id."""
        now = self._clock()
        row = self._judge(Operation.UNTRUST_MODEL_HOST, principal, now) or await self._found(label)
        if not isinstance(row, HostVerdict) and row.trust != "private":
            row = HostVerdict.NOT_PRIVATE
        if isinstance(row, HostVerdict):
            await self._refused("model_host.distrust", row, principal, now, label)
            return row
        return await self._replace(
            row, "cloud", principal, now=now, signed=None, action="model_host.distrusted"
        )

    async def _replace(  # noqa: PLR0913  # the row, its new trust, who, when, the signature, the action
        self,
        row: ModelHostRow,
        trust: Literal["private", "cloud"],
        principal: Principal,
        *,
        now: datetime,
        signed: datetime | None,
        action: str,
    ) -> HostVerdict:
        new = replace(
            row,
            host_id=uuid4(),
            trust=trust,
            changed_by=principal.actor,
            changed_at=now,
            step_up_at=signed,
            created_at=now,
            removed_at=None,
        )
        details: dict[str, DetailValue] = {"replaces": f"model_host:{row.host_id}", "trust": trust}
        draft_audit = self._draft(
            action, HostVerdict.DONE, principal, now, row.label, target=new.host_id, details=details
        )
        if not await self._rows.replace(row.host_id, new, self._ledger.chained(draft_audit)):
            await self._refused(action, HostVerdict.UNKNOWN_HOST, principal, now, row.label)
            return HostVerdict.UNKNOWN_HOST
        self._said(action, HostVerdict.DONE, principal, row.label)
        return HostVerdict.DONE

    # ---------------------------------------------------------------- jobs

    async def _assignable(  # noqa: PLR0911  # one return per reason
        self, job: str, label: str
    ) -> tuple[ModelJob, ModelHostRow] | HostVerdict:
        if job not in ASSIGNABLE:
            return HostVerdict.BAD_JOB
        known: ModelJob = next(j for j in ASSIGNABLE if j == job)
        row = await self._live(label)
        if row is None:
            return HostVerdict.UNKNOWN_HOST
        if JOB_USE[known] not in row.uses:
            return HostVerdict.WRONG_USE
        if row.verdict != PASSED:
            return HostVerdict.NEEDS_TEST
        priced = _price_problem(known, host_from_row(row), self._clock())
        if priced is not None:
            return priced
        if (await self._rows.assignments()).get(known) == row.host_id:
            return HostVerdict.ALREADY_ASSIGNED
        return known, row

    async def assign_options(self, job: str, label: str) -> dict[str, object]:
        """Windows Hello options to sign moving ``job`` to exactly this host; refused first if it can't be."""
        found = await self._assignable(job, label)
        if isinstance(found, HostVerdict):
            raise PasskeyError(found.value)
        return await self._passkeys.step_up_options(assign_purpose(found[0], found[1].host_id))

    async def assign(
        self, job: str, label: str, credential: dict[str, object] | None, *, principal: Principal
    ) -> HostVerdict:
        """Move a job to another host, once ``principal`` signed exactly that move; audited."""
        now = self._clock()
        found: tuple[ModelJob, ModelHostRow] | HostVerdict = self._judge(
            Operation.ASSIGN_MODEL_JOB, principal, now
        ) or (await self._assignable(job, label))
        if isinstance(found, HostVerdict):
            await self._refused("model_assignment.move", found, principal, now, label)
            return found
        known, row = found
        if credential is None:
            return HostVerdict.NEEDS_PASSKEY
        signed = await self._passkeys.step_up(assign_purpose(known, row.host_id), credential, by=principal)
        verdict = self._signed(Operation.ASSIGN_MODEL_JOB, principal, signed)
        if verdict is not None:
            await self._refused("model_assignment.move", verdict, principal, now, label)
            return verdict
        draft_audit = self._draft("model_assignment.moved", HostVerdict.DONE, principal, now, row.label,
                                  target=row.host_id, details={"job": known})  # fmt: skip
        if not await self._rows.assign(
            known, row.host_id, by=principal.actor, at=now, audit=self._ledger.chained(draft_audit)
        ):
            await self._refused("model_assignment.move", HostVerdict.ALREADY_ASSIGNED, principal, now, label)
            return HostVerdict.ALREADY_ASSIGNED
        self._said("model_assignment.moved", HostVerdict.DONE, principal, row.label)
        return HostVerdict.DONE

    # ---------------------------------------------------------------- removing

    async def remove(self, label: str, *, principal: Principal) -> HostVerdict:
        """Remove a host that does no job (no passkey: it only closes a door) and delete its own slots."""
        now = self._clock()
        row = self._judge(Operation.REMOVE_MODEL_HOST, principal, now) or await self._found(label)
        if isinstance(row, HostVerdict):
            await self._refused("model_host.remove", row, principal, now, label)
            return row
        draft_audit = self._draft("model_host.removed", HostVerdict.DONE, principal, now, label,
                                  target=row.host_id)  # fmt: skip
        outcome = await self._rows.remove(row.host_id, at=now, audit=self._ledger.chained(draft_audit))
        if outcome != "removed":
            verdict = HostVerdict.STILL_ASSIGNED if outcome == "assigned" else HostVerdict.UNKNOWN_HOST
            await self._refused("model_host.remove", verdict, principal, now, label)
            return verdict
        others = [r for r in await self._rows.hosts() if r.removed_at is None]
        await self._forget_slots(row, others=others)
        self._said("model_host.removed", HostVerdict.DONE, principal, label)
        return HostVerdict.DONE

    async def _forget_slots(self, row: ModelHostRow, *, others: list[ModelHostRow] | tuple[()]) -> None:
        """Delete the host's own sealed secrets (``model-<id>`` slots no live host still names)."""
        if self._slots is None:
            return
        still = {ref for other in others for ref in (other.key_ref, other.access_ref) if ref is not None}
        for ref in (row.key_ref, row.access_ref):
            found = slot_of(ref)
            if found is None or ref in still:
                continue  # an imported host's shared slots, or one a live host still uses
            try:
                await self._slots(*found).forget()
            except StoreError as exc:  # unusable anyway: no live row names it
                say(self._log, "model_host_slot_not_deleted", model=row.label, code=exc.code.value)

    # ---------------------------------------------------------------- shared

    @staticmethod
    def _judge(operation: Operation, principal: Principal, now: datetime) -> HostVerdict | None:
        """Whether ``principal`` may ask for this at all (as if signing just now, for a risky one)."""
        if not authorize(principal.role, operation, Channel.DASHBOARD, step_up_at=now, now=now).allowed:
            return HostVerdict.NOT_ALLOWED
        return None

    @staticmethod
    def _signed(operation: Operation, principal: Principal, signed: datetime | None) -> HostVerdict | None:
        """Judged at the moment ``principal``'s signature was checked; no signature, no change."""
        if signed is None:
            return HostVerdict.PASSKEY_FAILED
        decision = authorize(principal.role, operation, Channel.DASHBOARD, step_up_at=signed, now=signed)
        return None if decision.allowed else HostVerdict.NOT_ALLOWED

    def _draft(  # noqa: PLR0913  # what, how it ended, who, when, which host, and what else
        self,
        action: str,
        verdict: HostVerdict,
        principal: Principal,
        now: datetime,
        label: str,
        *,
        target: UUID | None = None,
        details: dict[str, DetailValue] | None = None,
    ) -> AuditDraft:
        shown = label if LABEL_RULE.match(label) else "(not a usable label)"
        return AuditDraft(
            at=now,
            actor=principal.actor,
            action=action,
            outcome=AuditOutcome.ALLOW if verdict is HostVerdict.DONE else AuditOutcome.DENY,
            reason_code=verdict.value,
            correlation_id=uuid4(),
            target_ref=None if target is None else f"model_host:{target}",
            details={"label": shown, **(details or {})},
        )

    async def _refused(
        self, action: str, verdict: HostVerdict, principal: Principal, now: datetime, label: str
    ) -> None:
        self._said(action, verdict, principal, label)
        await self._ledger.record(self._draft(action, verdict, principal, now, label))

    async def _tested(
        self, label: str, report: HostTestReport, principal: Principal, now: datetime, *, saved: bool
    ) -> None:
        verdict = report.verdict or "model_host.rate_limited"
        await self._ledger.record(
            AuditDraft(
                at=now,
                actor=principal.actor,
                action="model_host.tested",
                outcome=AuditOutcome.INFO,
                reason_code=verdict,
                correlation_id=uuid4(),
                details={
                    "label": label if LABEL_RULE.match(label) else "(not a usable label)",
                    "stage": report.stage,
                    "saved": saved,
                },
            )
        )

    def _said(self, action: str, verdict: HostVerdict, principal: Principal, label: str) -> None:
        shown = label if LABEL_RULE.match(label) else "(not a usable label)"
        say(self._log, "model_host_changed", action=action, model=shown, verdict=verdict.value,
            actor=principal.actor)  # fmt: skip


def _price_problem(job: ModelJob, host: ModelHost, now: datetime) -> HostVerdict | None:
    """Whether ``host`` may do ``job`` as far as money goes (slice 6), or why not.

    Levels 2 and 2b (the dashboard chat) are not counted by the spend caps, so no paid host does them.
    Levels 3 and 4 are: a host customer data may not go to right now must carry a price there.
    """
    paid = host.kind in CLOUD_DOORS or host_price(host) is not None
    if job in CHAT_LEVELS and paid:
        return HostVerdict.PAID_CHAT
    if job in CAPPED_LEVELS and host_price(host) is None and not data_allowed(host, "customer_data", now=now):
        return HostVerdict.NEEDS_PRICE
    return None


def _auth(auth: str) -> HostAuth:
    if auth == "bearer_access":
        return "bearer_access"
    return "bearer" if auth == "bearer" else "none"


async def open_host_key(slot: KeySlot) -> SecretStr:
    """A host's own key, opened for one call; one that is not a key fails closed (``net.auth``)."""
    key = await slot.open()
    if key_problem(key.get_secret_value()) is not None:
        raise SourceError(SourceErrorCode.BAD_RESPONSE, "the sealed model host key is not a key")
    return key


__all__ = [
    "ACCESS_NAME",
    "ASSIGNABLE",
    "KEY_NAME",
    "HostDraft",
    "HostSecrets",
    "HostVerdict",
    "ModelHostControl",
    "add_purpose",
    "assign_purpose",
    "clean_base_url",
    "fingerprint",
    "normalized",
    "open_host_key",
    "parse_price",
    "short_hash",
    "slot_connector",
    "slot_of",
    "slot_ref",
]
