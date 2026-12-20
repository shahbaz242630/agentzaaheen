"""The daily look at "Not important" marks, for lessons agents may learn (ADR-050 slice 1).

While the dashboard runs, :class:`LessonRounds` runs a round some minutes after start and then once a day:
in every workspace on the server's own list, at most once per UTC day each (a restart the same day skips
the workspaces already done). Each round only *proposes* lessons for a person to decide
(:meth:`~agentzaaheen.core.policy.lessons.LessonDesk.round_all`). A failed round is said in plain words and
tried again the next day; it never stops the dashboard.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Sequence
from datetime import date, datetime
from uuid import UUID

from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import WorkspaceRow

ROUND_FIRST_AFTER_S = 10 * 60.0
ROUND_EVERY_S = 24 * 60 * 60.0

RoundAll = Callable[[Sequence[WorkspaceRow]], Awaitable[int]]


class LessonRounds:
    """The daily lesson rounds: one some minutes after start, then every day; once a day per workspace."""

    def __init__(
        self,
        round_all: RoundAll,
        directory: WorkspaceDirectory,
        *,
        clock: Callable[[], datetime],
        first_after_s: float = ROUND_FIRST_AFTER_S,
        every_s: float = ROUND_EVERY_S,
    ) -> None:
        self._round_all = round_all
        self._directory = directory
        self._clock = clock
        self._first_after_s = first_after_s
        self._every_s = every_s
        self._done: dict[UUID, date] = {}
        self._task: asyncio.Task[None] | None = None
        self._log = get_logger("agentzaaheen.lessons")

    async def round(self) -> int:
        """One round in each workspace not yet done today; how many lessons it proposed. Never raises."""
        today = self._clock().date()
        due = [w for w in self._directory.all() if self._done.get(w.workspace_id) != today]
        if not due:
            return 0
        try:
            proposed = await self._round_all(due)
        except Exception as exc:  # noqa: BLE001  # a failed round must never end the daily rounds
            say(self._log, "lessons_daily_failed", kind=type(exc).__name__)
            return 0
        for workspace in due:
            self._done[workspace.workspace_id] = today
        return proposed

    async def start(self) -> None:
        """Start the rounds (inside the web server's event loop)."""
        self._task = asyncio.create_task(self._run())

    async def close(self) -> None:
        """Stop the rounds."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self) -> None:
        await asyncio.sleep(self._first_after_s)
        while True:
            await self.round()
            await asyncio.sleep(self._every_s)


__all__ = ["LessonRounds"]
