"""Tasks given to an agent, worked in the background (migration 0058, Agents tab revamp, 12 Dec 2026).

A task is ``queued`` when a person gives it, ``running`` once the dashboard's
task worker takes it, then ``finished`` (its run answered or found nothing) or
``failed`` (the run could not run or was refused, or the dashboard stopped half
way). Each ended task waits as a notification until the person has seen it.
A task only moves forward; the database refuses anything else.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

import asyncpg

from agentzaaheen.core.store.db import Scoped, require_aware

MAX_TASKS = 20  # an agent's newest tasks shown on its page
MAX_UNSEEN = 50  # notifications listed at most per workspace
TASK_INTERRUPTED = "task.interrupted"  # the dashboard stopped while the task waited or ran


class TaskState(StrEnum):
    """Where a task is."""

    QUEUED = "queued"
    RUNNING = "running"
    FINISHED = "finished"
    FAILED = "failed"


@dataclass(frozen=True)
class AgentTask:
    """One task given to one agent, and how far it got."""

    task_id: UUID
    agent_id: UUID
    task: str
    asked_by: str
    asked_at: datetime
    state: TaskState
    started_at: datetime | None = None
    finished_at: datetime | None = None
    run_id: UUID | None = None
    outcome: str | None = None
    code: str | None = None
    seen_at: datetime | None = None


_ADD = """
INSERT INTO agentzaaheen.agent_tasks
    (tenant_id, project_id, task_id, agent_id, task, asked_by, asked_at, state)
VALUES ($1, $2, $3, $4, $5, $6, $7, 'queued')
"""
_CLAIM = """
UPDATE agentzaaheen.agent_tasks SET state = 'running', started_at = $4
WHERE tenant_id = $1 AND project_id = $2 AND task_id = (
    SELECT task_id FROM agentzaaheen.agent_tasks
    WHERE tenant_id = $1 AND project_id = $2 AND agent_id = $3 AND state = 'queued'
    ORDER BY asked_at, task_id LIMIT 1 FOR UPDATE SKIP LOCKED
)
RETURNING task_id, agent_id, task, asked_by, asked_at, state, started_at, finished_at, run_id, outcome, code,
    seen_at
"""
_END = """
UPDATE agentzaaheen.agent_tasks SET state = $4, finished_at = $5, run_id = $6, outcome = $7, code = $8
WHERE tenant_id = $1 AND project_id = $2 AND task_id = $3 AND state IN ('queued', 'running')
"""
_INTERRUPT = """
UPDATE agentzaaheen.agent_tasks SET state = 'failed', finished_at = $3, code = $4
WHERE tenant_id = $1 AND project_id = $2 AND state = 'running'
RETURNING task_id, agent_id, task, asked_by, asked_at, state, started_at, finished_at, run_id, outcome, code,
    seen_at
"""
_QUEUED_AGENTS = """
SELECT DISTINCT agent_id FROM agentzaaheen.agent_tasks
WHERE tenant_id = $1 AND project_id = $2 AND state = 'queued'
"""
_WAITING = """
SELECT count(*) FROM agentzaaheen.agent_tasks
WHERE tenant_id = $1 AND project_id = $2 AND agent_id = $3 AND state IN ('queued', 'running')
"""
_OF_AGENT = """
SELECT task_id, agent_id, task, asked_by, asked_at, state, started_at, finished_at, run_id, outcome, code,
    seen_at FROM agentzaaheen.agent_tasks
WHERE tenant_id = $1 AND project_id = $2 AND agent_id = $3
ORDER BY asked_at DESC, task_id LIMIT $4
"""
_LATEST = """
SELECT DISTINCT ON (agent_id)
    task_id, agent_id, task, asked_by, asked_at, state, started_at, finished_at, run_id, outcome, code,
    seen_at FROM agentzaaheen.agent_tasks
WHERE tenant_id = $1 AND project_id = $2
ORDER BY agent_id, asked_at DESC, task_id
"""
_UNSEEN = """
SELECT task_id, agent_id, task, asked_by, asked_at, state, started_at, finished_at, run_id, outcome, code,
    seen_at FROM agentzaaheen.agent_tasks
WHERE tenant_id = $1 AND project_id = $2 AND finished_at IS NOT NULL AND seen_at IS NULL
ORDER BY finished_at DESC, task_id LIMIT $3
"""
_SEEN = """
UPDATE agentzaaheen.agent_tasks SET seen_at = $3
WHERE tenant_id = $1 AND project_id = $2 AND finished_at IS NOT NULL AND seen_at IS NULL
    AND ($4::uuid[] IS NULL OR task_id = ANY($4::uuid[]))
"""


def _task(row: asyncpg.Record) -> AgentTask:
    values = dict(row)
    return AgentTask(**{**values, "state": TaskState(values["state"])})


class AgentTasks:
    """The tasks of the one workspace of its handle."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def add(self, task: AgentTask) -> None:
        """Keep a new task, queued."""
        require_aware(task.asked_at)
        async with self._scope.write("an agent task") as conn:
            await conn.execute(
                _ADD, *self._key, task.task_id, task.agent_id, task.task, task.asked_by, task.asked_at
            )

    async def claim(self, agent_id: UUID, now: datetime) -> AgentTask | None:
        """Take the agent's oldest queued task and mark it running; ``None`` when none waits."""
        require_aware(now)
        async with self._scope.write("an agent task started") as conn:
            row = await conn.fetchrow(_CLAIM, *self._key, agent_id, now)
        return None if row is None else _task(row)

    async def end(  # noqa: PLR0913  # how it ended is several separate fields
        self,
        task_id: UUID,
        state: TaskState,
        now: datetime,
        *,
        run_id: UUID | None = None,
        outcome: str | None = None,
        code: str | None = None,
    ) -> None:
        """Keep how a queued or running task ended (``finished`` or ``failed``)."""
        if state not in {TaskState.FINISHED, TaskState.FAILED}:
            raise ValueError("a task ends as finished or failed")
        require_aware(now)
        async with self._scope.write("an agent task ended") as conn:
            await conn.execute(_END, *self._key, task_id, state.value, now, run_id, outcome, code)

    async def interrupt(self, now: datetime) -> list[AgentTask]:
        """Mark every running task failed (the dashboard stopped while it ran); those tasks, as they ended."""
        require_aware(now)
        async with self._scope.write("agent tasks interrupted") as conn:
            return [_task(row) for row in await conn.fetch(_INTERRUPT, *self._key, now, TASK_INTERRUPTED)]

    async def queued_agents(self) -> list[UUID]:
        """The agents with a task waiting to start."""
        async with self._scope.connection() as conn:
            return [row["agent_id"] for row in await conn.fetch(_QUEUED_AGENTS, *self._key)]

    async def waiting(self, agent_id: UUID) -> int:
        """How many of the agent's tasks are queued or running."""
        async with self._scope.connection() as conn:
            return int(await conn.fetchval(_WAITING, *self._key, agent_id))

    async def of_agent(self, agent_id: UUID, *, limit: int = MAX_TASKS) -> list[AgentTask]:
        """The agent's newest tasks, newest first."""
        if not 1 <= limit <= MAX_TASKS:
            raise ValueError(f"list 1 to {MAX_TASKS} tasks")
        async with self._scope.connection() as conn:
            return [_task(row) for row in await conn.fetch(_OF_AGENT, *self._key, agent_id, limit)]

    async def latest(self) -> dict[UUID, AgentTask]:
        """Each agent's newest task (the grid's idle / working / finished)."""
        async with self._scope.connection() as conn:
            return {row["agent_id"]: _task(row) for row in await conn.fetch(_LATEST, *self._key)}

    async def unseen(self, *, limit: int = MAX_UNSEEN) -> list[AgentTask]:
        """Ended tasks the person has not seen yet, newest first."""
        if not 1 <= limit <= MAX_UNSEEN:
            raise ValueError(f"list 1 to {MAX_UNSEEN} tasks")
        async with self._scope.connection() as conn:
            return [_task(row) for row in await conn.fetch(_UNSEEN, *self._key, limit)]

    async def mark_seen(self, now: datetime, task_ids: list[UUID] | None = None) -> int:
        """Mark ended tasks seen (only ``task_ids``, or every one); how many changed."""
        require_aware(now)
        async with self._scope.write("agent tasks seen") as conn:
            done = await conn.execute(_SEEN, *self._key, now, task_ids)
        return int(done.split()[-1])
