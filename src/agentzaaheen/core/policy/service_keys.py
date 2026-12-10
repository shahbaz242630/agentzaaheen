"""The service keys, sealed in the vault from the page (ADR-047 slice 5b-1): web search, Monitoring, traces.

Four keys let an install reach the outside services it reads or writes to,
and each is a secret (whoever has it spends our search credit, reads our
checks or writes into our trace store):

- ``exa`` and ``tavily``: the two outside web searches an agent's
  ``web.search`` tries (``tools.dashboard_search``);
- ``healthchecks``: the Healthchecks **read-only** API key Monitoring reads
  every check with (``tools.dashboard_healthchecks``);
- ``traces``: the Grafana **send-only** token the dashboard's traces go out
  with (``tools.dashboard_tracing``). The trace store's address and stack id
  stay in ``otel.txt`` in the config folder: neither is a secret, the folder
  travels in every backup, and one place for them means no rule for which
  copy wins.

They live in the install's own workspace, each in its own slot of the
connector ``services``, so every backup carries them and a customer sets them
up alone on the page (white label first). It is #178's pattern (the alert
keys, :mod:`agentzaaheen.core.policy.alert_keys`) exactly, as a sibling: its
verdict codes and audit action are the page's and the audit log's contract,
so they are not reused for other settings.

Saving and removing are the **owner's** alone, each signed with their own
passkey for exactly that change (``step:services:{tenant}:{setting}:{hash}``).
**Testing** needs the owner too but no passkey; only the Healthchecks key has
a test (one read-only list of the checks, which costs nothing). Exa and
Tavily have none on purpose: each search is billed or counted against the
month's cap, and neither offers a free read that proves a key. The traces
token has none either: a test span would write into the trace store. The page
never gets a value back: only whether one is saved, its last four characters
(to the owner) and when. Every decision is audited (``settings.service_key``,
never a value) and logged in plain words.

The dashboard reads the saved values once, at start; a change is used from the
next start (the page says so). A value handed in as a server credential or
environment variable wins over the saved one (``from_credential``).

This layer decides; it never touches the vault. Sealing, opening and removing
are done by the broker's slots, handed in as :class:`AlertSlot`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID, uuid4

from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy.access import Operation
from agentzaaheen.core.policy.alert_keys import AlertSlot, open_saved
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.passkey_approvals import PasskeyApprovals
from agentzaaheen.core.policy.principal import Principal, may_on_dashboard
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import AllSealedSecrets, Database

CONNECTOR = "services"
EXA_SLOT = "exa_key"
TAVILY_SLOT = "tavily_key"
HEALTHCHECKS_SLOT = "healthchecks_read_key"
TRACES_SLOT = "grafana_write_token"
AUDIT_ACTION = "settings.service_key"
MIN_KEY_CHARS = 16
MAX_KEY_CHARS = 512
SHOWN_CHARS = 4  # the owner sees at most the last four characters of a saved value
_HASH_CHARS = 16  # 64 bits of SHA-256: enough to tell values apart, far too little to learn anything


class ServiceSetting(StrEnum):
    """The four service keys (the page and the audit log name them so)."""

    EXA = "exa"
    TAVILY = "tavily"
    HEALTHCHECKS = "healthchecks"
    TRACES = "traces"


SLOTS: Mapping[ServiceSetting, str] = {
    ServiceSetting.EXA: EXA_SLOT,
    ServiceSetting.TAVILY: TAVILY_SLOT,
    ServiceSetting.HEALTHCHECKS: HEALTHCHECKS_SLOT,
    ServiceSetting.TRACES: TRACES_SLOT,
}
ALL_SLOTS = tuple(SLOTS.values())
# Only these have a test that costs nothing and changes nothing (see the module's notes).
TESTABLE = frozenset({ServiceSetting.HEALTHCHECKS})


class ServiceVerdict(StrEnum):
    """How a save, removal or test ended. Safe to log and show."""

    SAVED = "services.saved"
    REMOVED = "services.removed"
    PASSED = "services.test_passed"
    FAILED = "services.test_failed"  # the service did not take the saved key
    NEEDS_PASSKEY = "services.needs_passkey"  # sign this exact change with a passkey, then send it again
    PASSKEY_FAILED = "services.passkey_failed"
    NOT_ALLOWED = "services.not_allowed"  # only the owner changes or tests the service keys
    NO_VAULT = "services.no_vault"  # the vault's master key file was not found at start
    NOT_SET = "services.not_set"  # nothing is saved to remove or test
    NO_TEST = "services.no_test"  # this key has no free, harmless test (a search costs money)
    BAD_KEY = "services.bad_key"


def service_problem(value: SecretStr) -> ServiceVerdict | None:
    """Why ``value`` cannot be a service key, as a verdict; ``None`` if it may be one.

    One rule for all four (each vendor's key format may change; the service itself is the real check).
    """
    raw = value.get_secret_value()
    sized = MIN_KEY_CHARS <= len(raw) <= MAX_KEY_CHARS
    usable = sized and raw.isascii() and raw.isprintable() and " " not in raw
    return None if usable else ServiceVerdict.BAD_KEY


def purpose(tenant_id: UUID, setting: ServiceSetting, value: SecretStr | None) -> str:
    """The challenge's purpose: this key saved as exactly ``value`` (``None``: removed), nothing else."""
    said = "remove" if value is None else f"save\0{value.get_secret_value()}"
    digest = hashlib.sha256(said.encode("utf-8")).hexdigest()[:_HASH_CHARS]
    return f"step:services:{tenant_id}:{setting.value}:{digest}"


class ServiceTester(Protocol):
    """The one test that reaches a service (``tools.dashboard_service_keys`` in real use)."""

    async def healthchecks(self, key: SecretStr) -> bool:
        """List the checks once with the read-only ``key``; whether the read worked."""
        ...


@dataclass(frozen=True)
class ServiceKeyStatus:
    """One key as the page shows it: never the value, only its last four characters at most.

    ``from_credential``: a server credential or environment variable was used at start instead.
    ``changed``: saved or removed since this start, so it is used from the next start.
    ``testable``: the page may offer a Test button for it.
    """

    setting: ServiceSetting
    saved: bool
    ends_with: str | None
    saved_at: datetime | None
    from_credential: bool
    changed: bool
    testable: bool


@dataclass(frozen=True)
class ServiceKeysStatus:
    """Whether the vault is ready, and each key."""

    vault: bool
    settings: tuple[ServiceKeyStatus, ...]


class ServiceKeysControl:
    """Save, remove and test the service keys, as the owner. Decides; the slots seal and open."""

    def __init__(  # noqa: PLR0913  # the database, whose, its slots, the passkeys, the time, the test
        self,
        db: Database,
        tenant_id: UUID,
        workspace_id: UUID,
        *,
        slots: Mapping[str, AlertSlot],
        passkeys: PasskeyApprovals,
        clock: Callable[[], datetime],
        tester: ServiceTester,
        from_credential: frozenset[ServiceSetting] = frozenset(),
    ) -> None:
        self._tenant_id = tenant_id
        self._tenant = db.scoped(tenant_id)
        self._ledger = Ledger(db, tenant_id)
        self._workspace = workspace_id
        self._slots = slots
        self._passkeys = passkeys
        self._clock = clock
        self._tester = tester
        self._from_credential = from_credential
        self._changed: set[ServiceSetting] = set()

    @property
    def _ready(self) -> bool:
        return all(slot.ready for slot in self._slots.values())

    async def status(self) -> ServiceKeysStatus:
        """Whether the vault is ready, and each key (its value opened only for its last characters)."""
        dates = {
            cred.slot.name: cred.updated_at
            for cred in await AllSealedSecrets(self._tenant).dates()
            if (cred.slot.project_id, cred.slot.connector) == (self._workspace, CONNECTOR)
        }
        shown: list[ServiceKeyStatus] = []
        for setting, name in SLOTS.items():
            ends_with = None
            if name in dates:
                opened = await open_saved({name: self._slots[name]})
                ends_with = opened[name].get_secret_value()[-SHOWN_CHARS:] if opened else None
            shown.append(
                ServiceKeyStatus(
                    setting=setting,
                    saved=name in dates,
                    ends_with=ends_with,
                    saved_at=dates.get(name),
                    from_credential=setting in self._from_credential,
                    changed=setting in self._changed,
                    testable=setting in TESTABLE,
                )
            )
        return ServiceKeysStatus(vault=self._ready, settings=tuple(shown))

    def _may(self, principal: Principal) -> bool:
        return may_on_dashboard(principal.role, Operation.EDIT_TENANT_SETTINGS, self._clock())

    async def options(
        self, setting: ServiceSetting, value: SecretStr | None, *, principal: Principal
    ) -> dict[str, Any]:
        """Options for the owner's passkey to sign saving exactly ``value`` (``None``: removing it)."""
        if value is not None and not self._ready:  # removing needs no vault key: it only deletes
            raise PasskeyError(ServiceVerdict.NO_VAULT.value)
        if value is not None and (problem := service_problem(value)) is not None:
            raise PasskeyError(problem.value)
        if not self._may(principal):
            raise PasskeyError(ServiceVerdict.NOT_ALLOWED.value)
        return await self._passkeys.step_up_options(purpose(self._tenant_id, setting, value), principal)

    async def save(
        self,
        setting: ServiceSetting,
        value: SecretStr,
        credential: dict[str, Any] | None,
        *,
        principal: Principal,
    ) -> ServiceVerdict:
        """Seal ``value`` once the owner signed exactly it; audited either way (never the value)."""
        if not self._ready:
            return await self._decided(setting, "save", ServiceVerdict.NO_VAULT, principal)
        if (problem := service_problem(value)) is not None:
            return await self._decided(setting, "save", problem, principal)
        refused = await self._signed(setting, value, credential, principal)
        if refused is not None:
            return refused
        await self._slots[SLOTS[setting]].save(value)
        self._changed.add(setting)
        return await self._decided(setting, "save", ServiceVerdict.SAVED, principal)

    async def remove(
        self, setting: ServiceSetting, credential: dict[str, Any] | None, *, principal: Principal
    ) -> ServiceVerdict:
        """Empty this key's slot once the owner signed removing it; audited either way."""
        refused = await self._signed(setting, None, credential, principal)
        if refused is not None:
            return refused
        if not await self._slots[SLOTS[setting]].forget():
            return await self._decided(setting, "remove", ServiceVerdict.NOT_SET, principal)
        self._changed.add(setting)
        return await self._decided(setting, "remove", ServiceVerdict.REMOVED, principal)

    async def test(self, setting: ServiceSetting, *, principal: Principal) -> ServiceVerdict:
        """Try the saved key once, where a free and harmless test exists (no passkey); audited."""
        if not self._may(principal):
            return await self._decided(setting, "test", ServiceVerdict.NOT_ALLOWED, principal)
        if setting not in TESTABLE:
            return await self._decided(setting, "test", ServiceVerdict.NO_TEST, principal)
        opened = await open_saved({SLOTS[setting]: self._slots[SLOTS[setting]]})
        if not opened:
            return await self._decided(setting, "test", ServiceVerdict.NOT_SET, principal)
        key = opened[SLOTS[setting]]
        passed = service_problem(key) is None and await self._tester.healthchecks(key)
        verdict = ServiceVerdict.PASSED if passed else ServiceVerdict.FAILED
        return await self._decided(setting, "test", verdict, principal)

    async def _signed(
        self,
        setting: ServiceSetting,
        value: SecretStr | None,
        credential: dict[str, Any] | None,
        principal: Principal,
    ) -> ServiceVerdict | None:
        """``None`` once the owner signed exactly this change; else the refusal (audited unless asked)."""
        action = "remove" if value is None else "save"
        if not self._may(principal):
            return await self._decided(setting, action, ServiceVerdict.NOT_ALLOWED, principal)
        if credential is None:
            return ServiceVerdict.NEEDS_PASSKEY
        wanted = purpose(self._tenant_id, setting, value)
        signed = await self._passkeys.step_up(wanted, credential, by=principal)
        if signed is None:
            return await self._decided(setting, action, ServiceVerdict.PASSKEY_FAILED, principal)
        return None

    async def _decided(
        self, setting: ServiceSetting, action: str, verdict: ServiceVerdict, principal: Principal
    ) -> ServiceVerdict:
        say(
            get_logger("agentzaaheen.services"),
            "service_key_decided",
            setting=setting.value,
            action=action,
            verdict=verdict.value,
        )
        allowed = verdict in {ServiceVerdict.SAVED, ServiceVerdict.REMOVED, ServiceVerdict.PASSED}
        await self._ledger.record(
            AuditDraft(
                at=self._clock(),
                actor=principal.actor,
                action=AUDIT_ACTION,
                outcome=AuditOutcome.ALLOW if allowed else AuditOutcome.DENY,
                reason_code=verdict.value,
                correlation_id=uuid4(),
                project_id=self._workspace,
                target_ref=f"credential:{CONNECTOR}:{setting.value}",
                details={"change": action},
            )
        )
        return verdict
