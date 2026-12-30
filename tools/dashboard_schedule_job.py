"""The once-a-minute check behind everything that starts on its own schedule.

Split from ``tools.dashboard``. While the dashboard runs (and is live, not in
standby), a :class:`ScheduleJob` looks once a minute, whether or not anyone has
the page open, through each active workspace for what is due. What is due, and
how it starts, is the job's own: agent chains
(:mod:`tools.dashboard_chain_schedules`) and single agents
(:mod:`tools.dashboard_agent_schedules`). Both claim the day before they start
anything, so two loops or a restart never start the same thing twice on a day.
Everything due in one check starts by its time of day, whichever project it is
in: after a stop the evening goes on in its own order.

A workspace whose schedules cannot be read is logged and the others still go
on; nothing ends the job but the dashboard stopping.
"""

from __future__ import annotations

import asyncio
import contextlib
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, time
from typing import Protocol
from zoneinfo import ZoneInfo

from agentzaaheen.core.runner import WorkBoard
from agentzaaheen.core.store import StoreError, WorkspaceRow

CHECK_EVERY_S = 60.0

Clock = Callable[[], datetime]
Zone = Callable[[], Awaitable[ZoneInfo]]


@dataclass(frozen=True)
class Due:
    """One thing whose time has come; ``start`` claims its day and starts it (whether it did)."""

    at: time
    start: Callable[[], Awaitable[bool]]


class Workspaces(Protocol):
    """The active workspaces (``WorkspaceDirectory`` in real use)."""

    def all(self) -> Sequence[WorkspaceRow]:
        """Every active workspace."""
        ...


class ScheduleJob(ABC):
    """Checks every active workspace once a minute and starts what is due."""

    def __init__(
        self,
        *,
        board: Callable[[], Awaitable[WorkBoard]],
        directory: Workspaces,
        clock: Clock,
        zone: Zone,
        check_every_s: float = CHECK_EVERY_S,
    ) -> None:
        self._board_source = board
        self._board: WorkBoard | None = None  # made on the first start, for a refusal's note
        self._directory = directory
        self._clock = clock
        self._zone = zone
        self._check_every_s = check_every_s
        self._task: asyncio.Task[None] | None = None

    @abstractmethod
    async def _due(self, workspace: WorkspaceRow, zone: ZoneInfo) -> Sequence[Due]:
        """What is due in this workspace now."""

    @abstractmethod
    def _unread(self, workspace: WorkspaceRow, code: str) -> None:
        """Log that this workspace's schedules could not be read."""

    @abstractmethod
    def _failed(self, kind: str) -> None:
        """Log that a whole check failed with an unexpected error of this kind."""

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
                self._failed(type(exc).__name__)
            await asyncio.sleep(self._check_every_s)

    async def tick(self) -> int:
        """One check of every active workspace; how many started on their schedule."""
        zone = await self._zone()
        due: list[tuple[WorkspaceRow, Due]] = []
        for workspace in self._directory.all():
            try:
                due += [(workspace, one) for one in await self._due(workspace, zone)]
            except StoreError as exc:  # this workspace waits for the next check; the others go on
                self._unread(workspace, exc.code.value)
        started = 0
        for workspace, one in sorted(due, key=lambda found: found[1].at):
            try:
                started += int(await one.start())
            except StoreError as exc:  # not claimed: it is still due at the next check
                self._unread(workspace, exc.code.value)
        return started

    async def _note_board(self) -> WorkBoard | None:
        """Where a refusal's note goes (the runner's board); ``None`` when it cannot be made now."""
        if self._board is None:
            try:
                self._board = await self._board_source()
            except StoreError:
                return None  # the refusal is still audited and logged; only its note is missing
        return self._board
