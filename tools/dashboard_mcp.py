"""The hourly check of approved custom MCP servers on this laptop (ADR-041 slice 2).

An approved server's tools must stay the ones the Chairman approved. While the
dashboard runs, :class:`McpDriftCheck` re-tests every approved server once at
start and then every hour; one that lists other tools is switched off
("changed since approved") until he approves it again. A failed round is
logged and tried again next hour; it never stops the dashboard.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable

from agentzaaheen.core.sdk import get_logger, say

CHECK_EVERY_S = 60 * 60.0


class McpDriftCheck:
    """Re-tests approved custom MCP servers: at start, then hourly."""

    def __init__(self, check: Callable[[], Awaitable[int]], *, every_s: float = CHECK_EVERY_S) -> None:
        self._check = check
        self._every_s = every_s
        self._task: asyncio.Task[None] | None = None
        self._log = get_logger("agentzaaheen.custom_mcp")

    async def round(self) -> None:
        """One check of every approved server; a failure is logged, never raised."""
        try:
            await self._check()
        except Exception as exc:  # noqa: BLE001  # a failed round must never end the checks
            say(self._log, "custom_mcp_drift_failed", kind=type(exc).__name__)

    async def start(self) -> None:
        """Start the checks (inside the web server's event loop)."""
        self._task = asyncio.create_task(self._run())

    async def close(self) -> None:
        """Stop the checks."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self) -> None:
        while True:
            await self.round()
            await asyncio.sleep(self._every_s)
