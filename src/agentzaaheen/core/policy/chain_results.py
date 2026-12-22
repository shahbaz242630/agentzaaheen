"""Chain results on the Proposals tab: the Board reviewer's note, then Accept or Set aside (ADR-049 slice d).

Every finished chain run has one row in ``chain_reviews`` (migration 0067): the
reviewer's verdict, summary and points, or why it was not reviewed. This lists
them with the run's result (the last step's answers, titles and bodies) for
anyone with a role in the workspace, and records an owner's or admin's
decision on each: **accepted** or **set aside**, once
(:data:`~agentzaaheen.core.policy.access.Operation.DECIDE_CHAIN_RESULT`). A run the Board sent back for
fixes (ADR-051 slice 2) is one result: its newest round, with the earlier rounds and why each went back. No
passkey: nothing leaves Agent Zaaheen and nothing is switched on; anything a
step would send still waits as a proposal of its own. Every decision, allowed
or not, is audited (``chain.result_decided``) and logged with its verdict only.

Model text (the answers and the reviewer's words) is returned as data, for the
page to show as plain text; it is never logged.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.sdk import Finding, get_logger, say
from agentzaaheen.core.store import (
    AgentChains,
    AgentTasks,
    Board,
    ChainReview,
    ChainReviews,
    Database,
    Records,
    ResultDecision,
    Scoped,
)

LISTED = 20  # chain results shown at most, newest first


class ResultVerdict(StrEnum):
    """How a decision on a chain result ended. Safe to log, audit and show."""

    DONE = "chain_result.done"
    NOT_ALLOWED = "chain_result.not_allowed"  # an owner's or admin's to decide
    UNKNOWN = "chain_result.unknown"
    DECIDED = "chain_result.decided"  # decided already: a result is decided once


@dataclass(frozen=True)
class EarlierRound:
    """A result of the same run the Board sent back: its answers, and the review saying what to change."""

    review: ChainReview
    answers: tuple[Finding, ...] = field(repr=False)


@dataclass(frozen=True)
class ChainResult:
    """One finished chain run: its review (or why none), the chain's name, and the result itself."""

    review: ChainReview
    chain_name: str
    answers: tuple[Finding, ...] = field(repr=False)
    tainted: bool  # the result may hold customer words (shown only to people with a role here)
    earlier: tuple[EarlierRound, ...] = ()  # the rounds before this one, newest first


class ChainResults:
    """One tenant's chain results: list them, count the undecided ones, decide one."""

    def __init__(self, db: Database, tenant_id: UUID, *, clock: Callable[[], datetime]) -> None:
        self._db = db
        self._tenant = tenant_id
        self._clock = clock
        self._ledger = Ledger(db, tenant_id)
        self._log = get_logger("agentzaaheen.chains")

    def _reviews(self, workspace_id: UUID) -> ChainReviews:
        return ChainReviews(self._db.scoped(self._tenant, workspace_id))

    async def listed(self, workspace_id: UUID, *, limit: int = LISTED) -> list[ChainResult]:
        """The workspace's chain results, newest first, each with its last step's answers."""
        scope = self._db.scoped(self._tenant, workspace_id)
        reviews = await ChainReviews(scope).newest(limit=limit)
        chains = AgentChains(scope)
        rounds = await ChainReviews(scope).rounds([r.chain_run for r in reviews if r.round > 1])
        names: dict[UUID, str] = {}
        found: list[ChainResult] = []
        for review in reviews:
            if review.chain_id not in names:
                chain = await chains.get(review.chain_id)
                names[review.chain_id] = "A chain" if chain is None else chain.name
            answers, tainted = await self._answers(scope, review)
            earlier: list[EarlierRound] = []
            for before in rounds.get(review.chain_run, []):
                if before.round < review.round:
                    given, held = await self._answers(scope, before)
                    earlier.append(EarlierRound(before, given))
                    tainted = tainted or held
            found.append(ChainResult(review, names[review.chain_id], answers, tainted, tuple(earlier)))
        return found

    @staticmethod
    async def _answers(scope: Scoped, review: ChainReview) -> tuple[tuple[Finding, ...], bool]:
        """A round's answers, and whether they may hold customer words (unknown counts as yes)."""
        task = await AgentTasks(scope).get(review.last_task)
        if task is None or task.run_id is None:
            return (), True
        runs = await Records(scope).runs_by_id([task.run_id])
        tainted = await Board(scope).run_customer_side(task.run_id)
        return tuple(f for r in runs for f in r.findings), tainted

    async def undecided(self, workspace_id: UUID) -> int:
        """How many of the workspace's chain results wait for a decision (Home's Action required)."""
        return await self._reviews(workspace_id).undecided()

    async def latest_by_chain(self, workspace_id: UUID) -> dict[UUID, ChainReview]:
        """Each chain's newest review (its row on the Agents tab shows it)."""
        return await self._reviews(workspace_id).latest_by_chain()

    async def decide(
        self, workspace_id: UUID, review_id: UUID, decision: ResultDecision, *, principal: Principal
    ) -> ResultVerdict:
        """Accept a chain result or set it aside, once; audited either way."""
        now = self._clock()
        allowed = authorize(
            principal.role, Operation.DECIDE_CHAIN_RESULT, Channel.DASHBOARD, step_up_at=None, now=now
        ).allowed
        reviews = self._reviews(workspace_id)
        review = await reviews.get(review_id)
        if not allowed:
            verdict = ResultVerdict.NOT_ALLOWED
        elif review is None:
            verdict = ResultVerdict.UNKNOWN
        elif await reviews.decide(review_id, decision, by=principal.actor, at=now):
            verdict = ResultVerdict.DONE
        else:
            verdict = ResultVerdict.DECIDED
        say(self._log, "chain_result_decided", workspace=str(workspace_id), verdict=verdict.value)
        await self._ledger.record(
            AuditDraft(
                at=now,
                actor=principal.actor,
                action="chain.result_decided",
                outcome=AuditOutcome.ALLOW if verdict is ResultVerdict.DONE else AuditOutcome.DENY,
                reason_code=verdict.value,
                correlation_id=uuid4(),
                project_id=workspace_id,
                target_ref=f"chain:{review.chain_id}" if review is not None else f"chain_review:{review_id}",
                details={"verdict": verdict.value, "decision": decision.value, "review_id": str(review_id)},
            )
        )
        return verdict


__all__ = ["LISTED", "ChainResult", "ChainResults", "EarlierRound", "ResultVerdict"]
