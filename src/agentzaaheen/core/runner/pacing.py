"""How a service that is read often is read politely, and when, whatever the clock on the wall does.

:class:`Elapsed` is the time that has really passed: it never goes back. Reads and pauses are timed by it, so
a clock set back an hour never stops them for that hour (31 Dec 2026).

:class:`Pace` keeps what a service said about being asked too often ("too many requests", 429), **for each
endpoint of each project on its own**: the limits are counted that way (Supabase's docs, 31 Dec 2026), so one
endpoint's pause never stops another, and one project's good answer never ends another's pause. Each refusal
in a row makes the pause longer (:data:`SLOW_DOWN`), at least as long as the service asked for. Only a good
answer from that very endpoint ends the count: a timeout says nothing about it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime, timedelta

from agentzaaheen.core.sdk import JsonReader, SourceError, SourceErrorCode, get_logger, say

SLOW_DOWN = tuple(timedelta(minutes=m) for m in (1, 2, 4, 8, 15))
LONGEST_ASKED = timedelta(hours=1)  # the longest pause a service can ask for


class Elapsed:
    """Time that only goes forward, read from a clock that may be set."""

    def __init__(self, clock: Callable[[], datetime]) -> None:
        self._clock = clock
        self._last = clock()
        self._total = timedelta(0)

    def now(self) -> timedelta:
        """How long it has been since this was made."""
        at = self._clock()
        self._total += max(at - self._last, timedelta(0))
        self._last = at
        return self._total

    def slept(self, since: timedelta, seconds: float) -> None:
        """At least ``seconds`` passed since ``since``, whatever the clock says."""
        self._total = max(self.now(), since + timedelta(seconds=seconds))


class NotAskedError(SourceError):
    """Nothing was asked: the endpoint is in its pause. It is not a failed read."""


class Pace:
    """The pauses of one service's endpoints, by path (a path names its project)."""

    def __init__(self, source: str, elapsed: Elapsed) -> None:
        self._source = source
        self._elapsed = elapsed
        self._slowed: dict[str, tuple[int, timedelta]] = {}  # refusals in a row, and until when
        self._log = get_logger("agentzaaheen.pacing")

    def reader(self, http: JsonReader, project: str) -> JsonReader:
        """``http``, asking no endpoint that is in its pause. ``project`` is only for the log."""
        return _Paced(self, http, project)

    def check(self, path: str) -> None:
        """Raise :class:`NotAskedError` while ``path`` is in its pause."""
        _, until = self._slowed.get(path, (0, timedelta(0)))
        if self._elapsed.now() < until:
            raise NotAskedError(SourceErrorCode.RATE_LIMITED, "not asked: this endpoint is in its pause")

    def answered(self, path: str) -> None:
        """``path`` gave a good answer: its count starts again."""
        self._slowed.pop(path, None)

    def failed(self, path: str, project: str, exc: SourceError) -> None:
        """``path`` failed: only "too many requests" changes anything."""
        if exc.code is not SourceErrorCode.RATE_LIMITED:
            return
        times, _ = self._slowed.get(path, (0, timedelta(0)))
        asked = min(timedelta(seconds=exc.retry_after_s or 0), LONGEST_ASKED)
        gap = max(SLOW_DOWN[min(times, len(SLOW_DOWN) - 1)], asked)
        self._slowed[path] = (times + 1, self._elapsed.now() + gap)
        say(self._log, "connector_slowed", source=self._source, project=project,
            delay_s=int(gap.total_seconds()))  # fmt: skip


class _Paced:
    """A :class:`JsonReader` that keeps to its :class:`Pace`."""

    def __init__(self, pace: Pace, http: JsonReader, project: str) -> None:
        self._pace = pace
        self._http = http
        self._project = project

    async def get_json(self, path: str, params: Mapping[str, str]) -> dict[str, object]:
        """The JSON object at ``path``."""
        return await self._ask(path, lambda: self._http.get_json(path, params))

    async def get_json_list(self, path: str, params: Mapping[str, str]) -> list[object]:
        """The JSON array at ``path``."""
        return await self._ask(path, lambda: self._http.get_json_list(path, params))

    async def _ask[T](self, path: str, ask: Callable[[], Awaitable[T]]) -> T:
        self._pace.check(path)
        try:
            answer = await ask()
        except SourceError as exc:
            self._pace.failed(path, self._project, exc)
            raise
        self._pace.answered(path)
        return answer
