"""The Board accepts a routine chain result, or sends it back, when code says so (ADR-051, ADR-SEC-023).

After the Board reviewer (:mod:`~agentzaaheen.core.runner.chain_review`) kept
its note on a finished chain run, :class:`BoardDecider` decides whether the
Board (``system:board``, :data:`~agentzaaheen.core.policy.access.Role.BOARD`)
accepts the result itself. **Code decides; the model only said its verdict.**
The Board accepts only when every one of these holds:

- the owner switched "Board approvals" on for this workspace (with a passkey),
  and did not take chain results off its list (``policy.board_list``);
- no stop switch: STOP ALL, or this project frozen;
- the day's cap of Board decisions is not reached (25 by default);
- the result holds no customer data and no customer-side taint;
- the reviewer said ``ready`` with **no points** (``needs_changes`` may be sent
  back, below; anything else, a skipped or failed review included, waits for a
  person exactly as before);
- the leak check (secrets, customer details) and the name check (our
  customers' names, set up) pass on every answer and on the reviewer's words;
- the Board decides with the same model it decided with since it was switched
  on: another model **pauses** the Board (it switches itself off, audited
  ``board.paused``) until the owner switches it on again.

The switch, the kind, the stop switches and the cap are checked before the
reviewer is asked (:meth:`BoardDecider.before`) and again just before writing.
A result whose chain read the web (``untrusted``) may be accepted: accepting is
only a label, and the taint stays on the result for any later use.

**Sending back** (slice 2): a ``needs_changes`` result with points that passes the
same checks is not accepted but decided ``sent_back``, and the chain's **last**
step is queued once more (:class:`FixStep`, the chain's part) in the same
transaction. Its new result is reviewed as the next round. At most
:data:`~agentzaaheen.core.store.MAX_SEND_BACKS` times a run, each one counted in
the daily cap; past that, or when the agent may not take the task now, a person
decides. ``do_not_use`` is always a person's.

**A single agent's scheduled result** (0079) is decided by the same checks, and two more: anything always a
person's (:func:`~agentzaaheen.core.runner.board_fix.persons_matter`) is never accepted, and a result that
still needs changes after both fixes may be **finished by the Board itself** (``board.fixed``): claimed once,
written once (:class:`~agentzaaheen.core.runner.board_fix.OwnVersion`), checked, then every check above again.
A version that anything refuses is kept beside the result and a person decides.

Every decision is audited (``board.accepted``, ``board.sent_back``, or ``board.skipped`` with the
code saying why a person decides, while the switch is on), with the rules'
hash, the model and the checks passed; the chain posts "The Board accepted ..."
on the board. Logs carry codes and counts only, never the result or the
reviewer's words. The Board never holds a passkey and never calls a tool.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid4

from agentzaaheen.core.llm_gateway.route import NameSource
from agentzaaheen.core.policy import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.access import Channel, Operation, Role, authorize
from agentzaaheen.core.policy.board_list import BoardDecision, BoardKind, board_may
from agentzaaheen.core.runner.board_fix import FixCode, OwnVersion, Version
from agentzaaheen.core.runner.leak import leak_check
from agentzaaheen.core.sdk import DataClass, Finding, get_logger, say
from agentzaaheen.core.store import (
    MAX_SEND_BACKS,
    AgentTask,
    BoardFix,
    BoardFixes,
    ChainReview,
    ChainReviews,
    ResultDecision,
    ReviewVerdict,
    SendBack,
    WorkspaceRow,
)
from agentzaaheen.core.store.board_settings import BOARD_ACTOR, BoardSettings, BoardSettingsRows, day_start
from agentzaaheen.core.store.chain_reviews import MAX_POINTS
from agentzaaheen.core.store.switches import EngagedSwitch, SwitchScope

RULES_HASH_CHARS = 16  # of the reviewer's rules' SHA-256, in every Board audit entry


class BoardCode(StrEnum):
    """How the Board's look at a result ended. Safe to log, audit and show."""

    ACCEPTED = "board.accepted"
    SENT_BACK = "board.sent_back"  # needs changes: its agent does the last step again
    FIXED = "board.fixed"  # its own version is the final result of a single agent's task
    FIX_FAILED = FixCode.FAILED
    FIX_TOO_LONG = FixCode.TOO_LONG
    FIX_CHECKS = FixCode.CHECKS
    FIX_USED = "board.fix_used"  # it wrote (or began) its one version before: never a second paid call
    ALWAYS_PERSON = FixCode.PERSON  # spending, code, a client's message, or something severe
    OFF = "board.off"  # the switch is off: a person decides, as before (not audited)
    KIND_OFF = "board.kind_off"  # the owner took chain results off the Board's list here
    STOPPED = "board.stopped"  # STOP ALL, or this project frozen
    DAILY_CAP = "board.daily_cap"
    CUSTOMER_DATA = "board.customer_data"
    NOT_REVIEWED = "board.not_reviewed"  # no verdict: skipped or failed review
    NOT_READY = "board.not_ready"  # do_not_use, ready with points, or needs_changes with none
    ROUNDS_USED = "board.rounds_used"  # sent back twice already, and it still needs changes
    FIX_REFUSED = "board.fix_refused"  # the chain or its last agent may not take the task now
    NO_NAME_LIST = "board.no_name_list"  # the customer-name check is not set up
    LEAK = "board.leak_check"  # a secret, customer details or a customer's name in the result
    MODEL_CHANGED = "board.model_changed"  # the Board pauses itself until the owner switches it on again
    NOT_ALLOWED = "board.not_allowed"  # the access table refused the Board (never expected)
    DECIDED = "board.decided"  # someone decided the result first


def rules_hash(rules: str | None) -> str:
    """A short fingerprint of the reviewer's rules, so an audit entry says which rules decided."""
    return hashlib.sha256((rules or "").encode()).hexdigest()[:RULES_HASH_CHARS]


def board_note(chain_name: str, review: ChainReview) -> str:
    """The board post under the result: what the Board did and why, in our own words."""
    taint = " It read outside text, so treat it as untrusted when you reuse it." if review.untrusted else ""
    return (
        f"The Board accepted the result of the chain '{chain_name}': the reviewer said it is ready with no "
        f"points, and every check passed (no customer data, no secrets or customer names, within today's "
        f"limit).{taint}"
    )


def changes_needed(review: ChainReview) -> str:
    """How many points the agent gets, in words. A full row may stand for more (``board_rounds``)."""
    count = len(review.points)
    if count == 1:
        return "1 change"
    return f"at least {count} changes" if count >= MAX_POINTS else f"{count} changes"


def sent_back_note(chain_name: str, review: ChainReview, agent: str) -> str:
    """The board post of a result sent back, in our own words (the review's note above it says why)."""
    changes = changes_needed(review)
    return (
        f"Sent back by the Board, round {review.round} of {MAX_SEND_BACKS}: the result of the chain "
        f"'{chain_name}' needs {changes}, so {agent} does the last step again. The points to fix are under "
        "Results on the Proposals tab."
    )


class FixStep(Protocol):
    """The chain's part of sending a result back: its last step, done again."""

    async def refusal(self) -> str | None:
        """Why the last step may not be queued again now (chain paused or changed, agent off, its cap)."""
        ...

    def task(self) -> AgentTask:
        """The last step's new task, for the next round."""
        ...


class BoardData(Protocol):
    """What the Board reads and writes (``LaptopSwitches`` in real use), each behind the workspace's wall."""

    async def board_settings(self, workspace_id: UUID) -> BoardSettingsRows:
        """The workspace's Board switch and records."""
        ...

    async def chain_reviews(self, workspace_id: UUID) -> ChainReviews:
        """The workspace's chain results' reviews."""
        ...

    async def board_fixes(self, workspace_id: UUID) -> BoardFixes:
        """The Board's own versions of the workspace's results."""
        ...

    async def name_source(self) -> NameSource:
        """Our customers' names, for the name check (read fresh)."""
        ...

    async def stop_switches(self) -> list[EngagedSwitch]:
        """Every stop switch that is on."""
        ...

    async def record(self, draft: AuditDraft) -> None:
        """Append one decision to the audit log."""
        ...


@dataclass(frozen=True)
class BoardLook:
    """What the Board looks at: the kept review, the answers it judged, and the result's taint."""

    workspace: WorkspaceRow
    review: ChainReview
    findings: Sequence[Finding]
    customer_side: bool
    rules: str  # the hash of the reviewer's rules
    fix: FixStep | None = None  # how its last step is done again; none: nothing is ever sent back
    own: OwnVersion | None = None  # how the Board writes a single agent's result itself; none: it never does
    persons: bool = False  # always a person's to decide (spending, code, a client, something severe)
    more: tuple[str, ...] = ()  # points that stand too, beyond the five the review's row can hold

    @property
    def points(self) -> tuple[str, ...]:
        """Every point that stands against the result: what is checked, and what the Board's version fixes."""
        return (*self.review.points, *self.more)

    @property
    def kind(self) -> BoardKind:
        """Which kind of the Board's list it is."""
        return kind_of(self.review)


def kind_of(review: ChainReview) -> BoardKind:
    """A chain run's result, or a single agent's scheduled one."""
    return BoardKind.CHAIN_RESULT if review.agent_id is None else BoardKind.AGENT_RESULT


class BoardDecider:
    """Accepts a chain result or sends it back as the Board when code says so; else a person, audited."""

    def __init__(self, data: BoardData, *, clock: Callable[[], datetime]) -> None:
        self._data = data
        self._clock = clock
        self._log = get_logger("agentzaaheen.board")

    async def before(
        self, workspace: WorkspaceRow, kind: BoardKind = BoardKind.CHAIN_RESULT
    ) -> BoardCode | None:
        """The code checks before the reviewer is asked: why a person decides, or ``None``."""
        settings = await (await self._data.board_settings(workspace.workspace_id)).get()
        return await self._standing(workspace, settings, kind)

    async def decide(self, look: BoardLook, *, before: BoardCode | None) -> ChainReview:
        """The review, decided by the Board when every check passes (audited while switched on)."""
        if before is BoardCode.OFF:
            return look.review
        wanted = _wanted(look)
        code = before or await self._judged(look, wanted)
        rows = await self._data.board_settings(look.workspace.workspace_id)
        if code is None:  # the same code checks again, just before writing
            settings = await rows.get()
            code = await self._standing(look.workspace, settings, look.kind, wanted or BoardDecision.ACCEPT)
            if code is BoardCode.OFF:
                return look.review  # switched off meanwhile: a person decides, as before
            if code is None and settings is not None:  # pragma: no branch  # no settings is OFF, above
                code = await self._same_model(look, rows, settings, look.review.model)
        now = self._clock()
        why: str | None = None  # why the last step could not be queued again, when it could not
        if code is None:
            if wanted is BoardDecision.SEND_BACK and look.fix is not None:
                code, why = await self._send_back(look, look.fix, now)
            elif wanted is BoardDecision.FIX and look.own is not None:
                code = await self._finish(look, look.own, rows)
                now = self._clock()  # it was written in between
            else:
                code = await self._accept(look, now)
        await self._audit(look, code, why=why)
        decision = _DECIDED_AS.get(code)
        if decision is None:
            return look.review
        return replace(look.review, decision=decision, decided_by=BOARD_ACTOR, decided_at=now)

    async def _standing(
        self,
        workspace: WorkspaceRow,
        settings: BoardSettings | None,
        kind: BoardKind,
        wanted: BoardDecision = BoardDecision.ACCEPT,
    ) -> BoardCode | None:
        if settings is None or not settings.on:
            return BoardCode.OFF
        if not board_may(kind, wanted, kinds_off=settings.kinds_off):
            return BoardCode.KIND_OFF
        if _stopped(await self._data.stop_switches(), workspace.workspace_id):
            return BoardCode.STOPPED
        rows = await self._data.board_settings(workspace.workspace_id)
        if await rows.decided_since(day_start(self._clock())) >= settings.daily_cap:
            return BoardCode.DAILY_CAP
        return None

    async def _judged(  # noqa: PLR0911  # one return per rule, read top to bottom
        self, look: BoardLook, wanted: BoardDecision | None
    ) -> BoardCode | None:
        review = look.review
        if look.customer_side or any(f.data_class is DataClass.CUSTOMER_PII for f in look.findings):
            return BoardCode.CUSTOMER_DATA
        if review.verdict is None or review.model is None:
            return BoardCode.NOT_REVIEWED
        spent = wanted is BoardDecision.SEND_BACK and review.round > MAX_SEND_BACKS
        if wanted is None or spent:
            return BoardCode.ROUNDS_USED if spent else BoardCode.NOT_READY
        if look.persons and wanted is not BoardDecision.SEND_BACK:
            return BoardCode.ALWAYS_PERSON
        names = await (await self._data.name_source()).known_names()
        if names is None:
            return BoardCode.NO_NAME_LIST
        texts = [[review.summary or "", *look.points], *([f.title, f.body] for f in look.findings)]
        if any(leak_check(t, names).hits for t in texts):
            return BoardCode.LEAK
        return None

    async def _same_model(
        self, look: BoardLook, rows: BoardSettingsRows, settings: BoardSettings, model: str | None
    ) -> BoardCode | None:
        if model is None:  # pragma: no cover  # judged before: a review with a verdict names its model
            return BoardCode.NOT_REVIEWED
        if settings.model is None:
            await rows.pin_model(model)
            return None
        if settings.model == model:
            return None
        if await rows.pause(at=self._clock()):
            say(self._log, "board_paused", workspace=look.workspace.slug, code=BoardCode.MODEL_CHANGED.value)
            await self._data.record(self._draft(look, "board.paused", BoardCode.MODEL_CHANGED, allowed=True))
        return BoardCode.MODEL_CHANGED

    async def _accept(self, look: BoardLook, now: datetime) -> BoardCode:
        if not _authorized(now):  # pragma: no cover  # the table lets the Board decide, from the system
            return BoardCode.NOT_ALLOWED
        reviews = await self._data.chain_reviews(look.workspace.workspace_id)
        if not await reviews.decide(look.review.review_id, ResultDecision.ACCEPTED, by=BOARD_ACTOR, at=now):
            return BoardCode.DECIDED
        return BoardCode.ACCEPTED

    async def _send_back(self, look: BoardLook, fix: FixStep, now: datetime) -> tuple[BoardCode, str | None]:
        """Decide it sent back and queue its last step again, together; or why a person decides."""
        if not _authorized(now):  # pragma: no cover  # the table lets the Board decide, from the system
            return BoardCode.NOT_ALLOWED, None
        refused = await fix.refusal()
        if refused is not None:
            return BoardCode.FIX_REFUSED, refused
        reviews = await self._data.chain_reviews(look.workspace.workspace_id)
        done = await reviews.send_back(look.review.review_id, fix.task(), by=BOARD_ACTOR, at=now)
        if done is SendBack.BUSY:  # another run of the chain started in between
            return BoardCode.FIX_REFUSED, "chain.busy"
        return (BoardCode.SENT_BACK if done is SendBack.SENT else BoardCode.DECIDED), None

    async def _finish(self, look: BoardLook, own: OwnVersion, rows: BoardSettingsRows) -> BoardCode:
        """The Board's own version: claimed, written once, checked, then the final result or a person's."""
        workspace_id, review_id = look.workspace.workspace_id, look.review.review_id
        started = self._clock()
        if not _authorized(started):  # pragma: no cover  # the table lets the Board decide, from the system
            return BoardCode.NOT_ALLOWED
        fixes = await self._data.board_fixes(workspace_id)
        if not await fixes.start(review_id, read_outside=own.outside, at=started):
            return BoardCode.FIX_USED
        await self._data.record(self._draft(look, "board.fix_started", BoardCode.ROUNDS_USED, allowed=True))
        made = await own.write(look.points)
        unsafe = await self._unsafe_words(made)  # first, whatever else refused it: it is kept and shown
        refused = unsafe or made.refused or await self._version_refused(look, rows, made)
        now = self._clock()
        title, body = (made.title, made.body) if unsafe is None else (None, None)  # not kept: only why
        await fixes.finish(
            BoardFix(review_id, started, now, title, body, refused, own.outside, made.model, made.cost_micro)
        )
        say(self._log, "board_fix_written", workspace=look.workspace.slug,
            code=refused or BoardCode.FIXED.value, reason=made.fault or "none",
            run_id=str(look.review.chain_run))  # fmt: skip
        if refused is not None:
            return BoardCode(refused)
        reviews = await self._data.chain_reviews(workspace_id)
        done = await reviews.decide(review_id, ResultDecision.FIXED, by=BOARD_ACTOR, at=now)
        return BoardCode.FIXED if done else BoardCode.DECIDED

    async def _unsafe_words(self, made: Version) -> BoardCode | None:
        """Why the version may not even be kept: a secret or a customer's name in it, or no list to check."""
        if made.title is None or made.body is None:
            return None
        names = await (await self._data.name_source()).known_names()
        if names is None:
            return BoardCode.NO_NAME_LIST
        return BoardCode.LEAK if leak_check([made.title, made.body], names).hits else None

    async def _version_refused(self, look: BoardLook, rows: BoardSettingsRows, made: Version) -> str | None:
        """The switch, the kind, the stops, the cap and the model, once more: writing it took a while."""
        settings = await rows.get()
        code = await self._standing(look.workspace, settings, look.kind, BoardDecision.FIX)
        if code is None and settings is not None:  # pragma: no branch  # no settings is OFF, above
            code = await self._same_model(look, rows, settings, made.model)
        return code

    async def own_version(self, workspace_id: UUID, review_id: UUID) -> BoardFix | None:
        """What the Board wrote for this result itself, if it did."""
        return (await (await self._data.board_fixes(workspace_id)).of([review_id])).get(review_id)

    async def _audit(self, look: BoardLook, code: BoardCode, *, why: str | None = None) -> None:
        run_id, slug = str(look.review.chain_run), look.workspace.slug
        if code is BoardCode.ACCEPTED:
            say(self._log, "board_accepted", workspace=slug, code=code.value, run_id=run_id)
        elif code is BoardCode.SENT_BACK:
            say(self._log, "board_sent_back", workspace=slug, code=code.value, run_id=run_id,
                attempt=look.review.round, count=len(look.review.points))  # fmt: skip
        elif code is BoardCode.FIXED:
            say(self._log, "board_fixed", workspace=slug, code=code.value, run_id=run_id)
        else:
            say(self._log, "board_skipped", workspace=slug, code=code.value, run_id=run_id)
        done = code in _DECIDED_AS
        action = code.value if done else "board.skipped"
        await self._data.record(self._draft(look, action, code, allowed=done, why=why))

    def _draft(
        self, look: BoardLook, action: str, code: BoardCode, *, allowed: bool, why: str | None = None
    ) -> AuditDraft:
        review = look.review
        return AuditDraft(
            at=self._clock(),
            actor=BOARD_ACTOR,
            action=action,
            outcome=AuditOutcome.ALLOW if allowed else AuditOutcome.DENY,
            reason_code=code.value,
            correlation_id=uuid4(),
            project_id=look.workspace.workspace_id,
            target_ref=review.about,
            details={
                "verdict": code.value,
                "kind": look.kind.value,
                "review_id": str(review.review_id),
                "chain_run": str(review.chain_run),
                "reviewer_verdict": None if review.verdict is None else review.verdict.value,
                "points": len(look.points),
                "round": review.round,
                "why": why,  # a code: why the last step could not be done again
                "untrusted": review.untrusted,
                "model": review.model,
                "rules_hash": look.rules,
                "checks": _CHECKS.get(code) if allowed else None,
            },
        )


# How a decision the Board made is kept on the review; any other code leaves the result to a person.
_DECIDED_AS: Mapping[BoardCode, ResultDecision] = {
    BoardCode.ACCEPTED: ResultDecision.ACCEPTED,
    BoardCode.SENT_BACK: ResultDecision.SENT_BACK,
    BoardCode.FIXED: ResultDecision.FIXED,
}
_CHECKS: Mapping[BoardCode, str] = {  # what passed before each decision (its audit entry)
    BoardCode.ACCEPTED: "switch,kind,stop,cap,customer_data,ready,names,leak,model",
    BoardCode.SENT_BACK: "switch,kind,stop,cap,customer_data,points,rounds,names,leak,model,chain,agent",
    BoardCode.FIXED: "switch,kind,stop,cap,customer_data,person,rounds,once,shape,sources,numbers,"
    "names,leak,model",
    # Before it begins its own version (``board.fix_started``).
    BoardCode.ROUNDS_USED: "switch,kind,stop,cap,customer_data,person,points,rounds,names,leak,model",
}


def _wanted(look: BoardLook) -> BoardDecision | None:
    """What the reviewer's verdict could lead to, before any check; ``None``: only a person decides."""
    review = look.review
    if review.verdict is ReviewVerdict.READY and not review.points:
        return BoardDecision.ACCEPT
    needs = review.verdict is ReviewVerdict.NEEDS_CHANGES and bool(review.points)
    if needs and look.own is not None and review.round > MAX_SEND_BACKS:
        return BoardDecision.FIX
    if needs and look.fix is not None:
        return BoardDecision.SEND_BACK
    return None


def _authorized(now: datetime) -> bool:
    return authorize(
        Role.BOARD, Operation.DECIDE_CHAIN_RESULT, Channel.SYSTEM, step_up_at=None, now=now
    ).allowed


def _stopped(engaged: Sequence[EngagedSwitch], workspace_id: UUID) -> bool:
    return any(
        s.scope is SwitchScope.ALL or (s.scope is SwitchScope.PROJECT and s.ref == str(workspace_id))
        for s in engaged
    )


__all__ = [
    "BoardCode",
    "BoardData",
    "BoardDecider",
    "BoardLook",
    "FixStep",
    "board_note",
    "changes_needed",
    "kind_of",
    "rules_hash",
    "sent_back_note",
]
