"""How each piece of work given to a workspace's agents went, for ``tools.project_scorecard`` (only reads).

:meth:`JobTasks.between` lists the tasks of every **piece of work** that began in a window: a task by itself,
a scheduled task with each time it was done again (0079), or a run of an agent chain with all its steps
(0064). A piece belongs to the window its first task was given in, and all of it comes along, also what
happened later: a fix is never counted without the result it fixes.

No words are read: not the task, not who gave it (only whether a person did), not what was found. Of the
findings only their number and the names of the tools their evidence says answered (``tool:<name>``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from agentzaaheen.core.store.agent_tasks import TaskState
from agentzaaheen.core.store.db import Scoped, require_aware

_BETWEEN = """
WITH own AS (
    SELECT task_id, agent_id, asked_by, asked_at, state, outcome, code, run_id, again_of,
        coalesce(chain_run, again_of, task_id) AS piece, chain_id IS NOT NULL AS in_chain,
        coalesce(chain_step, 0) AS step, coalesce(again_round, chain_round) AS round
    FROM agentzaaheen.agent_tasks WHERE tenant_id = $1 AND project_id = $2
), begun AS (
    SELECT piece, bool_or(NOT starts_with(asked_by, 'system:') AND step = 0) AS by_person
    FROM own GROUP BY piece HAVING min(asked_at) >= $3 AND min(asked_at) < $4
)
SELECT o.piece, o.task_id, o.agent_id, o.in_chain, o.step, o.round, b.by_person, o.state,
    coalesce(o.outcome, r.outcome) AS outcome, coalesce(o.code, r.error_code) AS code,
    (SELECT count(*) FROM agentzaaheen.findings AS f
        WHERE f.tenant_id = $1 AND f.project_id = $2 AND f.run_id = o.run_id) AS findings,
    ARRAY(SELECT DISTINCT substr(e.item->>'metric_id', 6) FROM agentzaaheen.findings AS f
        CROSS JOIN LATERAL jsonb_array_elements(f.evidence) AS e(item)
        WHERE f.tenant_id = $1 AND f.project_id = $2 AND f.run_id = o.run_id
            AND starts_with(e.item->>'metric_id', 'tool:') ORDER BY 1) AS tools
FROM own AS o JOIN begun AS b USING (piece)
LEFT JOIN agentzaaheen.runs AS r ON r.tenant_id = $1 AND r.project_id = $2 AND r.id = o.run_id
ORDER BY o.asked_at, o.round, o.step, o.task_id
"""


@dataclass(frozen=True)
class JobTask:
    """One task of a piece of work, and how it ended: codes and counts, never words."""

    piece: UUID  # what its reviews are kept under: the chain's run, or the first task
    task_id: UUID
    agent_id: UUID
    in_chain: bool
    step: int  # 0 for the first step, and for a task that is no chain's
    round: int  # 2 and 3: done again after the Board sent the result back
    by_person: bool  # a person began the piece of work; not: a schedule did
    state: TaskState
    outcome: str | None = None
    code: str | None = None
    findings: int = 0
    tools: tuple[str, ...] = ()


class JobTasks:
    """The pieces of work of the one workspace of its handle (ADR-039)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def between(self, since: datetime, until: datetime) -> list[JobTask]:
        """Every task of the pieces of work begun in ``[since, until)``, oldest first."""
        require_aware(since, until)
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_BETWEEN, *self._key, since, until)
        return [
            JobTask(**{**dict(row), "state": TaskState(row["state"]), "tools": tuple(row["tools"])})
            for row in rows
        ]


__all__ = ["JobTask", "JobTasks"]
