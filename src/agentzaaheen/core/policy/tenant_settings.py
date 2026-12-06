"""The tenant's own settings: time zone, briefing times, meeting day, names (white label A3).

The product used to assume one owner in Dubai under our brand. Each tenant
now has its own:

- ``time_zone``: an IANA zone this computer knows (``Asia/Dubai``);
- ``briefing_gather_time`` and ``briefing_send_time``: ``HH:MM``, 24-hour,
  gathering before sending;
- ``weekly_meeting_day``: ``monday`` to ``sunday``;
- ``owner_display_name``: what the page calls the owner (1 to 60 characters);
- ``product_name``: the brand in the page's frame (1 to 40 characters).

Reading needs nothing. Changing needs the owner's passkey to sign exactly this
change: the challenge's purpose names the tenant and a short hash of the new
values, so a signature for one set of values cannot save another. Every save
and every refusal is audited. Only an owner may change them (ADR-042), with
their own passkey; rows and audit entries name them ``user:<uuid>``. Renaming
the owner on the page changes no identity.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import datetime, time
from enum import StrEnum
from functools import cache
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import available_timezones

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy.access import Operation
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.passkey_approvals import PasskeyApprovals
from agentzaaheen.core.policy.principal import Principal, may_on_dashboard
from agentzaaheen.core.scheduler import BRIEF_AT, DEFAULT_ZONE, GATHER_AT, MEETING_DAY, WEEKDAYS
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Database, SettingsRow, TenantSettingsRows

DEFAULT_OWNER = "Chairman"
DEFAULT_PRODUCT = "Agent Zaaheen"
MAX_ZONE_CHARS = 64
MAX_OWNER_CHARS = 60
MAX_PRODUCT_CHARS = 40
_TIME = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$", re.ASCII)  # never other scripts' digits
_HASH_CHARS = 16  # 64 bits of SHA-256: enough to tell two changes apart


class SettingsVerdict(StrEnum):
    """How a save ended. Safe to log and show."""

    SAVED = "settings.saved"
    NEEDS_PASSKEY = "settings.needs_passkey"  # sign this exact change with Windows Hello, then send it again
    PASSKEY_FAILED = "settings.passkey_failed"
    NOT_ALLOWED = "settings.not_allowed"  # this person's role may not make this change
    BAD_ZONE = "settings.bad_zone"  # not a time zone this computer knows
    BAD_TIME = "settings.bad_time"  # not HH:MM, 24-hour
    BAD_ORDER = "settings.bad_order"  # the summaries must be gathered before the briefing goes
    BAD_DAY = "settings.bad_day"
    BAD_NAME = "settings.bad_name"  # empty, too long, or holding control characters


def _hhmm(at: time) -> str:
    return at.strftime("%H:%M")


@dataclass(frozen=True)
class TenantSettings:
    """One tenant's settings, as the page shows and sends them. The defaults are today's behaviour."""

    time_zone: str = DEFAULT_ZONE
    briefing_gather_time: str = _hhmm(GATHER_AT)
    briefing_send_time: str = _hhmm(BRIEF_AT)
    weekly_meeting_day: str = WEEKDAYS[MEETING_DAY]
    owner_display_name: str = DEFAULT_OWNER
    product_name: str = DEFAULT_PRODUCT


DEFAULT_SETTINGS = TenantSettings()


@dataclass(frozen=True)
class SavedSettings:
    """The settings in use, and when they were last saved (``None``: never, so the defaults)."""

    settings: TenantSettings
    changed_at: datetime | None


@cache
def known_zones() -> frozenset[str]:
    """Every IANA zone this computer knows (from ``tzdata`` on Windows), read once."""
    return frozenset(available_timezones())


def cleaned(wanted: TenantSettings) -> TenantSettings:
    """The same settings with spaces trimmed from the ends of each text (what is checked and saved)."""
    return replace(
        wanted,
        time_zone=wanted.time_zone.strip(),
        briefing_gather_time=wanted.briefing_gather_time.strip(),
        briefing_send_time=wanted.briefing_send_time.strip(),
        weekly_meeting_day=wanted.weekly_meeting_day.strip().lower(),
        owner_display_name=wanted.owner_display_name.strip(),
        product_name=wanted.product_name.strip(),
    )


# Control, surrogate, private and unassigned characters, and the marks that reverse text (spoofing).
_REFUSED_CATEGORIES = frozenset({"Cc", "Cs", "Co", "Cn"})
_BIDI_CONTROLS = frozenset(chr(code) for code in (*range(0x202A, 0x202F), *range(0x2066, 0x206A)))


def _name_ok(name: str, most: int) -> bool:
    return 1 <= len(name) <= most and not any(
        unicodedata.category(ch) in _REFUSED_CATEGORIES or ch in _BIDI_CONTROLS for ch in name
    )


def settings_problem(wanted: TenantSettings) -> SettingsVerdict | None:  # noqa: PLR0911  # one return per rule
    """Why ``wanted`` (already :func:`cleaned`) cannot be saved; ``None`` if it can."""
    zone = wanted.time_zone
    if len(zone) > MAX_ZONE_CHARS or zone not in known_zones():
        return SettingsVerdict.BAD_ZONE
    if not (_TIME.fullmatch(wanted.briefing_gather_time) and _TIME.fullmatch(wanted.briefing_send_time)):
        return SettingsVerdict.BAD_TIME
    if not wanted.briefing_gather_time < wanted.briefing_send_time:  # HH:MM compares as text
        return SettingsVerdict.BAD_ORDER
    if wanted.weekly_meeting_day not in WEEKDAYS:
        return SettingsVerdict.BAD_DAY
    if not _name_ok(wanted.owner_display_name, MAX_OWNER_CHARS):
        return SettingsVerdict.BAD_NAME
    if not _name_ok(wanted.product_name, MAX_PRODUCT_CHARS):
        return SettingsVerdict.BAD_NAME
    return None


def purpose(tenant_id: UUID, wanted: TenantSettings) -> str:
    """The challenge's purpose: names exactly these values, so its signature fits no other change."""
    text = json.dumps(asdict(wanted), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return f"step:settings:{tenant_id}:{hashlib.sha256(text.encode('utf-8')).hexdigest()[:_HASH_CHARS]}"


def settings_of(row: SettingsRow | None) -> TenantSettings:
    """The settings a saved row holds; no row means the defaults."""
    if row is None:
        return DEFAULT_SETTINGS
    return TenantSettings(
        time_zone=row.time_zone,
        briefing_gather_time=_hhmm(row.briefing_gather_time),
        briefing_send_time=_hhmm(row.briefing_send_time),
        weekly_meeting_day=row.weekly_meeting_day,
        owner_display_name=row.owner_display_name,
        product_name=row.product_name,
    )


def _time_of(hhmm: str) -> time:
    hours, minutes = hhmm.split(":")
    return time(int(hours), int(minutes))


class TenantSettingsControl:
    """Read the tenant's settings, and change them once Windows Hello signed the change. Acts as the owner."""

    def __init__(
        self,
        db: Database,
        tenant_id: UUID,
        *,
        passkeys: PasskeyApprovals,
        clock: Callable[[], datetime],
    ) -> None:
        self._tenant_id = tenant_id
        self._rows = TenantSettingsRows(db.scoped(tenant_id))
        self._ledger = Ledger(db, tenant_id)
        self._passkeys = passkeys
        self._clock = clock

    async def read(self) -> SavedSettings:
        """The settings in use now (the defaults until the first save)."""
        row = await self._rows.get()
        return SavedSettings(settings_of(row), None if row is None else row.changed_at)

    async def options(self, wanted: TenantSettings) -> dict[str, Any]:
        """Options for Windows Hello to sign changing to exactly ``wanted``; refused if a rule breaks."""
        values = cleaned(wanted)
        problem = settings_problem(values)
        if problem is not None:
            raise PasskeyError(problem.value)
        return await self._passkeys.step_up_options(purpose(self._tenant_id, values))

    async def save(
        self, wanted: TenantSettings, credential: dict[str, Any] | None, *, principal: Principal
    ) -> SettingsVerdict:
        """Save ``wanted`` once Windows Hello has signed this exact change; audited either way."""
        now = self._clock()
        values = cleaned(wanted)
        problem = settings_problem(values)
        if problem is not None:
            return await self._decided(problem, now, principal)
        if not may_on_dashboard(principal.role, Operation.EDIT_TENANT_SETTINGS, now):
            return await self._decided(SettingsVerdict.NOT_ALLOWED, now, principal)
        if credential is None:
            return SettingsVerdict.NEEDS_PASSKEY
        signed_at = await self._passkeys.step_up(purpose(self._tenant_id, values), credential, by=principal)
        if signed_at is None:
            return await self._decided(SettingsVerdict.PASSKEY_FAILED, now, principal)
        row = SettingsRow(
            time_zone=values.time_zone,
            briefing_gather_time=_time_of(values.briefing_gather_time),
            briefing_send_time=_time_of(values.briefing_send_time),
            weekly_meeting_day=values.weekly_meeting_day,
            owner_display_name=values.owner_display_name,
            product_name=values.product_name,
            changed_by=principal.actor,
            changed_at=now,
        )
        await self._rows.put(row, step_up_at=signed_at)
        return await self._decided(SettingsVerdict.SAVED, now, principal)

    async def _decided(
        self, verdict: SettingsVerdict, now: datetime, principal: Principal
    ) -> SettingsVerdict:
        say(get_logger("agentzaaheen.settings"), "tenant_settings_decided", verdict=verdict.value)
        await self._ledger.record(
            AuditDraft(
                at=now,
                actor=principal.actor,
                action="settings.save",
                outcome=AuditOutcome.ALLOW if verdict is SettingsVerdict.SAVED else AuditOutcome.DENY,
                reason_code=verdict.value,
                correlation_id=uuid4(),
                target_ref="settings:tenant",
            )
        )
        return verdict
