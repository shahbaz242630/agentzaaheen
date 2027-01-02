"""The Board reviewer's notes on chain runs' results (migrations 0067, 0075, 0084; ADR-049 slice d).

One row per chain run whose last step finished, and per round of it (below): the reviewer's verdict, summary
and points, or why it was not reviewed (``skipped``), so the result lands
either way. An owner or admin then accepts the result or sets it aside, once; or, where the owner
switched the Board on, the Board accepts a ``ready`` result by itself (``system:board``, ADR-051).

**Rounds** (0075, ADR-051 slice 2): the Board may instead send a result that needs changes back
(:meth:`ChainReviews.send_back`: the decision and the last step's new task, together or not at all), twice at
most. The new result is the run's next ``round``. The run's newest round is *the* review of the run: the lists
and counts here show one row per run; :meth:`ChainReviews.rounds` gives every round.

**A single agent's result** (0079): a task the agent's own schedule gave is reviewed the same way. Its row
has ``agent_id`` instead of ``chain_id``, and its first task's id as ``chain_run``. After both fixes, the
Board may finish it itself (``fixed``: its own version, :mod:`~agentzaaheen.core.store.board_fixes`, is the
final result).

The reviewer's words are a model's: shown back to people with a role in the
workspace as plain text, never written to a log. The app never deletes a row;
deleting a workspace for good removes them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from uuid import UUID

import asyncpg

from agentzaaheen.core.store.agent_tasks import AgentTask, add_again_in, add_step_in
from agentzaaheen.core.store.db import Scoped, require_aware

MAX_LISTED = 50  # chain results listed at most per workspace
MAX_SUMMARY = 300
MAX_POINTS = 5
MAX_POINT = 200  # characters the reviewer is asked for (its prompts say this number)
KEPT_POINT = (
    500  # characters kept of one it wrote longer: cut at 200, the end of an instruction was lost (0084)
)
MAX_SEND_BACKS = 2  # the Board sends one run's result back at most twice; then a person decides


class ReviewVerdict(StrEnum):
    """What the reviewer advises about a chain run's result."""

    READY = "ready"
    NEEDS_CHANGES = "needs_changes"
    DO_NOT_USE = "do_not_use"


class ResultDecision(StrEnum):
    """What an owner or admin (or, where allowed, the Board) decided about a chain run's result."""

    ACCEPTED = "accepted"
    SET_ASIDE = "set_aside"
    SENT_BACK = "sent_back"  # the Board's only: its agent does the last step again (0075)
    FIXED = "fixed"  # the Board's only: its own version is the final result (0079)


class SendBack(StrEnum):
    """What became of sending a result back."""

    SENT = "sent"
    DECIDED = "decided"  # someone decided the result first
    BUSY = "busy"  # another run of the chain is going: nothing was kept, a person decides


class _ChainBusyError(Exception):
    """Undoes a send-back whose task could not be queued."""


@dataclass(frozen=True)
class ChainReview:
    """One chain run's review (or why there is none) and its decision, once made."""

    review_id: UUID
    chain_id: UUID | None  # none for a single agent's scheduled result
    chain_run: UUID  # the chain's run; a single agent's: its first task
    last_task: UUID
    created_at: datetime
    verdict: ReviewVerdict | None = None
    summary: str | None = field(default=None, repr=False)
    points: tuple[str, ...] = field(default=(), repr=False)
    skipped: str | None = None  # why not reviewed: a "review.*" code; set exactly when there is no verdict
    model: str | None = None
    cost_micro: int = 0
    decision: ResultDecision | None = None
    decided_by: str | None = None
    decided_at: datetime | None = None
    # Whether any step of the run read outside text, or was handed answers from such a step (0074):
    # kept on the result for any later use; ``None`` on results reviewed before it was stored.
    untrusted: bool | None = None
    round: int = 1  # 2 and 3: the result made after the Board sent the round before back (0075)
    agent_id: UUID | None = None  # whose scheduled result it is (0079), when it is not a chain's

    @property
    def about(self) -> str:
        """What it is a result of, as the audit log names it: ``chain:<id>`` or ``agent:<id>``."""
        return f"agent:{self.agent_id}" if self.chain_id is None else f"chain:{self.chain_id}"


_COLUMNS = """review_id, chain_id, chain_run, last_task, created_at, verdict, summary, points, skipped, model,
    cost_micro, decision, decided_by, decided_at, untrusted, round, agent_id"""
# One review per run and round: a second one for the same round is not kept (False).
_ADD = """
INSERT INTO agentzaaheen.chain_reviews
    (tenant_id, project_id, review_id, chain_id, chain_run, last_task, created_at, verdict, summary, points,
    skipped, model, cost_micro, untrusted, round, agent_id)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16)
ON CONFLICT (tenant_id, project_id, chain_run, round) DO NOTHING
"""
_ONE = f"""
SELECT {_COLUMNS} FROM agentzaaheen.chain_reviews
WHERE tenant_id = $1 AND project_id = $2 AND review_id = $3
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
# A run's review is its newest round's: the rounds before it were sent back.
_LAST_ROUND = """NOT EXISTS (SELECT 1 FROM agentzaaheen.chain_reviews AS later
    WHERE later.tenant_id = v.tenant_id AND later.project_id = v.project_id
        AND later.chain_run = v.chain_run AND later.round > v.round)"""
_NEWEST = f"""
SELECT {_COLUMNS} FROM agentzaaheen.chain_reviews AS v
WHERE tenant_id = $1 AND project_id = $2 AND {_LAST_ROUND}
ORDER BY created_at DESC, review_id LIMIT $3
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_LATEST_BY_CHAIN = f"""
SELECT DISTINCT ON (chain_id) {_COLUMNS} FROM agentzaaheen.chain_reviews
WHERE tenant_id = $1 AND project_id = $2 AND chain_id IS NOT NULL
ORDER BY chain_id, created_at DESC, round DESC, review_id
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_ROUNDS = f"""
SELECT {_COLUMNS} FROM agentzaaheen.chain_reviews
WHERE tenant_id = $1 AND project_id = $2 AND chain_run = ANY($3::uuid[])
ORDER BY round DESC
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
# Sent back, but nothing came of it and nothing will: no later round, and no task of the run waits or runs.
_STRANDED = f"""
SELECT {_COLUMNS} FROM agentzaaheen.chain_reviews AS v
WHERE tenant_id = $1 AND project_id = $2 AND decision = 'sent_back' AND {_LAST_ROUND}
    AND NOT EXISTS (SELECT 1 FROM agentzaaheen.agent_tasks AS t
        WHERE t.tenant_id = v.tenant_id AND t.project_id = v.project_id
            AND (t.chain_run = v.chain_run OR t.again_of = v.chain_run)
            AND t.state IN ('queued', 'running'))
ORDER BY created_at, review_id
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_UNDECIDED = """
SELECT count(*) FROM agentzaaheen.chain_reviews
WHERE tenant_id = $1 AND project_id = $2 AND decision IS NULL
"""
# Decided once: the row changes only while it has no decision (the database refuses a second one too).
_DECIDE = """
UPDATE agentzaaheen.chain_reviews SET decision = $4, decided_by = $5, decided_at = $6
WHERE tenant_id = $1 AND project_id = $2 AND review_id = $3 AND decision IS NULL
"""


def _review(row: asyncpg.Record) -> ChainReview:
    values = dict(row)
    verdict, decision = values["verdict"], values["decision"]
    return ChainReview(
        **{
            **values,
            "verdict": None if verdict is None else ReviewVerdict(verdict),
            "points": tuple(values["points"]),
            "decision": None if decision is None else ResultDecision(decision),
        }
    )


class ChainReviews:
    """The chain results' reviews of the one workspace of its handle."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def add(self, review: ChainReview) -> bool:
        """Keep a round's review (undecided); ``False`` when that round of the run already has one."""
        require_aware(review.created_at)
        if (review.verdict is None) == (review.skipped is None):
            raise ValueError("a review has a verdict or says why it was skipped, never both")
        async with self._scope.write("a chain result's review") as conn:
            done = await conn.execute(
                _ADD,
                *self._key,
                review.review_id,
                review.chain_id,
                review.chain_run,
                review.last_task,
                review.created_at,
                None if review.verdict is None else review.verdict.value,
                review.summary,
                list(review.points),
                review.skipped,
                review.model,
                review.cost_micro,
                review.untrusted,
                review.round,
                review.agent_id,
            )
        return done.split()[-1] == "1"

    async def get(self, review_id: UUID) -> ChainReview | None:
        """One review of this workspace, or ``None``."""
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(_ONE, *self._key, review_id)
        return None if row is None else _review(row)

    async def newest(self, *, limit: int = MAX_LISTED) -> list[ChainReview]:
        """Each run's review (its newest round's), newest first."""
        if not 1 <= limit <= MAX_LISTED:
            raise ValueError(f"list 1 to {MAX_LISTED} reviews")
        async with self._scope.connection() as conn:
            return [_review(row) for row in await conn.fetch(_NEWEST, *self._key, limit)]

    async def latest_by_chain(self) -> dict[UUID, ChainReview]:
        """Each chain's newest review (a chain row shows its last one)."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_LATEST_BY_CHAIN, *self._key)
        return {row["chain_id"]: _review(row) for row in rows}

    async def rounds(self, chain_runs: Sequence[UUID]) -> dict[UUID, list[ChainReview]]:
        """Every round of these runs, each run's newest first."""
        found: dict[UUID, list[ChainReview]] = {}
        async with self._scope.connection() as conn:
            for row in await conn.fetch(_ROUNDS, *self._key, list(chain_runs)):
                found.setdefault(row["chain_run"], []).append(_review(row))
        return found

    async def stranded(self) -> list[ChainReview]:
        """Results sent back whose new round never came and never will (the app stopped in between)."""
        async with self._scope.connection() as conn:
            return [_review(row) for row in await conn.fetch(_STRANDED, *self._key)]

    async def undecided(self) -> int:
        """How many results wait for an owner's or admin's decision (Home's Action required).

        One per run at most: a round sent back is decided, and only the newest round can wait.
        """
        async with self._scope.connection() as conn:
            return int(await conn.fetchval(_UNDECIDED, *self._key))

    async def decide(self, review_id: UUID, decision: ResultDecision, *, by: str, at: datetime) -> bool:
        """Record the decision; ``False`` when the result is unknown or already decided."""
        if decision is ResultDecision.SENT_BACK:
            raise ValueError("a result is sent back with its new task (send_back)")
        require_aware(at)
        async with self._scope.write("a chain result's decision") as conn:
            done = await conn.execute(_DECIDE, *self._key, review_id, decision.value, by, at)
        return done.split()[-1] == "1"

    async def send_back(self, review_id: UUID, again: AgentTask, *, by: str, at: datetime) -> SendBack:
        """Decide the result ``sent_back`` and queue ``again`` (its last step, next round): both or none.

        A single agent's result queues its own task again; there is no chain that could be busy.
        """
        require_aware(at)
        try:
            async with self._scope.write("a chain result sent back") as conn:
                done = await conn.execute(
                    _DECIDE, *self._key, review_id, ResultDecision.SENT_BACK.value, by, at
                )
                if done.split()[-1] != "1":
                    return SendBack.DECIDED
                if again.chain is None:
                    await add_again_in(conn, self._key, again)
                elif not await add_step_in(conn, self._key, again):
                    raise _ChainBusyError
        except _ChainBusyError:
            return SendBack.BUSY
        return SendBack.SENT
