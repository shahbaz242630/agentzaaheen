"""Keeping each workspace's timeline: what changed and when (V1 review item 5).

The dashboard's background job (``tools.dashboard_timeline``) records a change
here when a site goes down or comes back up, when a hosted backend changes, and when a project's health moves
between "All good", "Needs a look" and "Urgent"; the dashboard reads one
workspace's day back. The workspace always comes from the server's own list
(the job) or the API door, never from a request body, and each change is kept
behind that workspace's wall.

Every line is written here, by code, from our own words: the health labels and
the uptime alert's fixed template (``core.notify.uptime``). Nothing a website,
log or person wrote ever reaches a line.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import (
    BACKEND_CHANGED,
    HEALTH_CHANGED,
    SITE_DOWN,
    SITE_UP,
    Change,
    Database,
    Timeline,
    WorkspaceRow,
)

# The words each health colour is shown with on the dashboard (``apps/dashboard`` ``HEALTH``).
HEALTH_WORDS: Mapping[str, str] = {"ok": "All good", "warn": "Needs a look", "alert": "Urgent"}
_ALERT_PREFIX = "Agent Zaaheen: "
_ALERT_TAIL = " Details on the dashboard."
MAX_LINE = 400


def health_change(at: datetime, was: str | None, now: str) -> Change:
    """A project's health moved from ``was`` (``None``: the first one recorded) to ``now``."""
    if was is None or was not in HEALTH_WORDS:  # none recorded yet
        return Change(at=at, kind=HEALTH_CHANGED, from_state=None, to_state=now,
                      line=f"Health first recorded: {HEALTH_WORDS[now]}.")  # fmt: skip
    line = f"Health went from {HEALTH_WORDS[was]} to {HEALTH_WORDS[now]}."
    return Change(at=at, kind=HEALTH_CHANGED, from_state=was, to_state=now, line=line)


def _alert_line(title: str, message: str) -> str:
    """The phone alert's fixed words as one line of the timeline."""
    title = title.removeprefix(_ALERT_PREFIX)
    title, message = title.removesuffix(_ALERT_TAIL), message.removesuffix(_ALERT_TAIL)
    line = f"{title}: {message}" if message else title
    if len(line) > MAX_LINE:
        line = line[: MAX_LINE - 3].rstrip() + "..."
    return line


def backend_change(at: datetime, *, was: str | None, now: str, message: str) -> Change:
    """A hosted backend paused, broke or came back: its own kind, never a site that is down.

    ``message`` is the phone alert's, which names the project and says what happened by itself.
    """
    return Change(at=at, kind=BACKEND_CHANGED, from_state=was, to_state=now, line=_alert_line(message, ""))


def site_change(at: datetime, *, down: bool, title: str, message: str) -> Change:
    """A site went down or came back up, in the words of the phone alert's fixed template."""
    return Change(
        at=at,
        kind=SITE_DOWN if down else SITE_UP,
        from_state="up" if down else "down",
        to_state="down" if down else "up",
        line=_alert_line(title, message),
    )


class TimelineControl:
    """Records and reads changes, one workspace's handle at a time."""

    def __init__(self, db: Database, tenant: UUID) -> None:
        self._db = db
        self._tenant = tenant
        self._log = get_logger("agentzaaheen.timeline")

    def _rows(self, workspace: WorkspaceRow) -> Timeline:
        # The workspace comes from the server's own list (the job) or the API door: this is its door.
        return Timeline(self._db.scoped(self._tenant, workspace.workspace_id))

    async def record(self, workspace: WorkspaceRow, change: Change) -> None:
        """Keep one change in the workspace's timeline, for good."""
        await self._rows(workspace).add(change)
        say(self._log, "timeline_change_recorded", workspace=workspace.slug, kind=change.kind)

    async def between(self, workspace: WorkspaceRow, start: datetime, end: datetime) -> list[Change]:
        """The workspace's changes from ``start`` up to ``end``, oldest first."""
        return await self._rows(workspace).between(start, end)

    async def last(self, workspace: WorkspaceRow, kind: str) -> Change | None:
        """The workspace's newest change of ``kind``, or ``None``."""
        return await self._rows(workspace).last(kind)
