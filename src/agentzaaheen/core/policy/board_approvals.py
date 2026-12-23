"""A workspace's "Board approvals" switch and its measure (ADR-051 slice 1, ADR-SEC-023).

When the switch is on, the Board (Claude on the tenant's own key) accepts a
chain result by itself when code says so (``runner.board_decide``). Who may
change it follows the direction of risk (``policy.access``):

- **on**, a **higher daily cap**, a **kind put back**: the owner's alone, with
  their own passkey (``BOARD_ON``, ``RAISE_BOARD_CAP``,
  ``PUT_BOARD_KIND_BACK``), signing exactly this workspace, on or off, the cap
  and the kinds taken off: ``step:board:{workspace}:{on|off}:{cap}:{kinds off}``.
  Switching on is refused while no Claude key is saved (the Board would have
  no model);
- **off**, a **lower cap**, a **kind taken off**: an admin's or the owner's,
  one click (``BOARD_OFF``, ``LOWER_BOARD_CAP``, ``TAKE_BOARD_KIND_OFF``);
- members and viewers see the switch and the measure, and change nothing.

A person only ever takes a kind of the code's list (``policy.board_list``) off
or puts it back; any other kind is refused (``board.unknown_kind``). What a
change leaves out stays as it is kept.

A change is kept only if the switch is still as the person saw it (compare
and swap), with its audit entry (``board.switched``) in the same transaction;
every refusal is audited too. The database holds the same rule (0074).

:meth:`BoardApprovals.read` also gives the measure (ADR-051 § Measures): this
week's decision points closed with and without a person, what waits now, and
email replies decided by people (on their own line).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID, uuid4

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.board_list import BOARD_LIST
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
    UNCHANGED = "board.unchanged"  # the same switch, cap and kinds: nothing written, nothing audited
    NOT_ALLOWED = "board.not_allowed"
    NEEDS_PASSKEY = "board.needs_passkey"
    PASSKEY_FAILED = "board.passkey_failed"
    NO_CLAUDE_KEY = "board.no_claude_key"
    BAD_CAP = "board.bad_cap"
    UNKNOWN_KIND = "board.unknown_kind"  # not a kind of the code's list: never kept, on or off
    CHANGED_MEANWHILE = "board.changed_meanwhile"


@dataclass(frozen=True)
class BoardView:
    """The switch as a person sees it, what they may do with it, and this week's measure."""

    settings: BoardSettings
    accepted_today: int  # the Board's decisions today, each result sent back included (its daily cap)
    claude_key: bool
    may_switch_on: bool
    may_switch_off: bool
    may_raise_cap: bool
    may_lower_cap: bool
    may_put_kind_back: bool
    may_take_kind_off: bool
    week_since: datetime
    week: BoardWeek


def board_purpose(workspace_id: UUID, *, on: bool, daily_cap: int, kinds_off: Collection[str]) -> str:
    """The challenge's purpose: this workspace, on or off, this cap, these kinds off, and nothing else."""
    kinds = ".".join(sorted(kinds_off)) or "none"
    return f"step:board:{workspace_id}:{'on' if on else 'off'}:{daily_cap}:{kinds}"


def riskier_ops(before: BoardSettings, after: BoardSettings) -> tuple[Operation, ...]:
    """The operations a change makes, the riskier ones first (each needs its own role)."""
    was_off, now_off = set(before.kinds_off), set(after.kinds_off)
    made = (
        (Operation.BOARD_ON, after.on and not before.on),
        (Operation.RAISE_BOARD_CAP, after.daily_cap > before.daily_cap),
        (Operation.PUT_BOARD_KIND_BACK, bool(was_off - now_off)),
        (Operation.BOARD_OFF, before.on and not after.on),
        (Operation.LOWER_BOARD_CAP, after.daily_cap < before.daily_cap),
        (Operation.TAKE_BOARD_KIND_OFF, bool(now_off - was_off)),
    )
    return tuple(op for op, does in made if does)


def _after(
    before: BoardSettings, on: bool | None, daily_cap: int | None, kinds: Mapping[str, bool] | None
) -> BoardSettings | BoardVerdict:
    """The settings a change asks for (what it leaves out stays), or why nobody may ask for them."""
    cap = before.daily_cap if daily_cap is None else daily_cap
    if not 0 <= cap <= MAX_DAILY_CAP:
        return BoardVerdict.BAD_CAP
    wanted = kinds or {}
    if not set(wanted) <= {kind.value for kind in BOARD_LIST}:
        return BoardVerdict.UNKNOWN_KIND
    off = (set(before.kinds_off) | {k for k, may in wanted.items() if not may}) - {
        k for k, may in wanted.items() if may
    }
    return replace(before, on=before.on if on is None else on, daily_cap=cap, kinds_off=tuple(sorted(off)))


_RISKY = frozenset({Operation.BOARD_ON, Operation.RAISE_BOARD_CAP, Operation.PUT_BOARD_KIND_BACK})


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

    async def key_saved(self) -> bool:
        """Whether a Claude key is saved now: without one the Board cannot be switched on."""
        return await self._key_saved()

    async def read(self, workspace_id: UUID, principal: Principal) -> BoardView:
        """The switch, whether this person may change it, today's Board decisions and this week's measure."""
        now = self._clock()
        rows = self._rows(workspace_id)
        settings = await rows.get() or BoardSettings()
        since = now - WEEK

        def signed(op: Operation) -> bool:
            return may_on_dashboard(principal.role, op, now)

        def at_once(op: Operation) -> bool:
            return authorize(principal.role, op, Channel.DASHBOARD, step_up_at=None, now=now).allowed

        return BoardView(
            settings=settings,
            accepted_today=await rows.decided_since(day_start(now)),
            claude_key=await self._key_saved(),
            may_switch_on=signed(Operation.BOARD_ON),
            may_switch_off=at_once(Operation.BOARD_OFF),
            may_raise_cap=signed(Operation.RAISE_BOARD_CAP),
            may_lower_cap=at_once(Operation.LOWER_BOARD_CAP),
            may_put_kind_back=signed(Operation.PUT_BOARD_KIND_BACK),
            may_take_kind_off=at_once(Operation.TAKE_BOARD_KIND_OFF),
            week_since=since,
            week=await rows.week(since),
        )

    async def options(
        self,
        workspace_id: UUID,
        *,
        on: bool | None = None,
        daily_cap: int | None = None,
        kinds: Mapping[str, bool] | None = None,
    ) -> dict[str, object]:
        """Options for Windows Hello to sign exactly this change here; refused for a bad cap or kind."""
        before = await self._rows(workspace_id).get() or BoardSettings()
        after = _after(before, on, daily_cap, kinds)
        if isinstance(after, BoardVerdict):
            raise PasskeyError(after.value)
        if self._passkeys is None:
            return {}
        return await self._passkeys.step_up_options(_purpose(workspace_id, after))

    async def change(  # noqa: PLR0913  # the workspace, each part of the change, the signature and who
        self,
        workspace_id: UUID,
        *,
        on: bool | None = None,
        daily_cap: int | None = None,
        kinds: Mapping[str, bool] | None = None,
        credential: dict[str, object] | None,
        principal: Principal,
        signed_at: datetime | None = None,
    ) -> BoardVerdict:
        """Keep this change here, if ``principal`` may make it (see the module text).

        ``kinds``: whether the Board may decide each kind named; what is left out stays as it is.
        ``signed_at``: when the person signed a change that names this one (a project's setup).
        """
        now = self._clock()
        rows = self._rows(workspace_id)
        before = await rows.get() or BoardSettings()  # no settings row yet: the Board is off
        after = _after(before, on, daily_cap, kinds)
        if isinstance(after, BoardVerdict):  # what was asked is not kept anywhere, the audit log included
            return await self._refused(workspace_id, after, before, principal, now)
        ops = riskier_ops(before, after)
        if not ops:
            return BoardVerdict.UNCHANGED
        judged = await self._judged(workspace_id, ops, after, credential, principal, now, signed_at)
        if judged is BoardVerdict.NEEDS_PASSKEY:
            return judged  # a prompt for Windows Hello, not a decision: nothing is audited yet
        if isinstance(judged, BoardVerdict):
            return await self._refused(workspace_id, judged, after, principal, now)
        change = BoardChange(
            after.on, after.daily_cap, after.kinds_off, principal.actor, now, step_up_at=judged
        )
        audit = self._ledger.chained(self._draft(workspace_id, BoardVerdict.SAVED, after, principal, now))
        if not await rows.change(change, before=before, audit=audit):
            return await self._refused(workspace_id, BoardVerdict.CHANGED_MEANWHILE, after, principal, now)
        say(self._log, "board_switched", workspace=str(workspace_id), verdict=BoardVerdict.SAVED.value,
            setting="on" if after.on else "off", count=after.daily_cap)  # fmt: skip
        return BoardVerdict.SAVED

    async def _judged(  # noqa: PLR0913, PLR0917  # the change and who signs it
        self,
        workspace_id: UUID,
        ops: tuple[Operation, ...],
        after: BoardSettings,
        credential: dict[str, object] | None,
        principal: Principal,
        now: datetime,
        signed_at: datetime | None,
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
        if signed_at is not None:
            fresh = all(
                authorize(principal.role, op, Channel.DASHBOARD, step_up_at=signed_at, now=now).allowed
                for op in risky
            )
            return signed_at if fresh else BoardVerdict.NOT_ALLOWED
        if credential is None:
            return BoardVerdict.NEEDS_PASSKEY
        signed = await self._passkeys.step_up(_purpose(workspace_id, after), credential, by=principal)
        return BoardVerdict.PASSKEY_FAILED if signed is None else signed

    async def _refused(  # each is a separate audit field
        self,
        workspace_id: UUID,
        verdict: BoardVerdict,
        wanted: BoardSettings,
        principal: Principal,
        now: datetime,
    ) -> BoardVerdict:
        say(self._log, "board_switched", workspace=str(workspace_id), verdict=verdict.value,
            setting="on" if wanted.on else "off", count=wanted.daily_cap)  # fmt: skip
        await self._ledger.record(self._draft(workspace_id, verdict, wanted, principal, now))
        return verdict

    def _draft(  # each is a separate audit field
        self,
        workspace_id: UUID,
        verdict: BoardVerdict,
        wanted: BoardSettings,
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
            details={
                "verdict": verdict.value,
                "on": wanted.on,
                "daily_cap": wanted.daily_cap,
                "kinds_off": ",".join(wanted.kinds_off) or None,
            },
        )


def _purpose(workspace_id: UUID, after: BoardSettings) -> str:
    return board_purpose(workspace_id, on=after.on, daily_cap=after.daily_cap, kinds_off=after.kinds_off)


__all__ = ["WEEK", "BoardApprovals", "BoardVerdict", "BoardView", "board_purpose", "riskier_ops"]
