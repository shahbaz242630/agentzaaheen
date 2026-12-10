"""The alert keys, sealed in the vault from the page (ADR-047 slice 2): phone alerts, briefing ping, SLOs.

Three settings let an install reach its owner and measure itself, and each is
a secret (whoever knows it can read or fake the alerts):

- ``ntfy``: the ntfy topic that uptime alerts and the morning briefing go to;
- ``healthchecks``: the Healthchecks ping address told after each sent briefing;
- ``checker``: the external checker's Cloudflare D1 read key, with its
  ``ACCOUNT_ID/DATABASE_ID`` (the uptime targets' numbers).

They live in the install's own workspace, each in its own slot of the
connector ``alerts``, so every backup carries them and a customer sets them
up alone on the page, with no terminal (white label first).

Saving and removing are the **owner's** alone, each signed with their own
passkey for exactly that change: the challenge's purpose names the tenant, the
setting and a short hash of the new value (or "remove"), so a signature fits
nothing else. **Testing** needs the owner too but no passkey: it uses the saved
value (the ntfy test sends one short message, refused while this copy is in
standby; the D1 test reads once; the Healthchecks test only checks the address,
because a ping would tell Healthchecks a briefing ran when none did). The page
is never given a value back: only whether one is saved, its last four
characters and when. Every decision is audited (``settings.alert_key``, never
a value) and logged in plain words.

The dashboard reads the saved values once, at start; a change is used from
the next start (the page says so). A value handed in as a server credential or
environment variable wins over the saved one (``from_credential``).

This layer decides; it never touches the vault. Sealing, opening and removing
are done by the broker's slots, handed in as :class:`AlertSlot`.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID, uuid4

from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.net import HEALTHCHECKS_PING_HOST, NetError, NetPolicy, check_ping_url, usable_topic
from agentzaaheen.core.policy.access import Operation
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.claude_key import KeySlot
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.passkey_approvals import PasskeyApprovals
from agentzaaheen.core.policy.principal import Principal, may_on_dashboard
from agentzaaheen.core.sdk import SourceError, get_logger, say
from agentzaaheen.core.store import AllSealedSecrets, Database

CONNECTOR = "alerts"
NTFY_SLOT = "ntfy_topic"
PING_SLOT = "briefing_ping"
CHECKER_KEY_SLOT = "checker_key"
CHECKER_DB_SLOT = "checker_db"
AUDIT_ACTION = "settings.alert_key"
# The external checker's D1: Cloudflare's 32-hex account id, a slash, the database's uuid.
CHECKER_DB = re.compile(r"^(?P<account>[0-9a-f]{32})/(?P<database>[0-9a-f-]{36})$")
MIN_KEY_CHARS = 20
MAX_KEY_CHARS = 256
SHOWN_CHARS = 4  # the page sees at most the last four characters of a saved value
_HASH_CHARS = 16  # 64 bits of SHA-256: enough to tell values apart, far too little to learn anything


class AlertSetting(StrEnum):
    """The three alert settings (the page and the audit log name them so)."""

    NTFY = "ntfy"
    HEALTHCHECKS = "healthchecks"
    CHECKER = "checker"


# Each setting's slots; the first holds the value shown (its last four characters).
SLOTS: Mapping[AlertSetting, tuple[str, ...]] = {
    AlertSetting.NTFY: (NTFY_SLOT,),
    AlertSetting.HEALTHCHECKS: (PING_SLOT,),
    AlertSetting.CHECKER: (CHECKER_KEY_SLOT, CHECKER_DB_SLOT),
}
ALL_SLOTS = tuple(name for names in SLOTS.values() for name in names)


class AlertVerdict(StrEnum):
    """How a save, removal or test ended. Safe to log and show."""

    SAVED = "alerts.saved"
    REMOVED = "alerts.removed"
    PASSED = "alerts.test_passed"
    FAILED = "alerts.test_failed"  # the service did not take the saved value
    NEEDS_PASSKEY = "alerts.needs_passkey"  # sign this exact change with a passkey, then send it again
    PASSKEY_FAILED = "alerts.passkey_failed"
    NOT_ALLOWED = "alerts.not_allowed"  # only the owner changes or tests the alert settings
    NO_VAULT = "alerts.no_vault"  # the vault's master key file was not found at start
    NOT_SET = "alerts.not_set"  # nothing is saved to remove or test
    STANDBY = "alerts.standby"  # this copy is in standby: it sends nothing, not even a test
    BAD_TOPIC = "alerts.bad_topic"
    BAD_PING = "alerts.bad_ping"
    BAD_KEY = "alerts.bad_key"
    BAD_CHECKER_DB = "alerts.bad_checker_db"


@dataclass(frozen=True)
class AlertValue:
    """What the owner typed: the secret, and for ``checker`` the ``ACCOUNT_ID/DATABASE_ID`` too."""

    secret: SecretStr
    checker_db: str | None = None


def _usable_key(raw: str) -> bool:
    sized = MIN_KEY_CHARS <= len(raw) <= MAX_KEY_CHARS
    return sized and raw.isascii() and raw.isprintable() and " " not in raw


def alert_problem(setting: AlertSetting, value: AlertValue) -> AlertVerdict | None:
    """Why ``value`` cannot be this setting, as a verdict; ``None`` if it may be one."""
    raw = value.secret.get_secret_value()
    if setting is AlertSetting.NTFY:
        return None if usable_topic(raw) else AlertVerdict.BAD_TOPIC
    if setting is AlertSetting.HEALTHCHECKS:
        try:
            check_ping_url(value.secret, NetPolicy(allowed_hosts=frozenset({HEALTHCHECKS_PING_HOST})))
        except NetError:
            return AlertVerdict.BAD_PING
        return None
    if value.checker_db is None or CHECKER_DB.fullmatch(value.checker_db) is None:
        return AlertVerdict.BAD_CHECKER_DB
    return None if _usable_key(raw) else AlertVerdict.BAD_KEY


def purpose(tenant_id: UUID, setting: AlertSetting, value: AlertValue | None) -> str:
    """The challenge's purpose: this setting saved as exactly ``value`` (``None``: removed), nothing else."""
    said = "remove" if value is None else f"save\0{value.secret.get_secret_value()}\0{value.checker_db or ''}"
    digest = hashlib.sha256(said.encode("utf-8")).hexdigest()[:_HASH_CHARS]
    return f"step:alerts:{tenant_id}:{setting.value}:{digest}"


class AlertSlot(KeySlot, Protocol):
    """One sealed slot that can also be emptied (the broker's ``SealedSlot`` in real use)."""

    async def forget(self) -> bool:
        """Delete the sealed value; False if the slot was empty."""
        ...


class AlertTester(Protocol):
    """The two tests that reach a service (``tools.dashboard_alert_keys`` in real use)."""

    async def ntfy(self, topic: SecretStr) -> bool:
        """Send one short test message to ``topic``; whether ntfy took it."""
        ...

    async def checker(self, key: SecretStr, checker_db: str) -> bool:
        """Read the checker's counts once with ``key``; whether the read worked."""
        ...


async def open_saved(slots: Mapping[str, KeySlot]) -> dict[str, SecretStr]:
    """Every saved alert value that opens, by slot name (an empty or unopenable slot is left out)."""
    found: dict[str, SecretStr] = {}
    for name, slot in slots.items():
        try:
            found[name] = await slot.open()
        except SourceError:
            continue
    return found


@dataclass(frozen=True)
class AlertKeyStatus:
    """One setting as the page shows it: never the value, only its last four characters at most.

    ``from_credential``: a server credential or environment variable was used at start instead.
    ``changed``: saved or removed since this start, so it is used from the next start.
    """

    setting: AlertSetting
    saved: bool
    ends_with: str | None
    saved_at: datetime | None
    from_credential: bool
    changed: bool


@dataclass(frozen=True)
class AlertKeysStatus:
    """Whether the vault is ready, and each setting."""

    vault: bool
    settings: tuple[AlertKeyStatus, ...]


class AlertKeysControl:
    """Save, remove and test the alert settings, as the owner. Decides; the slots seal and open."""

    def __init__(  # noqa: PLR0913  # the database, whose, its slots, the passkeys, the time, the tests
        self,
        db: Database,
        tenant_id: UUID,
        workspace_id: UUID,
        *,
        slots: Mapping[str, AlertSlot],
        passkeys: PasskeyApprovals,
        clock: Callable[[], datetime],
        tester: AlertTester,
        may_send: Callable[[], bool],
        from_credential: frozenset[AlertSetting] = frozenset(),
    ) -> None:
        """``may_send`` says whether this copy may send anything now (never in standby, ADR-047)."""
        self._tenant_id = tenant_id
        self._tenant = db.scoped(tenant_id)
        self._ledger = Ledger(db, tenant_id)
        self._workspace = workspace_id
        self._slots = slots
        self._passkeys = passkeys
        self._clock = clock
        self._tester = tester
        self._may_send = may_send
        self._from_credential = from_credential
        self._changed: set[AlertSetting] = set()

    @property
    def _ready(self) -> bool:
        return all(slot.ready for slot in self._slots.values())

    async def status(self) -> AlertKeysStatus:
        """Whether the vault is ready, and each setting (its value opened only for its last characters)."""
        dates = {
            cred.slot.name: cred.updated_at
            for cred in await AllSealedSecrets(self._tenant).dates()
            if (cred.slot.project_id, cred.slot.connector) == (self._workspace, CONNECTOR)
        }
        shown: list[AlertKeyStatus] = []
        for setting, names in SLOTS.items():
            saved = all(name in dates for name in names)
            ends_with = None
            if saved:
                opened = await open_saved({names[0]: self._slots[names[0]]})
                ends_with = opened[names[0]].get_secret_value()[-SHOWN_CHARS:] if opened else None
            shown.append(
                AlertKeyStatus(
                    setting=setting,
                    saved=saved,
                    ends_with=ends_with,
                    saved_at=dates.get(names[0]) if saved else None,
                    from_credential=setting in self._from_credential,
                    changed=setting in self._changed,
                )
            )
        return AlertKeysStatus(vault=self._ready, settings=tuple(shown))

    def _may(self, principal: Principal) -> bool:
        return may_on_dashboard(principal.role, Operation.EDIT_TENANT_SETTINGS, self._clock())

    async def options(
        self, setting: AlertSetting, value: AlertValue | None, *, principal: Principal
    ) -> dict[str, Any]:
        """Options for the owner's passkey to sign saving exactly ``value`` (``None``: removing it)."""
        if value is not None and not self._ready:  # removing needs no vault key: it only deletes
            raise PasskeyError(AlertVerdict.NO_VAULT.value)
        if value is not None and (problem := alert_problem(setting, value)) is not None:
            raise PasskeyError(problem.value)
        if not self._may(principal):
            raise PasskeyError(AlertVerdict.NOT_ALLOWED.value)
        return await self._passkeys.step_up_options(purpose(self._tenant_id, setting, value), principal)

    async def save(
        self,
        setting: AlertSetting,
        value: AlertValue,
        credential: dict[str, Any] | None,
        *,
        principal: Principal,
    ) -> AlertVerdict:
        """Seal ``value`` once the owner signed exactly it; audited either way (never the value)."""
        if not self._ready:
            return await self._decided(setting, "save", AlertVerdict.NO_VAULT, principal)
        if (problem := alert_problem(setting, value)) is not None:
            return await self._decided(setting, "save", problem, principal)
        refused = await self._signed(setting, value, credential, principal)
        if refused is not None:
            return refused
        names = SLOTS[setting]
        await self._slots[names[0]].save(value.secret)
        if setting is AlertSetting.CHECKER:
            await self._slots[CHECKER_DB_SLOT].save(SecretStr(value.checker_db or ""))
        self._changed.add(setting)
        return await self._decided(setting, "save", AlertVerdict.SAVED, principal)

    async def remove(
        self, setting: AlertSetting, credential: dict[str, Any] | None, *, principal: Principal
    ) -> AlertVerdict:
        """Empty this setting's slots once the owner signed removing it; audited either way."""
        refused = await self._signed(setting, None, credential, principal)
        if refused is not None:
            return refused
        removed = [await self._slots[name].forget() for name in SLOTS[setting]]
        if not any(removed):
            return await self._decided(setting, "remove", AlertVerdict.NOT_SET, principal)
        self._changed.add(setting)
        return await self._decided(setting, "remove", AlertVerdict.REMOVED, principal)

    async def test(self, setting: AlertSetting, *, principal: Principal) -> AlertVerdict:
        """Try the saved value once (no passkey: nothing changes); audited."""
        if not self._may(principal):
            return await self._decided(setting, "test", AlertVerdict.NOT_ALLOWED, principal)
        opened = await open_saved({name: self._slots[name] for name in SLOTS[setting]})
        if len(opened) < len(SLOTS[setting]):
            return await self._decided(setting, "test", AlertVerdict.NOT_SET, principal)
        value = AlertValue(
            opened[SLOTS[setting][0]],
            opened[CHECKER_DB_SLOT].get_secret_value() if setting is AlertSetting.CHECKER else None,
        )
        if alert_problem(setting, value) is not None:
            passed = False
        elif setting is AlertSetting.NTFY:
            if not self._may_send():
                return await self._decided(setting, "test", AlertVerdict.STANDBY, principal)
            passed = await self._tester.ntfy(value.secret)
        elif setting is AlertSetting.CHECKER:
            passed = await self._tester.checker(value.secret, value.checker_db or "")
        else:
            passed = True  # the address is checked above: a ping would fake a briefing
        verdict = AlertVerdict.PASSED if passed else AlertVerdict.FAILED
        return await self._decided(setting, "test", verdict, principal)

    async def _signed(
        self,
        setting: AlertSetting,
        value: AlertValue | None,
        credential: dict[str, Any] | None,
        principal: Principal,
    ) -> AlertVerdict | None:
        """``None`` once the owner signed exactly this change; else the refusal (audited unless asked)."""
        action = "remove" if value is None else "save"
        if not self._may(principal):
            return await self._decided(setting, action, AlertVerdict.NOT_ALLOWED, principal)
        if credential is None:
            return AlertVerdict.NEEDS_PASSKEY
        wanted = purpose(self._tenant_id, setting, value)
        signed = await self._passkeys.step_up(wanted, credential, by=principal)
        if signed is None:
            return await self._decided(setting, action, AlertVerdict.PASSKEY_FAILED, principal)
        return None

    async def _decided(
        self, setting: AlertSetting, action: str, verdict: AlertVerdict, principal: Principal
    ) -> AlertVerdict:
        say(
            get_logger("agentzaaheen.alerts"),
            "alert_key_decided",
            setting=setting.value,
            action=action,
            verdict=verdict.value,
        )
        allowed = verdict in {AlertVerdict.SAVED, AlertVerdict.REMOVED, AlertVerdict.PASSED}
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
