"""Runs the agent over a desk's emails: one run per desk, a few emails side by side."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence

from desk.agent import Agent, Result
from desk.log import note


class BusyError(Exception):
    """This desk's agent is already at work."""

    code = "run.busy"


class Runner:
    """Keeps the running tasks. Must be used from one event loop."""

    def __init__(self, agent: Agent, emails_at_once: int, ended: Callable[[str], None]) -> None:
        self._agent, self._at_once, self._ended = agent, emails_at_once, ended
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def running(self, desk_id: str) -> bool:
        """Whether this desk's agent is at work."""
        return desk_id in self._tasks

    def start(self, desk_id: str, email_ids: Sequence[str], *, prepare: bool = False) -> None:
        """Start on these emails and return at once. Raises :class:`BusyError`.

        ``prepare``: the owner asked for a reply to them.
        """
        if desk_id in self._tasks:
            raise BusyError(BusyError.code)
        self._tasks[desk_id] = asyncio.create_task(
            self._run(desk_id, email_ids, self._agent.prepare if prepare else self._agent.handle)
        )

    async def stop(self, desk_id: str) -> None:
        """Stop a desk's run and wait until it no longer writes."""
        task = self._tasks.get(desk_id)
        if task is not None:
            task.cancel()
            await asyncio.wait([task])
            self._tasks.pop(desk_id, None)

    async def aclose(self) -> None:
        """Stop every run."""
        for desk_id in list(self._tasks):
            await self.stop(desk_id)

    async def _run(
        self, desk_id: str, email_ids: Sequence[str], work: Callable[[str, str], Awaitable[Result]]
    ) -> None:
        slots = asyncio.Semaphore(self._at_once)
        limit_reached = False

        async def one(email_id: str) -> None:
            nonlocal limit_reached
            async with slots:
                if limit_reached:  # the rest stay "new"
                    return
                try:
                    result = await work(desk_id, email_id)
                except Exception as exc:  # noqa: BLE001 - one email's fault must not stop the others; it is logged and shown
                    note("email_crashed", error=type(exc).__name__)
                    self._agent.crashed(desk_id, email_id)
                    return
                limit_reached = limit_reached or result.state == "failed"

        try:
            async with asyncio.TaskGroup() as group:
                for email_id in email_ids:
                    group.create_task(one(email_id))
        finally:
            self._tasks.pop(desk_id, None)
        self._ended(desk_id)
        note("run_ended", emails=len(email_ids))
