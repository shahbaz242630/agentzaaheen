"""The Board reviewer's notes on chain runs' results (migration 0067, ADR-049 slice d).

One row per chain run whose last step finished: the reviewer's verdict, summary
and points, or why it was not reviewed (``skipped``), so the result lands
either way. An owner or admin then accepts the result or sets it aside, once; or, where the owner
switched the Board on, the Board accepts a ``ready`` result by itself (``system:board``, ADR-051).
The reviewer's words are a model's: shown back to people with a role in the
workspace as plain text, never written to a log. The app never deletes a row;
deleting a workspace for good removes them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from uuid import UUID

import asyncpg

from agentzaaheen.core.store.db import Scoped, require_aware

MAX_LISTED = 50  # chain results listed at most per workspace
MAX_SUMMARY = 300
MAX_POINTS = 5
MAX_POINT = 200


class ReviewVerdict(StrEnum):
    """What the reviewer advises about a chain run's result."""

    READY = "ready"
    NEEDS_CHANGES = "needs_changes"
    DO_NOT_USE = "do_not_use"


class ResultDecision(StrEnum):
    """What an owner or admin decided about a chain run's result."""

    ACCEPTED = "accepted"
    SET_ASIDE = "set_aside"


@dataclass(frozen=True)
class ChainReview:
    """One chain run's review (or why there is none) and its decision, once made."""

    review_id: UUID
    chain_id: UUID
    chain_run: UUID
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


_COLUMNS = """review_id, chain_id, chain_run, last_task, created_at, verdict, summary, points, skipped, model,
    cost_micro, decision, decided_by, decided_at, untrusted"""
# One review per run: a second one for the same run is not kept (False).
_ADD = """
INSERT INTO agentzaaheen.chain_reviews
    (tenant_id, project_id, review_id, chain_id, chain_run, last_task, created_at, verdict, summary, points,
    skipped, model, cost_micro, untrusted)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
ON CONFLICT (tenant_id, project_id, chain_run) DO NOTHING
"""
_ONE = f"""
SELECT {_COLUMNS} FROM agentzaaheen.chain_reviews
WHERE tenant_id = $1 AND project_id = $2 AND review_id = $3
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_NEWEST = f"""
SELECT {_COLUMNS} FROM agentzaaheen.chain_reviews
WHERE tenant_id = $1 AND project_id = $2
ORDER BY created_at DESC, review_id LIMIT $3
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_LATEST_BY_CHAIN = f"""
SELECT DISTINCT ON (chain_id) {_COLUMNS} FROM agentzaaheen.chain_reviews
WHERE tenant_id = $1 AND project_id = $2
ORDER BY chain_id, created_at DESC, review_id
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
        """Keep a run's review (undecided); ``False`` when that run already has one."""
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
            )
        return done.split()[-1] == "1"

    async def get(self, review_id: UUID) -> ChainReview | None:
        """One review of this workspace, or ``None``."""
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(_ONE, *self._key, review_id)
        return None if row is None else _review(row)

    async def newest(self, *, limit: int = MAX_LISTED) -> list[ChainReview]:
        """The workspace's reviews, newest first."""
        if not 1 <= limit <= MAX_LISTED:
            raise ValueError(f"list 1 to {MAX_LISTED} reviews")
        async with self._scope.connection() as conn:
            return [_review(row) for row in await conn.fetch(_NEWEST, *self._key, limit)]

    async def latest_by_chain(self) -> dict[UUID, ChainReview]:
        """Each chain's newest review (a chain row shows its last one)."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_LATEST_BY_CHAIN, *self._key)
        return {row["chain_id"]: _review(row) for row in rows}

    async def undecided(self) -> int:
        """How many results wait for an owner's or admin's decision (Home's Action required)."""
        async with self._scope.connection() as conn:
            return int(await conn.fetchval(_UNDECIDED, *self._key))

    async def decide(self, review_id: UUID, decision: ResultDecision, *, by: str, at: datetime) -> bool:
        """Record the decision; ``False`` when the result is unknown or already decided."""
        require_aware(at)
        async with self._scope.write("a chain result's decision") as conn:
            done = await conn.execute(_DECIDE, *self._key, review_id, decision.value, by, at)
        return done.split()[-1] == "1"
