"""A background job that needs the laptop database keeps trying until the database answers (8 Dec 2026).

The dashboard can start while its database is still starting (the laptop's Postgres container came up a
moment after it on 8 Dec 2026). The mailbox reader and the connector reader used to try the database once
at start and, if it failed, never again: a mailbox connected later that day was not read until the
dashboard was restarted. Now each such job waits with :func:`when_ready`: it tries again after 10 s, 30 s,
60 s and then every 5 minutes, and says so twice only: once when it starts waiting, once when it starts.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence

from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import StoreError

Sleep = Callable[[float], Awaitable[None]]

# Seconds between tries: quick at first (a database that is still starting), then every 5 minutes.
DELAYS_S: tuple[float, ...] = (10.0, 30.0, 60.0, 300.0)


def _code(exc: Exception) -> str:
    """Our own code for what failed: the store's code, or the error's class name (never its message)."""
    return exc.code.value if isinstance(exc, StoreError) else type(exc).__name__


async def when_ready[T](
    job: str,
    make: Callable[[], Awaitable[T]],
    *,
    sleep: Sleep = asyncio.sleep,
    delays: Sequence[float] = DELAYS_S,
) -> T:
    """What ``make`` makes, trying again after each failure until it works (or the task is cancelled).

    ``job`` is our own fixed name for the job ("mailbox reader"); it goes into the log and the console.
    One line when the first try fails, one when a try works; the tries in between are not logged.
    """
    log = get_logger("agentzaaheen.dashboard")
    attempt = 0
    while True:
        attempt += 1
        try:
            made = await make()
        except Exception as exc:  # noqa: BLE001  # the job must keep trying; cancelling still ends it
            delay = delays[min(attempt, len(delays)) - 1]
            if attempt == 1:
                code = _code(exc)
                say(log, "dashboard_job_waiting", job=job, code=code, delay_s=round(delay))
                print(f"dashboard: the {job} is waiting for the laptop database ({code}); it keeps trying.")
            await sleep(delay)
            continue
        say(log, "dashboard_job_started", job=job, attempt=attempt)
        if attempt > 1:
            print(f"dashboard: the {job} started: the laptop database answered (try {attempt}).")
        return made


__all__ = ["DELAYS_S", "Sleep", "when_ready"]
