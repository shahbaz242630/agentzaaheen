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

A single agent's scheduled result (migration 0079) is one here too: named by the agent, with its task, its
rounds, and the Board's own version when it wrote one. :attr:`ChainResult.final` is the one place that says
what the final result is.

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
from agentzaaheen.core.policy.board_list import VERSION_FAILED
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.sdk import Finding, get_logger, say
from agentzaaheen.core.store import (
    AgentChains,
    AgentTasks,
    Board,
    BoardFix,
    BoardFixes,
    ChainReview,
    ChainReviews,
    Database,
    Records,
    ResultDecision,
    Scoped,
)
from agentzaaheen.core.store.agents import AgentRows
from agentzaaheen.core.store.work_groups import role_label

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
    """One finished chain run, or a single agent's scheduled result: its review (or why none) and itself."""

    review: ChainReview
    chain_name: str  # a single agent's: the agent's name
    answers: tuple[Finding, ...] = field(repr=False)
    tainted: bool  # the result may hold customer words (shown only to people with a role here)
    earlier: tuple[EarlierRound, ...] = ()  # the rounds before this one, newest first
    task: str | None = field(default=None, repr=False)  # a single agent's: the owner's words for it
    own: BoardFix | None = None  # the Board's own version, when it began one

    @property
    def boards_words(self) -> tuple[str, str] | None:
        """The Board's own (title, text) when accepting this result means it; ``None`` means the agent's.

        A version that failed the checks an agent's answer gets is shown, but is never the final result.
        ``store.lesson_work`` follows the same rule: accepting the Board's words grades no lesson.
        """
        own = self.own
        if own is None or own.title is None or own.body is None or own.refused == VERSION_FAILED:
            return None
        return own.title, own.body

    @property
    def final(self) -> tuple[tuple[str, str], ...] | None:
        """The final result as (title, text) parts, once it is one; ``None`` while it waits or was set aside.

        The Board's own version counts when the Board finished the result, or a person accepted it with that
        version beside it (:attr:`boards_words`). **Publishing starts from here and nowhere
        else** (ADR-SEC-024, ``core.policy.publishing``): with its own connector, its own rules and
        :attr:`outside_text`, which stays with the result.
        """
        if self.review.decision not in {ResultDecision.ACCEPTED, ResultDecision.FIXED}:
            return None
        if self.boards_words is not None:
            return (self.boards_words,)
        return tuple((f.title, f.body) for f in self.answers)

    @property
    def outside_text(self) -> bool:
        """Whether the final result was made from outside text, or that is not known (which counts as yes)."""
        return self.review.untrusted is not False or (self.own is not None and self.own.read_outside)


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
        return await self._results(scope, await ChainReviews(scope).newest(limit=limit))

    async def one(self, workspace_id: UUID, review_id: UUID) -> ChainResult | None:
        """One chain result by its review's id, however old, read fresh; ``None`` if it is not here."""
        scope = self._db.scoped(self._tenant, workspace_id)
        review = await ChainReviews(scope).get(review_id)
        return None if review is None else (await self._results(scope, [review]))[0]

    async def _results(self, scope: Scoped, reviews: list[ChainReview]) -> list[ChainResult]:
        """Each review with its name, its answers, its earlier rounds and the Board's own version."""
        chains = AgentChains(scope)
        rounds = await ChainReviews(scope).rounds([r.chain_run for r in reviews if r.round > 1])
        names: dict[UUID, str] = {}
        own = await BoardFixes(scope).of([r.review_id for r in reviews if r.agent_id is not None])
        found: list[ChainResult] = []
        for review in reviews:
            of, task = review.chain_id or review.agent_id or review.chain_run, None
            if of not in names:
                names[of] = await self._name(scope, chains, review)
            if review.agent_id is not None:
                first = await AgentTasks(scope).get(review.chain_run)
                task = None if first is None else first.task
            answers, tainted = await self._answers(scope, review)
            earlier: list[EarlierRound] = []
            for before in rounds.get(review.chain_run, []):
                if before.round < review.round:
                    given, held = await self._answers(scope, before)
                    earlier.append(EarlierRound(before, given))
                    tainted = tainted or held
            found.append(
                ChainResult(
                    review, names[of], answers, tainted, tuple(earlier), task, own.get(review.review_id)
                )
            )
        return found

    @staticmethod
    async def _name(scope: Scoped, chains: AgentChains, review: ChainReview) -> str:
        """The chain's name, or the agent's role in words."""
        if review.chain_id is not None:
            chain = await chains.get(review.chain_id)
            return "A chain" if chain is None else chain.name
        agent = None if review.agent_id is None else await AgentRows(scope).get(review.agent_id)
        return "An agent" if agent is None else role_label(agent.role_id)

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
                target_ref=review.about if review is not None else f"chain_review:{review_id}",
                details={"verdict": verdict.value, "decision": decision.value, "review_id": str(review_id)},
            )
        )
        return verdict


__all__ = ["LISTED", "ChainResult", "ChainResults", "EarlierRound", "ResultVerdict"]
