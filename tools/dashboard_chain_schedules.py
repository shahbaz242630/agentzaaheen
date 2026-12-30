"""Agent chains started on their own schedule (ADR-049 slice c, F22).

Split from ``tools.dashboard``. While the dashboard runs (and is live, not in
standby), :class:`ChainSchedules` checks once a minute
(:mod:`tools.dashboard_schedule_job`). For each active workspace, each chain
that is on and has a schedule is due (:func:`~agentzaaheen.core.scheduler.chain_schedule.due_day`)
when today, in the tenant's time zone (the settings' zone, the same one the
morning briefing uses), is one of its days, the local time has reached its
time, and it has not started on its schedule today. Then:

1. **Claim the day first** (:meth:`~agentzaaheen.core.store.AgentChains.claim_day`):
   one UPDATE that only succeeds while the chain's day is not already today,
   so two loops or a restart never start it twice on one day.
2. **Start the run** as ``system:schedule-<chain_id>``
   (:meth:`~agentzaaheen.core.runner.chains.ChainRuns.start_scheduled`):
   every step meets the same switches, caps, door and gate as Run now.
   A refusal (busy, an agent off, no model ...) is audited
   ``chain.schedule_skipped``, logged and noted on the board in plain words;
   it is not tried again until the chain's next scheduled day.

A restart later the same local day still starts a chain once; a day missed
entirely is not caught up. A workspace whose chains cannot be read is logged
and the others still go on; nothing ends the job but the dashboard stopping.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date
from functools import partial
from typing import Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from agentzaaheen.core.runner import WorkBoard
from agentzaaheen.core.runner.chains import ChainCode, RunStarted
from agentzaaheen.core.scheduler.chain_schedule import due_day
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import AgentChain, WorkspaceRow
from tools.dashboard_schedule_job import CHECK_EVERY_S, Clock, Due, ScheduleJob, Workspaces, Zone


class ScheduledChains(Protocol):
    """One workspace's chains as the job reads and claims them (``AgentChains`` in real use)."""

    async def scheduled(self) -> list[AgentChain]:
        """The chains that are on and have a schedule."""
        ...

    async def claim_day(self, chain_id: UUID, today: date) -> bool:
        """Mark today as started on its schedule; ``True`` for the one winner."""
        ...


class ScheduledStarter(Protocol):
    """Starts a chain on its schedule (``ChainRuns`` in real use)."""

    async def start_scheduled(
        self, workspace: WorkspaceRow, chain: AgentChain, board: WorkBoard | None
    ) -> RunStarted:
        """Start it as ``system:schedule-<id>``; a refusal is audited, logged and noted."""
        ...


class ChainSchedules(ScheduleJob):
    """Starts each workspace's scheduled chains when their time comes, once a day each."""

    def __init__(  # noqa: PLR0913  # the chains, who starts them, where notes go, the workspaces, clock, zone
        self,
        *,
        chains: Callable[[UUID], Awaitable[ScheduledChains]],
        starter: ScheduledStarter,
        board: Callable[[], Awaitable[WorkBoard]],
        directory: Workspaces,
        clock: Clock,
        zone: Zone,
        check_every_s: float = CHECK_EVERY_S,
    ) -> None:
        super().__init__(
            board=board, directory=directory, clock=clock, zone=zone, check_every_s=check_every_s
        )
        self._chains = chains
        self._starter = starter
        self._log = get_logger("agentzaaheen.chains")

    async def _due(self, workspace: WorkspaceRow, zone: ZoneInfo) -> list[Due]:
        chains = await self._chains(workspace.workspace_id)
        due = []
        for chain in await chains.scheduled():
            if chain.schedule_time is None or chain.schedule_days is None:  # pragma: no cover  # listed: both
                continue
            at, days, last = chain.schedule_time, chain.schedule_days, chain.last_scheduled_on
            today = due_day(self._clock(), zone, at=at, days=days, last=last)
            if today is not None:
                due.append(Due(at, partial(self._start_one, workspace, chains, chain, today)))
        return due

    async def _start_one(
        self, workspace: WorkspaceRow, chains: ScheduledChains, chain: AgentChain, today: date
    ) -> bool:
        # The day is claimed before the run starts: whoever loses the claim starts nothing.
        if not await chains.claim_day(chain.chain_id, today):
            return False
        run = await self._starter.start_scheduled(workspace, chain, await self._note_board())
        return run.code == ChainCode.STARTED

    def _unread(self, workspace: WorkspaceRow, code: str) -> None:
        say(self._log, "chain_schedules_unread", workspace=workspace.slug, code=code)

    def _failed(self, kind: str) -> None:
        say(self._log, "chain_schedule_job_failed", kind=kind)
