"""Tasks given to an agent, worked in the background (migration 0058, Agents tab revamp, 12 Dec 2026).

A task is ``queued`` when a person gives it, ``running`` once the dashboard's
task worker takes it, then ``finished`` (its run answered or found nothing) or
``failed`` (the run could not run or was refused, or the dashboard stopped half
way). A finished task whose agent declined it as outside its job card has the
outcome :data:`TASK_DECLINED`. Each ended task waits as a notification until the person has seen it.
A task only moves forward; the database refuses anything else.

A task may be one step of a run of an agent chain (migration 0064, ADR-049
slice b): :class:`ChainLink` names the chain, the run, the step and the task
before it. At most one task of a chain waits or runs at a time. Its ``round`` is above 1 only for the last
step done again after the Board sent the result back (0075, ADR-051 slice 2).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

import asyncpg

from agentzaaheen.core.store.db import Connection, Scoped, require_aware

MAX_TASKS = 20  # an agent's newest tasks shown on its page
MAX_UNSEEN = 50  # notifications listed at most per workspace
TASK_INTERRUPTED = "task.interrupted"  # the dashboard stopped while the task waited or ran
# A finished task's outcome when its agent said the task is outside its job card (agent quality, 21 Dec):
# not a failure, and never retried. Any outcome fits agent_tasks' own check (0058), so no migration.
TASK_DECLINED = "declined"


class TaskState(StrEnum):
    """Where a task is."""

    QUEUED = "queued"
    RUNNING = "running"
    FINISHED = "finished"
    FAILED = "failed"


@dataclass(frozen=True)
class ChainLink:
    """Which run of which chain a task is a step of (0064); ``after_task``: the previous step's task."""

    chain_id: UUID
    chain_run: UUID
    step: int  # 0 for the first step
    after_task: UUID | None = None
    round: int = 1  # which round of the run's result it works for: 2 or 3 after the Board sent it back (0075)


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
    chain: ChainLink | None = None  # the chain run it is a step of (ADR-049 slice b), if any


_COLUMNS = """task_id, agent_id, task, asked_by, asked_at, state, started_at, finished_at, run_id, outcome,
    code, seen_at, chain_id, chain_run, chain_step, after_task, chain_round"""
_ADD = """
INSERT INTO agentzaaheen.agent_tasks
    (tenant_id, project_id, task_id, agent_id, task, asked_by, asked_at, state, chain_id, chain_run,
    chain_step, after_task, chain_round)
VALUES ($1, $2, $3, $4, $5, $6, $7, 'queued', $8, $9, $10, $11, $12)
"""
# A chain's step: kept only while none of the chain's tasks waits or runs (one run of a chain at a time).
_ADD_STEP = (
    _ADD
    + """ON CONFLICT (tenant_id, project_id, chain_id)
    WHERE chain_id IS NOT NULL AND state IN ('queued', 'running') DO NOTHING"""
)
_CLAIM = f"""
UPDATE agentzaaheen.agent_tasks SET state = 'running', started_at = $4
WHERE tenant_id = $1 AND project_id = $2 AND task_id = (
    SELECT task_id FROM agentzaaheen.agent_tasks
    WHERE tenant_id = $1 AND project_id = $2 AND agent_id = $3 AND state = 'queued'
    ORDER BY asked_at, task_id LIMIT 1 FOR UPDATE SKIP LOCKED
)
RETURNING {_COLUMNS}
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_END = """
UPDATE agentzaaheen.agent_tasks SET state = $4, finished_at = $5, run_id = $6, outcome = $7, code = $8
WHERE tenant_id = $1 AND project_id = $2 AND task_id = $3 AND state IN ('queued', 'running')
"""
_INTERRUPT = f"""
UPDATE agentzaaheen.agent_tasks SET state = 'failed', finished_at = $3, code = $4
WHERE tenant_id = $1 AND project_id = $2 AND state = 'running'
RETURNING {_COLUMNS}
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_QUEUED_AGENTS = """
SELECT DISTINCT agent_id FROM agentzaaheen.agent_tasks
WHERE tenant_id = $1 AND project_id = $2 AND state = 'queued'
"""
_WAITING = """
SELECT count(*) FROM agentzaaheen.agent_tasks
WHERE tenant_id = $1 AND project_id = $2 AND agent_id = $3 AND state IN ('queued', 'running')
"""
_ONE = f"""
SELECT {_COLUMNS} FROM agentzaaheen.agent_tasks
WHERE tenant_id = $1 AND project_id = $2 AND task_id = $3
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_OF_AGENT = f"""
SELECT {_COLUMNS} FROM agentzaaheen.agent_tasks
WHERE tenant_id = $1 AND project_id = $2 AND agent_id = $3
ORDER BY asked_at DESC, task_id LIMIT $4
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_LATEST = f"""
SELECT DISTINCT ON (agent_id) {_COLUMNS} FROM agentzaaheen.agent_tasks
WHERE tenant_id = $1 AND project_id = $2
ORDER BY agent_id, asked_at DESC, task_id
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_CHAIN_BUSY = """
SELECT EXISTS (SELECT 1 FROM agentzaaheen.agent_tasks
    WHERE tenant_id = $1 AND project_id = $2 AND chain_id = $3 AND state IN ('queued', 'running'))
"""
_STEP_TRIES = """
SELECT count(*) FROM agentzaaheen.agent_tasks
WHERE tenant_id = $1 AND project_id = $2 AND chain_run = $3 AND chain_step = $4 AND chain_round = $5
"""
# The answer a round of a run ended with, if its step finished (a declined task made no result).
_ANSWERED = f"""
SELECT {_COLUMNS} FROM agentzaaheen.agent_tasks
WHERE tenant_id = $1 AND project_id = $2 AND chain_run = $3 AND chain_round = $4
    AND state = 'finished' AND run_id IS NOT NULL AND outcome IS DISTINCT FROM '{TASK_DECLINED}'
ORDER BY finished_at DESC, task_id LIMIT 1
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
# A chain run read outside text when any of its steps' runs did (or a step has no run to judge by).
_CHAIN_UNTRUSTED = """
SELECT EXISTS (SELECT 1 FROM agentzaaheen.agent_tasks AS t
    LEFT JOIN agentzaaheen.runs AS r
        ON r.tenant_id = t.tenant_id AND r.project_id = t.project_id AND r.id = t.run_id
    WHERE t.tenant_id = $1 AND t.project_id = $2 AND t.chain_run = $3 AND t.run_id IS NOT NULL
        AND (r.id IS NULL OR r.trust <> 'trusted'))
"""
_CHAINS_LATEST = f"""
SELECT DISTINCT ON (chain_id) {_COLUMNS} FROM agentzaaheen.agent_tasks
WHERE tenant_id = $1 AND project_id = $2 AND chain_id IS NOT NULL
ORDER BY chain_id, asked_at DESC, chain_step DESC, task_id
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_UNSEEN = f"""
SELECT {_COLUMNS} FROM agentzaaheen.agent_tasks
WHERE tenant_id = $1 AND project_id = $2 AND finished_at IS NOT NULL AND seen_at IS NULL
ORDER BY finished_at DESC, task_id LIMIT $3
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_SEEN = """
UPDATE agentzaaheen.agent_tasks SET seen_at = $3
WHERE tenant_id = $1 AND project_id = $2 AND finished_at IS NOT NULL AND seen_at IS NULL
    AND ($4::uuid[] IS NULL OR task_id = ANY($4::uuid[]))
"""


def _task(row: asyncpg.Record) -> AgentTask:
    values = dict(row)
    chain_id, run, step, after, turn = (
        values.pop(k) for k in ("chain_id", "chain_run", "chain_step", "after_task", "chain_round")
    )
    chain = None if chain_id is None else ChainLink(chain_id, run, step, after, turn)
    return AgentTask(**{**values, "state": TaskState(values["state"]), "chain": chain})


def _link(task: AgentTask) -> tuple[UUID | None, UUID | None, int | None, UUID | None, int]:
    chain = task.chain
    if chain is None:
        return None, None, None, None, 1
    return chain.chain_id, chain.chain_run, chain.step, chain.after_task, chain.round


async def add_step_in(conn: Connection, key: tuple[UUID, UUID], task: AgentTask) -> bool:
    """Keep a chain's step in the caller's transaction; ``False`` when another task of its chain is going."""
    if task.chain is None:
        raise ValueError("a chain step names its chain")
    require_aware(task.asked_at)
    done = await conn.execute(
        _ADD_STEP, *key, task.task_id, task.agent_id, task.task, task.asked_by, task.asked_at, *_link(task)
    )
    return done.split()[-1] == "1"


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
                _ADD,
                *self._key,
                task.task_id,
                task.agent_id,
                task.task,
                task.asked_by,
                task.asked_at,
                *_link(task),
            )

    async def add_step(self, task: AgentTask) -> bool:
        """Keep a chain's step, queued; ``False`` when another task of its chain waits or runs."""
        async with self._scope.write("a chain step") as conn:
            return await add_step_in(conn, self._key, task)

    async def get(self, task_id: UUID) -> AgentTask | None:
        """One task of this workspace, or ``None``."""
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(_ONE, *self._key, task_id)
        return None if row is None else _task(row)

    async def chain_busy(self, chain_id: UUID) -> bool:
        """Whether a task of the chain is queued or running (a run of it is under way)."""
        async with self._scope.connection() as conn:
            return bool(await conn.fetchval(_CHAIN_BUSY, *self._key, chain_id))

    async def step_tries(self, link: ChainLink) -> int:
        """How many tasks a run has had at this step in this round (its first try and any retry)."""
        async with self._scope.connection() as conn:
            return int(await conn.fetchval(_STEP_TRIES, *self._key, link.chain_run, link.step, link.round))

    async def answered(self, chain_run: UUID, round_no: int) -> AgentTask | None:
        """The last step's finished task of one later round of a run, or ``None`` when it made no result."""
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(_ANSWERED, *self._key, chain_run, round_no)
        return None if row is None else _task(row)

    async def chain_untrusted(self, chain_run: UUID) -> bool:
        """Whether any step of this chain run read outside text (``runs.trust``), so its result did too."""
        async with self._scope.connection() as conn:
            return bool(await conn.fetchval(_CHAIN_UNTRUSTED, *self._key, chain_run))

    async def chains_latest(self) -> dict[UUID, AgentTask]:
        """Each chain's newest step task (its last run, as far as it got)."""
        async with self._scope.connection() as conn:
            return {row["chain_id"]: _task(row) for row in await conn.fetch(_CHAINS_LATEST, *self._key)}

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
