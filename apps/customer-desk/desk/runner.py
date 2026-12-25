"""Keeps what is running: one shift per desk at a time."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from desk.shift import Job, Plan, Shift


class BusyError(Exception):
    """This desk's agent is already at work."""

    code = "run.busy"


class Runner:
    """Keeps the running tasks. Must be used from one event loop."""

    def __init__(self, shift: Shift, ended: Callable[[str], None]) -> None:
        self._shift, self._ended = shift, ended
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def running(self, desk_id: str) -> bool:
        """Whether this desk's agent is at work."""
        return desk_id in self._tasks

    def job(self, desk_id: str) -> Job | None:
        """The job it is at."""
        return self._shift.now.get(desk_id) if desk_id in self._tasks else None

    def start(self, desk_id: str, plan: Plan) -> None:
        """Start on a plan and return at once. Raises :class:`BusyError`."""
        if desk_id in self._tasks:
            raise BusyError(BusyError.code)
        self._tasks[desk_id] = asyncio.create_task(self._run(desk_id, plan))

    async def wait(self, desk_id: str) -> None:
        """Wait until a desk's run has ended, however it ends."""
        task = self._tasks.get(desk_id)
        if task is not None:
            await asyncio.wait([task])

    async def stop(self, desk_id: str) -> None:
        """Stop a desk's run and wait until it no longer writes."""
        task = self._tasks.get(desk_id)
        if task is not None:
            task.cancel()
            await asyncio.wait([task])
            self._forget(desk_id, task)

    def _forget(self, desk_id: str, task: asyncio.Task[None] | None) -> None:
        """Take this task off the list, and never one that was started after it."""
        if self._tasks.get(desk_id) is task:
            self._tasks.pop(desk_id, None)

    async def aclose(self) -> None:
        """Stop every run."""
        for desk_id in list(self._tasks):
            await self.stop(desk_id)

    async def _run(self, desk_id: str, plan: Plan) -> None:
        try:
            await self._shift.run(desk_id, plan)
        finally:
            self._forget(desk_id, asyncio.current_task())
        self._ended(desk_id)
