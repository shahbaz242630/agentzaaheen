"""The Board accepts a routine chain result by itself, when code says so (ADR-051 slice 1, ADR-SEC-023).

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
- the reviewer said ``ready`` with **no points** (anything else, a skipped or
  failed review included, waits for a person exactly as before);
- the leak check (secrets, customer details) and the name check (our
  customers' names, set up) pass on every answer and on the reviewer's words;
- the Board decides with the same model it decided with since it was switched
  on: another model **pauses** the Board (it switches itself off, audited
  ``board.paused``) until the owner switches it on again.

The switch, the kind, the stop switches and the cap are checked before the
reviewer is asked (:meth:`BoardDecider.before`) and again just before writing.
A result whose chain read the web (``untrusted``) may be accepted: accepting is
only a label, and the taint stays on the result for any later use.

Every decision is audited (``board.accepted``, or ``board.skipped`` with the
code saying why a person decides, while the switch is on), with the rules'
hash, the model and the checks passed; the chain posts "The Board accepted ..."
on the board. Logs carry codes and counts only, never the result or the
reviewer's words. The Board never holds a passkey and never calls a tool.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid4

from agentzaaheen.core.llm_gateway.route import NameSource
from agentzaaheen.core.policy import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.access import Channel, Operation, Role, authorize
from agentzaaheen.core.policy.board_list import BoardDecision, BoardKind, board_may
from agentzaaheen.core.runner.leak import leak_check
from agentzaaheen.core.sdk import DataClass, Finding, get_logger, say
from agentzaaheen.core.store import ChainReview, ChainReviews, ResultDecision, ReviewVerdict, WorkspaceRow
from agentzaaheen.core.store.board_settings import BOARD_ACTOR, BoardSettings, BoardSettingsRows, day_start
from agentzaaheen.core.store.switches import EngagedSwitch, SwitchScope

RULES_HASH_CHARS = 16  # of the reviewer's rules' SHA-256, in every Board audit entry


class BoardCode(StrEnum):
    """How the Board's look at a result ended. Safe to log, audit and show."""

    ACCEPTED = "board.accepted"
    OFF = "board.off"  # the switch is off: a person decides, as before (not audited)
    KIND_OFF = "board.kind_off"  # the owner took chain results off the Board's list here
    STOPPED = "board.stopped"  # STOP ALL, or this project frozen
    DAILY_CAP = "board.daily_cap"
    CUSTOMER_DATA = "board.customer_data"
    NOT_REVIEWED = "board.not_reviewed"  # no verdict: skipped or failed review
    NOT_READY = "board.not_ready"  # needs_changes, do_not_use, or ready with points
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


class BoardData(Protocol):
    """What the Board reads and writes (``LaptopSwitches`` in real use), each behind the workspace's wall."""

    async def board_settings(self, workspace_id: UUID) -> BoardSettingsRows:
        """The workspace's Board switch and records."""
        ...

    async def chain_reviews(self, workspace_id: UUID) -> ChainReviews:
        """The workspace's chain results' reviews."""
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


class BoardDecider:
    """Accepts a chain result as the Board when code says so; otherwise leaves it to a person, audited."""

    def __init__(self, data: BoardData, *, clock: Callable[[], datetime]) -> None:
        self._data = data
        self._clock = clock
        self._log = get_logger("agentzaaheen.board")

    async def before(self, workspace: WorkspaceRow) -> BoardCode | None:
        """The code checks before the reviewer is asked: why a person decides, or ``None``."""
        settings = await (await self._data.board_settings(workspace.workspace_id)).get()
        return await self._standing(workspace, settings)

    async def decide(self, look: BoardLook, *, before: BoardCode | None) -> ChainReview:
        """The review, accepted by the Board when every check passes (audited while switched on)."""
        if before is BoardCode.OFF:
            return look.review
        code = before or await self._judged(look)
        rows = await self._data.board_settings(look.workspace.workspace_id)
        if code is None:  # the same code checks again, just before writing
            settings = await rows.get()
            code = await self._standing(look.workspace, settings)
            if code is BoardCode.OFF:
                return look.review  # switched off meanwhile: a person decides, as before
            if code is None and settings is not None:  # pragma: no branch  # no settings is OFF, above
                code = await self._same_model(look, rows, settings)
        now = self._clock()
        if code is None:
            code = await self._accept(look, now)
        await self._audit(look, code)
        if code is not BoardCode.ACCEPTED:
            return look.review
        return replace(look.review, decision=ResultDecision.ACCEPTED, decided_by=BOARD_ACTOR, decided_at=now)

    async def _standing(self, workspace: WorkspaceRow, settings: BoardSettings | None) -> BoardCode | None:
        if settings is None or not settings.on:
            return BoardCode.OFF
        if not board_may(BoardKind.CHAIN_RESULT, BoardDecision.ACCEPT, kinds_off=settings.kinds_off):
            return BoardCode.KIND_OFF
        if _stopped(await self._data.stop_switches(), workspace.workspace_id):
            return BoardCode.STOPPED
        rows = await self._data.board_settings(workspace.workspace_id)
        if await rows.decided_since(day_start(self._clock())) >= settings.daily_cap:
            return BoardCode.DAILY_CAP
        return None

    async def _judged(self, look: BoardLook) -> BoardCode | None:
        review = look.review
        if look.customer_side or any(f.data_class is DataClass.CUSTOMER_PII for f in look.findings):
            return BoardCode.CUSTOMER_DATA
        if review.verdict is None or review.model is None:
            return BoardCode.NOT_REVIEWED
        if review.verdict is not ReviewVerdict.READY or review.points:
            return BoardCode.NOT_READY
        names = await (await self._data.name_source()).known_names()
        if names is None:
            return BoardCode.NO_NAME_LIST
        texts = [[review.summary or ""], *([f.title, f.body] for f in look.findings)]
        if any(leak_check(t, names).hits for t in texts):
            return BoardCode.LEAK
        return None

    async def _same_model(
        self, look: BoardLook, rows: BoardSettingsRows, settings: BoardSettings
    ) -> BoardCode | None:
        model = look.review.model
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
        if not authorize(
            Role.BOARD, Operation.DECIDE_CHAIN_RESULT, Channel.SYSTEM, step_up_at=None, now=now
        ).allowed:  # pragma: no cover  # the table lets the Board decide chain results, from the system
            return BoardCode.NOT_ALLOWED
        reviews = await self._data.chain_reviews(look.workspace.workspace_id)
        if not await reviews.decide(look.review.review_id, ResultDecision.ACCEPTED, by=BOARD_ACTOR, at=now):
            return BoardCode.DECIDED
        return BoardCode.ACCEPTED

    async def _audit(self, look: BoardLook, code: BoardCode) -> None:
        accepted = code is BoardCode.ACCEPTED
        run_id = str(look.review.chain_run)
        if accepted:
            say(self._log, "board_accepted", workspace=look.workspace.slug, code=code.value, run_id=run_id)
        else:
            say(self._log, "board_skipped", workspace=look.workspace.slug, code=code.value, run_id=run_id)
        action = "board.accepted" if accepted else "board.skipped"
        await self._data.record(self._draft(look, action, code, allowed=accepted))

    def _draft(self, look: BoardLook, action: str, code: BoardCode, *, allowed: bool) -> AuditDraft:
        review = look.review
        return AuditDraft(
            at=self._clock(),
            actor=BOARD_ACTOR,
            action=action,
            outcome=AuditOutcome.ALLOW if allowed else AuditOutcome.DENY,
            reason_code=code.value,
            correlation_id=uuid4(),
            project_id=look.workspace.workspace_id,
            target_ref=f"chain:{review.chain_id}",
            details={
                "verdict": code.value,
                "kind": BoardKind.CHAIN_RESULT.value,
                "review_id": str(review.review_id),
                "chain_run": str(review.chain_run),
                "reviewer_verdict": None if review.verdict is None else review.verdict.value,
                "points": len(review.points),
                "untrusted": review.untrusted,
                "model": review.model,
                "rules_hash": look.rules,
                "checks": "switch,kind,stop,cap,customer_data,ready,names,leak,model" if allowed else None,
            },
        )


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
    "board_note",
    "rules_hash",
]
