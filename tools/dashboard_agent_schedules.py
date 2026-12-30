"""Single agents started on their own schedule (migration 0077).

The same once-a-minute check as the chains' (:mod:`tools.dashboard_schedule_job`)
and the same clock rules (:func:`~agentzaaheen.core.scheduler.chain_schedule.due_day`,
in the tenant's time zone). For each agent whose schedule is on and due:

1. **Claim the day first** (:meth:`~agentzaaheen.core.store.AgentSchedules.claim_day`),
   so two loops or a restart never start it twice on one day.
2. **Give it its standing task** (:meth:`~tools.dashboard_ask.LaptopAsk.start_scheduled`),
   an ordinary task like one given by hand: the same switches, caps, door,
   gate and audit. A refusal is audited, logged and noted on the board in plain
   words, and is not tried again until the agent's next scheduled day.

If the database fails after the day was claimed, that day's task is lost, and
the log says so; the other agents still start.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date
from functools import partial
from typing import Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from agentzaaheen.core.api.agent_ask import STARTED, Asked
from agentzaaheen.core.runner import WorkBoard
from agentzaaheen.core.scheduler.chain_schedule import due_day
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import AgentSchedule, StoreError, WorkspaceRow
from tools.dashboard_schedule_job import CHECK_EVERY_S, Clock, Due, ScheduleJob, Workspaces, Zone


class ScheduledAgents(Protocol):
    """One workspace's schedules as the job reads and claims them (``AgentSchedules`` in real use)."""

    async def scheduled(self) -> list[AgentSchedule]:
        """The schedules that are on."""
        ...

    async def claim_day(self, agent_id: UUID, today: date) -> AgentSchedule | None:
        """Mark today as started; the schedule as it is now, for the one winner."""
        ...


class AgentStarter(Protocol):
    """Gives an agent its scheduled task (``LaptopAsk`` in real use)."""

    async def start_scheduled(
        self, workspace: WorkspaceRow, schedule: AgentSchedule, board: WorkBoard | None
    ) -> Asked:
        """Queue it as the schedule; a refusal is audited, logged and noted."""
        ...


class AgentScheduleJob(ScheduleJob):
    """Gives each workspace's scheduled agents their task when their time comes, once a day each."""

    def __init__(  # noqa: PLR0913  # the schedules, who starts them, where notes go, the workspaces, clock, zone
        self,
        *,
        schedules: Callable[[UUID], Awaitable[ScheduledAgents]],
        starter: AgentStarter,
        board: Callable[[], Awaitable[WorkBoard]],
        directory: Workspaces,
        clock: Clock,
        zone: Zone,
        check_every_s: float = CHECK_EVERY_S,
    ) -> None:
        super().__init__(
            board=board, directory=directory, clock=clock, zone=zone, check_every_s=check_every_s
        )
        self._schedules = schedules
        self._starter = starter
        self._log = get_logger("agentzaaheen.agents")

    async def _due(self, workspace: WorkspaceRow, zone: ZoneInfo) -> list[Due]:
        schedules = await self._schedules(workspace.workspace_id)
        due = []
        for one in await schedules.scheduled():
            today = due_day(
                self._clock(), zone, at=one.schedule_time, days=one.schedule_days, last=one.last_scheduled_on
            )
            if today is not None:
                start = partial(self._start_one, workspace, schedules, one.agent_id, today)
                due.append(Due(one.schedule_time, start))
        return due

    async def _start_one(
        self, workspace: WorkspaceRow, schedules: ScheduledAgents, agent_id: UUID, today: date
    ) -> bool:
        # The day is claimed before the task is queued: whoever loses the claim starts nothing.
        claimed = await schedules.claim_day(agent_id, today)
        if claimed is None:
            return False
        try:
            asked = await self._starter.start_scheduled(workspace, claimed, await self._note_board())
        except StoreError as exc:
            say(self._log, "agent_schedule_failed", workspace=workspace.slug, code=exc.code.value)
            return False
        return asked.verdict == STARTED

    def _unread(self, workspace: WorkspaceRow, code: str) -> None:
        say(self._log, "agent_schedules_unread", workspace=workspace.slug, code=code)

    def _failed(self, kind: str) -> None:
        say(self._log, "agent_schedule_job_failed", kind=kind)
