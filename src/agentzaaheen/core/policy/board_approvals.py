"""A workspace's "Board approvals" switch and its measure (ADR-051 slice 1, ADR-SEC-023).

When the switch is on, the Board (Claude on the tenant's own key) accepts a
chain result by itself when code says so (``runner.board_decide``). Who may
change it follows the direction of risk (``policy.access``):

- **on**, a **higher daily cap**: the owner's alone, with their own passkey
  (``BOARD_ON``, ``RAISE_BOARD_CAP``), signing exactly this workspace, on or
  off and the cap: ``step:board:{workspace}:{on|off}:{cap}``. Switching on is
  refused while no Claude key is saved (the Board would have no model);
- **off**, a **lower cap**: an admin's or the owner's, one click
  (``BOARD_OFF``, ``LOWER_BOARD_CAP``);
- members and viewers see the switch and the measure, and change nothing.

A change is kept only if the switch is still as the person saw it (compare
and swap), with its audit entry (``board.switched``) in the same transaction;
every refusal is audited too. The database holds the same rule (0074).

:meth:`BoardApprovals.read` also gives the measure (ADR-051 § Measures): this
week's decision points closed with and without a person, what waits now, and
email replies decided by people (on their own line).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID, uuid4

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal, may_on_dashboard
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Database
from agentzaaheen.core.store.board_settings import (
    BOARD_ACTOR,
    MAX_DAILY_CAP,
    BoardChange,
    BoardSettings,
    BoardSettingsRows,
    BoardWeek,
    day_start,
)

WEEK = timedelta(days=7)
KeySaved = Callable[[], Awaitable[bool]]  # whether a Claude key is saved now


class BoardVerdict(StrEnum):
    """How a change of the switch ended. Safe to log, audit and show."""

    SAVED = "board.saved"
    UNCHANGED = "board.unchanged"  # the same switch and cap: nothing written, nothing audited
    NOT_ALLOWED = "board.not_allowed"
    NEEDS_PASSKEY = "board.needs_passkey"
    PASSKEY_FAILED = "board.passkey_failed"
    NO_CLAUDE_KEY = "board.no_claude_key"
    BAD_CAP = "board.bad_cap"
    CHANGED_MEANWHILE = "board.changed_meanwhile"


@dataclass(frozen=True)
class BoardView:
    """The switch as a person sees it, what they may do with it, and this week's measure."""

    settings: BoardSettings
    accepted_today: int  # the Board's decisions today, each result sent back included (its daily cap)
    claude_key: bool
    may_switch_on: bool
    may_switch_off: bool
    week_since: datetime
    week: BoardWeek


def board_purpose(workspace_id: UUID, *, on: bool, daily_cap: int) -> str:
    """The challenge's purpose: this workspace, on or off, and this cap, and nothing else."""
    return f"step:board:{workspace_id}:{'on' if on else 'off'}:{daily_cap}"


def riskier_ops(before: BoardSettings, on: bool, daily_cap: int) -> tuple[Operation, ...]:
    """The operations a change makes, the riskier ones first (each needs its own role)."""
    ops: list[Operation] = []
    if on and not before.on:
        ops.append(Operation.BOARD_ON)
    if daily_cap > before.daily_cap:
        ops.append(Operation.RAISE_BOARD_CAP)
    if before.on and not on:
        ops.append(Operation.BOARD_OFF)
    if daily_cap < before.daily_cap:
        ops.append(Operation.LOWER_BOARD_CAP)
    return tuple(ops)


_RISKY = frozenset({Operation.BOARD_ON, Operation.RAISE_BOARD_CAP})


class BoardApprovals:
    """One tenant's workspaces' Board switches: read with the measure, and change in the direction of risk."""

    def __init__(  # the database, whose, the passkeys, the key check and the time
        self,
        db: Database,
        tenant_id: UUID,
        *,
        passkeys: StepUp | None,
        key_saved: KeySaved,
        clock: Callable[[], datetime],
    ) -> None:
        self._db = db
        self._tenant = tenant_id
        self._passkeys = passkeys
        self._key_saved = key_saved
        self._clock = clock
        self._ledger = Ledger(db, tenant_id)
        self._log = get_logger("agentzaaheen.board")

    def _rows(self, workspace_id: UUID) -> BoardSettingsRows:
        return BoardSettingsRows(self._db.scoped(self._tenant, workspace_id))

    async def read(self, workspace_id: UUID, principal: Principal) -> BoardView:
        """The switch, whether this person may change it, today's Board decisions and this week's measure."""
        now = self._clock()
        rows = self._rows(workspace_id)
        settings = await rows.get() or BoardSettings()
        since = now - WEEK
        return BoardView(
            settings=settings,
            accepted_today=await rows.decided_since(day_start(now)),
            claude_key=await self._key_saved(),
            may_switch_on=may_on_dashboard(principal.role, Operation.BOARD_ON, now),
            may_switch_off=authorize(
                principal.role, Operation.BOARD_OFF, Channel.DASHBOARD, step_up_at=None, now=now
            ).allowed,
            week_since=since,
            week=await rows.week(since),
        )

    async def options(self, workspace_id: UUID, *, on: bool, daily_cap: int) -> dict[str, object]:
        """Options for Windows Hello to sign exactly this switch here; refused for a cap out of range."""
        if not 0 <= daily_cap <= MAX_DAILY_CAP:
            raise PasskeyError(BoardVerdict.BAD_CAP.value)
        if self._passkeys is None:
            return {}
        return await self._passkeys.step_up_options(board_purpose(workspace_id, on=on, daily_cap=daily_cap))

    async def change(  # one return per refusal, read top to bottom
        self,
        workspace_id: UUID,
        *,
        on: bool,
        daily_cap: int | None,
        credential: dict[str, object] | None,
        principal: Principal,
    ) -> BoardVerdict:
        """Keep this switch and cap here, if ``principal`` may make this change (see the module text)."""
        now = self._clock()
        rows = self._rows(workspace_id)
        before = await rows.get() or BoardSettings()  # no settings row yet: the Board is off
        cap = before.daily_cap if daily_cap is None else daily_cap
        if not 0 <= cap <= MAX_DAILY_CAP:
            return await self._refused(workspace_id, BoardVerdict.BAD_CAP, on, 0, principal, now)
        ops = riskier_ops(before, on, cap)
        if not ops:
            return BoardVerdict.UNCHANGED
        judged = await self._judged(workspace_id, ops, on, cap, credential, principal, now)
        if judged is BoardVerdict.NEEDS_PASSKEY:
            return judged  # a prompt for Windows Hello, not a decision: nothing is audited yet
        if isinstance(judged, BoardVerdict):
            return await self._refused(workspace_id, judged, on, cap, principal, now)
        change = BoardChange(on, cap, before.kinds_off, principal.actor, now, step_up_at=judged)
        audit = self._ledger.chained(self._draft(workspace_id, BoardVerdict.SAVED, on, cap, principal, now))
        if not await rows.change(change, before=before, audit=audit):
            return await self._refused(workspace_id, BoardVerdict.CHANGED_MEANWHILE, on, cap, principal, now)
        say(self._log, "board_switched", workspace=str(workspace_id), verdict=BoardVerdict.SAVED.value,
            setting="on" if on else "off", count=cap)  # fmt: skip
        return BoardVerdict.SAVED

    async def _judged(  # noqa: PLR0913, PLR0917  # the change and who signs it
        self,
        workspace_id: UUID,
        ops: tuple[Operation, ...],
        on: bool,
        cap: int,
        credential: dict[str, object] | None,
        principal: Principal,
        now: datetime,
    ) -> BoardVerdict | datetime | None:
        """Why ``principal`` may not make this change, or when their passkey signed it (``None``: no need)."""
        risky = [op for op in ops if op in _RISKY]
        if not risky:
            allowed = all(
                authorize(principal.role, op, Channel.DASHBOARD, step_up_at=None, now=now).allowed
                for op in ops
            )
            return None if allowed else BoardVerdict.NOT_ALLOWED
        # Would a fresh signature let this person make every part of it? If not, nothing is signed.
        if self._passkeys is None or not all(may_on_dashboard(principal.role, op, now) for op in ops):
            return BoardVerdict.NOT_ALLOWED
        if Operation.BOARD_ON in ops and not await self._key_saved():
            return BoardVerdict.NO_CLAUDE_KEY
        if credential is None:
            return BoardVerdict.NEEDS_PASSKEY
        purpose = board_purpose(workspace_id, on=on, daily_cap=cap)
        signed = await self._passkeys.step_up(purpose, credential, by=principal)
        return BoardVerdict.PASSKEY_FAILED if signed is None else signed

    async def _refused(  # noqa: PLR0913, PLR0917  # each is a separate audit field
        self,
        workspace_id: UUID,
        verdict: BoardVerdict,
        on: bool,
        cap: int,
        principal: Principal,
        now: datetime,
    ) -> BoardVerdict:
        say(self._log, "board_switched", workspace=str(workspace_id), verdict=verdict.value,
            setting="on" if on else "off", count=cap)  # fmt: skip
        await self._ledger.record(self._draft(workspace_id, verdict, on, cap, principal, now))
        return verdict

    def _draft(  # noqa: PLR0913, PLR0917  # each is a separate audit field
        self,
        workspace_id: UUID,
        verdict: BoardVerdict,
        on: bool,
        cap: int,
        principal: Principal,
        now: datetime,
    ) -> AuditDraft:
        return AuditDraft(
            at=now,
            actor=principal.actor,
            action="board.switched",
            outcome=AuditOutcome.ALLOW if verdict is BoardVerdict.SAVED else AuditOutcome.DENY,
            reason_code=verdict.value,
            correlation_id=uuid4(),
            project_id=workspace_id,
            target_ref=f"settings:board:{BOARD_ACTOR}",
            details={"verdict": verdict.value, "on": on, "daily_cap": cap},
        )


__all__ = ["WEEK", "BoardApprovals", "BoardVerdict", "BoardView", "board_purpose", "riskier_ops"]
