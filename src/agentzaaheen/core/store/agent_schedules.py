"""An agent's own schedule: its standing task and when it starts by itself (migration 0077).

At most one per agent: the owner's own words, a local time of day and a
weekday mask (Monday 1 ... Sunday 64), in the tenant's time zone, on or off.
The words are shown back to people with a role in the workspace and given to
the agent as its task; never written to a log. The scheduler claims the day
(:meth:`AgentSchedules.claim_day`) before it queues the task, so an agent
starts at most once a day on its schedule however many loops look. The app
never deletes a schedule; deleting a workspace for good removes it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from uuid import UUID

import asyncpg

from agentzaaheen.core.store.db import Scoped, require_aware


@dataclass(frozen=True)
class AgentSchedule:
    """One agent's schedule, and who last set it."""

    agent_id: UUID
    task: str
    schedule_time: time
    schedule_days: int
    enabled: bool
    set_by: str
    set_at: datetime
    step_up_at: datetime
    last_scheduled_on: date | None = None  # the local day it last started on its schedule


_COLUMNS = """agent_id, task, schedule_time, schedule_days, enabled, set_by, set_at, step_up_at,
    last_scheduled_on"""
# A day already done stays done: a schedule saved after its time today first starts on its next day.
_PUT = """
INSERT INTO agentzaaheen.agent_schedules AS kept
    (tenant_id, project_id, agent_id, task, schedule_time, schedule_days, enabled, set_by, set_at,
    step_up_at, last_scheduled_on)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
ON CONFLICT (tenant_id, project_id, agent_id) DO UPDATE
SET task = EXCLUDED.task, schedule_time = EXCLUDED.schedule_time, schedule_days = EXCLUDED.schedule_days,
    enabled = EXCLUDED.enabled, set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at,
    step_up_at = EXCLUDED.step_up_at,
    last_scheduled_on = COALESCE(EXCLUDED.last_scheduled_on, kept.last_scheduled_on)
"""
_LISTED = f"""
SELECT {_COLUMNS} FROM agentzaaheen.agent_schedules
WHERE tenant_id = $1 AND project_id = $2 AND (enabled OR NOT $3)
ORDER BY agent_id
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
# One claimer wins the day: the row changes only while its day is not already today.
_CLAIM = f"""
UPDATE agentzaaheen.agent_schedules SET last_scheduled_on = $4
WHERE tenant_id = $1 AND project_id = $2 AND agent_id = $3 AND enabled
    AND last_scheduled_on IS DISTINCT FROM $4
RETURNING {_COLUMNS}
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value


class AgentSchedules:
    """The agents' schedules of the one workspace of its handle."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def put(self, schedule: AgentSchedule) -> None:
        """Set the agent's schedule, in place of any it had.

        ``last_scheduled_on`` counts that day as already started; ``None`` keeps the day kept before.
        """
        require_aware(schedule.set_at, schedule.step_up_at)
        if schedule.schedule_time.tzinfo is not None:
            raise ValueError("a schedule's time is a local time, without a zone of its own")
        async with self._scope.write("an agent's schedule") as conn:
            await conn.execute(
                _PUT,
                *self._key,
                schedule.agent_id,
                schedule.task,
                schedule.schedule_time,
                schedule.schedule_days,
                schedule.enabled,
                schedule.set_by,
                schedule.set_at,
                schedule.step_up_at,
                schedule.last_scheduled_on,
            )

    async def listed(self) -> list[AgentSchedule]:
        """Every agent's schedule, on or off."""
        return await self._list(only_on=False)

    async def scheduled(self) -> list[AgentSchedule]:
        """The schedules that are on."""
        return await self._list(only_on=True)

    async def _list(self, *, only_on: bool) -> list[AgentSchedule]:
        async with self._scope.connection() as conn:
            return [_schedule(row) for row in await conn.fetch(_LISTED, *self._key, only_on)]

    async def claim_day(self, agent_id: UUID, today: date) -> AgentSchedule | None:
        """Mark ``today`` (local) as the day it started; the schedule as it is now, for the one winner.

        ``None`` when it already started today, or is off (or gone).
        """
        async with self._scope.write("an agent's scheduled day") as conn:
            row = await conn.fetchrow(_CLAIM, *self._key, agent_id, today)
        return None if row is None else _schedule(row)


def _schedule(row: asyncpg.Record) -> AgentSchedule:
    return AgentSchedule(**dict(row))
