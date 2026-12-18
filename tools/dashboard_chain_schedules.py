"""Agent chains started on their own schedule (ADR-049 slice c, F22).

Split from ``tools.dashboard``. While the dashboard runs (and is live, not in
standby), :class:`ChainSchedules` checks once a minute, whether or not anyone
has the page open. For each active workspace, each chain that is on and has a
schedule is due (:func:`~agentzaaheen.core.scheduler.chain_schedule.due_day`)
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

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Sequence
from datetime import date, datetime
from typing import Protocol
from uuid import UUID
from zoneinfo import ZoneInfo

from agentzaaheen.core.runner import WorkBoard
from agentzaaheen.core.runner.chains import ChainCode, RunStarted
from agentzaaheen.core.scheduler.chain_schedule import due_day
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import AgentChain, StoreError, WorkspaceRow

CHECK_EVERY_S = 60.0

Clock = Callable[[], datetime]
Zone = Callable[[], Awaitable[ZoneInfo]]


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


class Workspaces(Protocol):
    """The active workspaces (``WorkspaceDirectory`` in real use)."""

    def all(self) -> Sequence[WorkspaceRow]:
        """Every active workspace."""
        ...


class ChainSchedules:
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
        self._chains = chains
        self._starter = starter
        self._board_source = board
        self._board: WorkBoard | None = None  # made on the first refusal that needs a note
        self._directory = directory
        self._clock = clock
        self._zone = zone
        self._check_every_s = check_every_s
        self._task: asyncio.Task[None] | None = None
        self._log = get_logger("agentzaaheen.chains")

    async def start(self) -> None:
        """Start checking once a minute (inside the web server's event loop)."""
        self._task = asyncio.create_task(self._run())

    async def close(self) -> None:
        """Stop checking (the dashboard is stopping)."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception as exc:  # noqa: BLE001  # a failed check must never end the job
                say(self._log, "chain_schedule_job_failed", kind=type(exc).__name__)
            await asyncio.sleep(self._check_every_s)

    async def tick(self) -> int:
        """One check of every active workspace; how many chains started on their schedule."""
        zone = await self._zone()
        started = 0
        for workspace in self._directory.all():
            try:
                started += await self._workspace(workspace, zone)
            except StoreError as exc:  # this workspace waits for the next check; the others go on
                say(self._log, "chain_schedules_unread", workspace=workspace.slug, code=exc.code.value)
        return started

    async def _workspace(self, workspace: WorkspaceRow, zone: ZoneInfo) -> int:
        chains = await self._chains(workspace.workspace_id)
        started = 0
        for chain in await chains.scheduled():
            if chain.schedule_time is None or chain.schedule_days is None:  # pragma: no cover  # listed: both
                continue
            at, days, last = chain.schedule_time, chain.schedule_days, chain.last_scheduled_on
            today = due_day(self._clock(), zone, at=at, days=days, last=last)
            # The day is claimed before the run starts: whoever loses the claim starts nothing.
            if today is None or not await chains.claim_day(chain.chain_id, today):
                continue
            run = await self._starter.start_scheduled(workspace, chain, await self._note_board())
            started += int(run.code == ChainCode.STARTED)
        return started

    async def _note_board(self) -> WorkBoard | None:
        """Where a refusal's note goes (the runner's board); ``None`` when it cannot be made now."""
        if self._board is None:
            try:
                self._board = await self._board_source()
            except StoreError:
                return None  # the refusal is still audited and logged; only its note is missing
        return self._board
