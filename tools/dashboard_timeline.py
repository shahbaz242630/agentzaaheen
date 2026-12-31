"""The timeline on this laptop: what changed and when, recorded as it happens (V1 review item 5).

Split from ``tools.dashboard``. While the dashboard runs, :class:`LaptopTimeline`
checks once a minute, whether or not anyone has the page open:

1. **Sites down and back up:** each phone alert the uptime watcher sent since
   the last check (``AlertLog.take_new``) becomes one change, at the time the
   alert went. The watcher already remembers across a restart whom it told
   (``uptime-alerted.json``), so a restart writes no second "down".
   A hosted backend that paused, broke or came back is taken the same way, as
   a change of its own kind (``backend.changed``), whether or not the phone
   could be told.
2. **Health:** each active workspace's colour, exactly as the dashboard shows
   it (the portfolio, which uses ``health_of``), is compared with the last one
   recorded; a different colour is one change. "Unknown" (nothing connected,
   or not read yet) is never recorded. The last colour comes from the
   timeline itself, so a restart compares with what was kept, not with
   nothing; and for the first minutes after a start (:data:`SETTLE`) health
   is not compared at all, while the connected services are read for the
   first time, so a half-read page never writes a change that did not happen.

A change that cannot be saved is tried again at the next check. The routes read
one day back, midnight to midnight in the owner's time zone (the settings').
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from agentzaaheen.core.api import Portfolio
from agentzaaheen.core.api.views import Health
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.notify import BACKEND, Alert
from agentzaaheen.core.policy import TimelineControl, backend_change, health_change, site_change
from agentzaaheen.core.scheduler import day_start, local_day
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import HEALTH_CHANGED, Change, StoreError, WorkspaceRow
from tools.dashboard_summaries import AlertLog

CHECK_EVERY_S = 60.0
SETTLE = timedelta(minutes=5)  # the first reads of every connected service finish within this

Clock = Callable[[], datetime]
Zone = Callable[[], Awaitable[ZoneInfo]]


def _change(at: datetime, alert: Alert) -> Change:
    """What an alert is kept as: a hosted backend has a kind of its own, it is no site."""
    if alert.kind == BACKEND:
        return backend_change(at, was=alert.was, now=alert.state, title=alert.title, message=alert.message)
    return site_change(at, down=alert.down, title=alert.title, message=alert.message)


class LaptopTimeline:
    """Records each workspace's changes once a minute; the dashboard's timeline routes read through it."""

    def __init__(  # noqa: PLR0913  # the store, what it watches, the clock and the zone
        self,
        *,
        control: Callable[[], Awaitable[TimelineControl]],
        portfolio: Portfolio,
        directory: WorkspaceDirectory,
        clock: Clock,
        zone: Zone,
        alerts: AlertLog | None = None,
        check_every_s: float = CHECK_EVERY_S,
        settle: timedelta = SETTLE,
    ) -> None:
        self._control = control
        self._portfolio = portfolio
        self._directory = directory
        self._clock = clock
        self._zone = zone
        self._alerts = alerts
        self._check_every_s = check_every_s
        self._settled_at = clock() + settle
        self._known: dict[str, str | None] = {}  # each workspace's last colour recorded (None: none yet)
        self._task: asyncio.Task[None] | None = None
        self._log = get_logger("agentzaaheen.timeline")

    # ---- what the routes read

    async def today(self) -> date:
        """The owner's date now, in the time zone of the settings."""
        return local_day(self._clock(), await self._zone())

    async def day(self, workspace: WorkspaceRow, day: date) -> Sequence[Change]:
        """The workspace's changes on ``day`` (the owner's midnight to midnight), oldest first."""
        zone = await self._zone()
        start, end = day_start(day, zone), day_start(day + timedelta(days=1), zone)
        return await (await self._control()).between(workspace, start, end)

    async def board_day(self, day: date) -> Mapping[str, Sequence[Change]]:
        """Each active workspace's changes on ``day``, by its address (one with none is left out)."""
        found: dict[str, Sequence[Change]] = {}
        for workspace in self._directory.all():
            changes = await self.day(workspace, day)
            if changes:
                found[workspace.slug] = changes
        return found

    # ---- the job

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
                say(self._log, "timeline_job_failed", kind=type(exc).__name__)
            await asyncio.sleep(self._check_every_s)

    async def tick(self) -> int:
        """One check: record the sites that went down or came back up, then any change of health."""
        control = await self._control()
        return await self._sites(control) + await self._health(control)

    async def _sites(self, control: TimelineControl) -> int:
        if self._alerts is None:
            return 0
        taken = self._alerts.take_new()
        workspaces = {workspace.slug: workspace for workspace in self._directory.all()}
        recorded = 0
        for index, (at, alert) in enumerate(taken):
            workspace = workspaces.get(alert.project_id)
            if workspace is None:  # not an active workspace here: nothing to keep it in
                continue
            change = _change(at, alert)
            try:
                await control.record(workspace, change)
            except StoreError as exc:
                say(self._log, "timeline_change_failed", workspace=workspace.slug, code=exc.code.value)
                self._alerts.put_back(taken[index:])  # in order, at the next check
                break
            recorded += 1
        return recorded

    async def _health(self, control: TimelineControl) -> int:
        if self._clock() < self._settled_at:
            return 0  # the connected services are still being read for the first time
        recorded = 0
        for workspace in self._directory.all():
            detail = self._portfolio.project(workspace.slug)
            if detail is None or detail.project.health is Health.UNKNOWN:
                continue
            now = detail.project.health.value
            try:
                if workspace.slug not in self._known:
                    last = await control.last(workspace, HEALTH_CHANGED)
                    self._known[workspace.slug] = None if last is None else last.to_state
                was = self._known[workspace.slug]
                if was == now:
                    continue
                await control.record(workspace, health_change(self._clock(), was, now))
            except StoreError as exc:
                say(self._log, "timeline_change_failed", workspace=workspace.slug, code=exc.code.value)
                continue
            self._known[workspace.slug] = now
            recorded += 1
        return recorded
