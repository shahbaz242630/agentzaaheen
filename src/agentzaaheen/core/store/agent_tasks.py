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

A task an agent's own schedule gave may be done again too (0079): :class:`Again` names the first task and the
round, one task per round and two at most.

A task keeps the fact sheet its agent was given (0083): the Board reads the same one, and the same piece of
work done again is given it again (:meth:`AgentTasks.work_sheet`).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum, StrEnum
from uuid import UUID

import asyncpg

from agentzaaheen.core.store.db import Connection, Scoped, require_aware, written

MAX_TASKS = 20  # an agent's newest tasks shown on its page
MAX_UNSEEN = 50  # notifications listed at most per workspace
TASK_INTERRUPTED = "task.interrupted"  # the dashboard stopped while the task waited or ran
# A finished task's outcome when its agent said the task is outside its job card (agent quality, 21 Dec):
# not a failure, and never retried. Any outcome fits agent_tasks' own check (0058), so no migration.
TASK_DECLINED = "declined"
# A scheduled task that was not worked: nothing its agent's job needs is connected in the project. Finished,
# with no run; its code says what to connect. (Fits 0058's own check too.)
TASK_NOT_CONNECTED = "not_connected"


class TaskState(StrEnum):
    """Where a task is."""

    QUEUED = "queued"
    RUNNING = "running"
    FINISHED = "finished"
    FAILED = "failed"


class Waiting(IntEnum):
    """Why a queued task is there. The lowest is taken first, however long another has waited (S9)."""

    PERSON = 0  # a person waits for it: they gave it, or started the chain run it is a step of
    SENT_BACK = 1  # the Board sent its result back: the same piece of work, done again
    CHAIN = 2  # a step of a chain that started by itself
    SCHEDULE = 3  # its agent's own schedule gave it


@dataclass(frozen=True)
class ChainLink:
    """Which run of which chain a task is a step of (0064); ``after_task``: the previous step's task."""

    chain_id: UUID
    chain_run: UUID
    step: int  # 0 for the first step
    after_task: UUID | None = None
    round: int = 1  # which round of the run's result it works for: 2 or 3 after the Board sent it back (0075)


@dataclass(frozen=True)
class Again:
    """A scheduled task done again after the Board sent its result back (0079): round 2 or 3 of it."""

    first_task: UUID
    round: int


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
    again: Again | None = None  # a scheduled task the Board sent back, done again (0079)
    sheet_id: UUID | None = None  # the fact sheet its agent was given (0083); none: it had none
    sheet_public: bool | None = None  # false: its agent read internal facts, so nothing may leave its run
    sheet_parts: tuple[str, ...] | None = None  # the parts of it that its role was given


_COLUMNS = """task_id, agent_id, task, asked_by, asked_at, state, started_at, finished_at, run_id, outcome,
    code, seen_at, chain_id, chain_run, chain_step, after_task, chain_round, again_of, again_round, sheet_id,
    sheet_public, sheet_parts"""
_ADD = """
INSERT INTO agentzaaheen.agent_tasks
    (tenant_id, project_id, task_id, agent_id, task, asked_by, asked_at, state, chain_id, chain_run,
    chain_step, after_task, chain_round, again_of, again_round)
VALUES ($1, $2, $3, $4, $5, $6, $7, 'queued', $8, $9, $10, $11, $12, $13, $14)
"""
# A chain's step: kept only while none of the chain's tasks waits or runs (one run of a chain at a time).
_ADD_STEP = (
    _ADD
    + """ON CONFLICT (tenant_id, project_id, chain_id)
    WHERE chain_id IS NOT NULL AND state IN ('queued', 'running') DO NOTHING"""
)
# Why a queued task ``t`` waits, as ``Waiting`` numbers it. A chain run is a person's when its first step is.
_WHY = """CASE
    WHEN NOT starts_with(t.asked_by, 'system:') OR EXISTS (SELECT 1 FROM agentzaaheen.agent_tasks AS f
        WHERE f.tenant_id = t.tenant_id AND f.project_id = t.project_id AND f.chain_run = t.chain_run
            AND f.chain_step = 0 AND NOT starts_with(f.asked_by, 'system:')) THEN 0
    WHEN t.asked_by = 'system:board' THEN 1
    WHEN t.chain_id IS NOT NULL THEN 2
    ELSE 3 END"""
# A step of a chain goes by its age among the tasks that started by themselves, like any of them.
_NEXT_FIRST = f"least({_WHY}, 2), t.asked_at, t.task_id"
_CLAIM = f"""
UPDATE agentzaaheen.agent_tasks SET state = 'running', started_at = $4
WHERE tenant_id = $1 AND project_id = $2 AND task_id = (
    SELECT t.task_id FROM agentzaaheen.agent_tasks AS t
    WHERE t.tenant_id = $1 AND t.project_id = $2 AND t.agent_id = $3 AND t.state = 'queued'
        AND (NOT $5::boolean OR {_WHY} = 0)
    ORDER BY {_NEXT_FIRST} LIMIT 1 FOR UPDATE OF t SKIP LOCKED
)
RETURNING {_COLUMNS}
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_END = """
UPDATE agentzaaheen.agent_tasks SET state = $4, finished_at = $5, run_id = $6, outcome = $7, code = $8
WHERE tenant_id = $1 AND project_id = $2 AND task_id = $3 AND state IN ('queued', 'running')
"""
_GIVE_SHEET = """
UPDATE agentzaaheen.agent_tasks SET sheet_id = $4, sheet_public = $5, sheet_parts = $6
WHERE tenant_id = $1 AND project_id = $2 AND task_id = $3 AND state = 'running' AND sheet_id IS NULL
RETURNING task_id
"""
# The first sheet given for the same piece of work: its chain's run, or the scheduled task it does again.
_WORK_SHEET = f"""
SELECT {_WHY} = 0 AS person, (
    SELECT s.sheet_id FROM agentzaaheen.agent_tasks AS s
    WHERE s.tenant_id = t.tenant_id AND s.project_id = t.project_id AND s.sheet_id IS NOT NULL
        AND (s.chain_run = t.chain_run OR s.task_id = t.again_of OR s.again_of = t.again_of)
    ORDER BY s.started_at, s.task_id LIMIT 1
) AS sheet_id
FROM agentzaaheen.agent_tasks AS t WHERE t.tenant_id = $1 AND t.project_id = $2 AND t.task_id = $3
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
# Whether this task, or another try or round of the same piece of work, was given internal facts.
_INSIDE = """
SELECT EXISTS (SELECT 1 FROM agentzaaheen.agent_tasks AS t
    JOIN agentzaaheen.agent_tasks AS s ON s.tenant_id = t.tenant_id AND s.project_id = t.project_id
    WHERE t.tenant_id = $1 AND t.project_id = $2 AND t.task_id = $3 AND s.sheet_public = false
        AND (s.task_id = t.task_id OR (s.chain_run = t.chain_run AND s.chain_step = t.chain_step)
            OR s.task_id = t.again_of OR s.again_of = t.again_of OR s.again_of = t.task_id))
"""
_INTERRUPT = f"""
UPDATE agentzaaheen.agent_tasks SET state = 'failed', finished_at = $3, code = $4
WHERE tenant_id = $1 AND project_id = $2 AND state = 'running'
RETURNING {_COLUMNS}
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_QUEUED_AGENTS = """
SELECT agent_id, min(asked_at) AS since FROM agentzaaheen.agent_tasks
WHERE tenant_id = $1 AND project_id = $2 AND state = 'queued'
GROUP BY agent_id ORDER BY since, agent_id
"""
_QUEUED = f"""
SELECT {_WHY} AS why FROM agentzaaheen.agent_tasks AS t
WHERE t.tenant_id = $1 AND t.project_id = $2 AND t.agent_id = $3 AND t.state = 'queued'
ORDER BY {_NEXT_FIRST}
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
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
# The newest task the agent's own schedule gave it (never one done again, which the Board asked for).
_LAST_SCHEDULED = f"""
SELECT {_COLUMNS} FROM agentzaaheen.agent_tasks
WHERE tenant_id = $1 AND project_id = $2 AND agent_id = $3
    AND asked_by = 'system:agent-schedule-' || agent_id::text AND task_id IS DISTINCT FROM $4
ORDER BY asked_at DESC, task_id LIMIT 1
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
# A scheduled task's result (0079): the same, over the task and each time it was done again.
_RESULT_UNTRUSTED = """
SELECT EXISTS (SELECT 1 FROM agentzaaheen.agent_tasks AS t
    LEFT JOIN agentzaaheen.runs AS r
        ON r.tenant_id = t.tenant_id AND r.project_id = t.project_id AND r.id = t.run_id
    WHERE t.tenant_id = $1 AND t.project_id = $2 AND (t.task_id = $3 OR t.again_of = $3)
        AND t.run_id IS NOT NULL AND (r.id IS NULL OR r.trust <> 'trusted'))
"""
_RESULT_TASKS = f"""
SELECT {_COLUMNS} FROM agentzaaheen.agent_tasks
WHERE tenant_id = $1 AND project_id = $2 AND (task_id = $3 OR again_of = $3)
ORDER BY coalesce(again_round, 1)
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_PROPOSED = """
SELECT EXISTS (SELECT 1 FROM agentzaaheen.actions
    WHERE tenant_id = $1 AND project_id = $2 AND run_id = ANY($3::uuid[]))
"""
# Results of an agent's own schedule that no review was kept for: the app stopped while one was read.
_UNREVIEWED = f"""
SELECT {_COLUMNS} FROM agentzaaheen.agent_tasks AS t
WHERE tenant_id = $1 AND project_id = $2 AND state = 'finished' AND outcome = 'ok'
    AND asked_by = 'system:agent-schedule-' || agent_id::text
    AND EXISTS (SELECT 1 FROM agentzaaheen.findings AS f
        WHERE f.tenant_id = t.tenant_id AND f.project_id = t.project_id AND f.run_id = t.run_id)
    AND NOT EXISTS (SELECT 1 FROM agentzaaheen.chain_reviews AS v
        WHERE v.tenant_id = t.tenant_id AND v.project_id = t.project_id AND v.chain_run = t.task_id)
ORDER BY finished_at DESC, task_id LIMIT $3
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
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
    first, again_round = values.pop("again_of"), values.pop("again_round")
    again = None if first is None else Again(first, again_round)
    parts = values.pop("sheet_parts")
    values["sheet_parts"] = None if parts is None else tuple(parts)
    return AgentTask(**{**values, "state": TaskState(values["state"]), "chain": chain, "again": again})


def _link(task: AgentTask) -> tuple[UUID | int | None, ...]:
    """The columns that say what a task is a part of: its chain's run, or a scheduled task done again."""
    chain, again = task.chain, task.again
    fix = (None, None) if again is None else (again.first_task, again.round)
    if chain is None:
        return None, None, None, None, 1, *fix
    return chain.chain_id, chain.chain_run, chain.step, chain.after_task, chain.round, *fix


async def add_step_in(conn: Connection, key: tuple[UUID, UUID], task: AgentTask) -> bool:
    """Keep a chain's step in the caller's transaction; ``False`` when another task of its chain is going."""
    if task.chain is None:
        raise ValueError("a chain step names its chain")
    require_aware(task.asked_at)
    done = await conn.execute(
        _ADD_STEP, *key, task.task_id, task.agent_id, task.task, task.asked_by, task.asked_at, *_link(task)
    )
    return done.split()[-1] == "1"


async def add_again_in(conn: Connection, key: tuple[UUID, UUID], task: AgentTask) -> None:
    """Keep a scheduled task done again in the caller's transaction (0079 refuses a third one)."""
    require_aware(task.asked_at)
    await conn.execute(
        _ADD, *key, task.task_id, task.agent_id, task.task, task.asked_by, task.asked_at, *_link(task)
    )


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

    async def result_untrusted(self, first_task: UUID) -> bool:
        """Whether any try of a scheduled task ended untrusted (``runs.trust``), so its result is too."""
        async with self._scope.connection() as conn:
            return bool(await conn.fetchval(_RESULT_UNTRUSTED, *self._key, first_task))

    async def result_tasks(self, first_task: UUID) -> list[AgentTask]:
        """A scheduled task and each time it was done again, in round order."""
        async with self._scope.connection() as conn:
            return [_task(row) for row in await conn.fetch(_RESULT_TASKS, *self._key, first_task)]

    async def proposed(self, run_ids: Sequence[UUID]) -> bool:
        """Whether any of these runs proposed something that would act (an email, an outside tool)."""
        async with self._scope.connection() as conn:
            return bool(await conn.fetchval(_PROPOSED, *self._key, list(run_ids)))

    async def unreviewed(self, *, limit: int = MAX_UNSEEN) -> list[AgentTask]:
        """Finished scheduled tasks with a result and no review kept (the app stopped in between)."""
        async with self._scope.connection() as conn:
            return [_task(row) for row in await conn.fetch(_UNREVIEWED, *self._key, limit)]

    async def chains_latest(self) -> dict[UUID, AgentTask]:
        """Each chain's newest step task (its last run, as far as it got)."""
        async with self._scope.connection() as conn:
            return {row["chain_id"]: _task(row) for row in await conn.fetch(_CHAINS_LATEST, *self._key)}

    async def claim(self, agent_id: UUID, now: datetime, *, persons: bool = False) -> AgentTask | None:
        """Take the agent's next queued task and mark it running; ``None`` when none waits.

        The oldest one a person waits for, else one the Board sent back, else the oldest (:class:`Waiting`).
        ``persons``: only one a person waits for.
        """
        require_aware(now)
        async with self._scope.write("an agent task started") as conn:
            row = await conn.fetchrow(_CLAIM, *self._key, agent_id, now, persons)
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

    async def give_sheet(
        self, task_id: UUID, sheet_id: UUID, *, public: bool, parts: Sequence[str] = ()
    ) -> bool:
        """Keep which fact sheet the running task's agent is given, once. ``False``: it was not kept."""
        async with self._scope.write("a task's fact sheet") as conn:
            return written(
                await conn.fetchval(_GIVE_SHEET, *self._key, task_id, sheet_id, public, list(parts))
            )

    async def work_sheet(self, task_id: UUID) -> tuple[bool, UUID | None]:
        """Whether a person waits for the task, and the sheet its piece of work was given before, if any."""
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(_WORK_SHEET, *self._key, task_id)
        return (False, None) if row is None else (row["person"], row["sheet_id"])

    async def inside(self, task_id: UUID) -> bool:
        """Whether the task's piece of work was given internal facts, in this try or round or another."""
        async with self._scope.connection() as conn:
            return bool(await conn.fetchval(_INSIDE, *self._key, task_id))

    async def interrupt(self, now: datetime) -> list[AgentTask]:
        """Mark every running task failed (the dashboard stopped while it ran); those tasks, as they ended."""
        require_aware(now)
        async with self._scope.write("agent tasks interrupted") as conn:
            return [_task(row) for row in await conn.fetch(_INTERRUPT, *self._key, now, TASK_INTERRUPTED)]

    async def queued_agents(self) -> dict[UUID, datetime]:
        """The agents with a task waiting to start, and since when; the longest waiting first."""
        async with self._scope.connection() as conn:
            return {row["agent_id"]: row["since"] for row in await conn.fetch(_QUEUED_AGENTS, *self._key)}

    async def queued(self, agent_id: UUID) -> list[Waiting]:
        """Why each queued task of this agent waits, in the order :meth:`claim` takes them."""
        async with self._scope.connection() as conn:
            return [Waiting(row["why"]) for row in await conn.fetch(_QUEUED, *self._key, agent_id)]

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

    async def last_scheduled(self, agent_id: UUID, *, but: UUID | None = None) -> AgentTask | None:
        """The newest task the agent's own schedule gave it (``but`` this one), or ``None``."""
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(_LAST_SCHEDULED, *self._key, agent_id, but)
        return None if row is None else _task(row)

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
