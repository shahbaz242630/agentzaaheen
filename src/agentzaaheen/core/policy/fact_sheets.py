"""Keeping and handing out each project's fact sheet, one workspace at a time (31 Dec 2026).

A sheet is a read: code gathers what it may read already and saves it; nothing is switched on and
nothing spends. This is the door: the workspace comes from the server's own list (the job) or from the
task's own saved record (a run), never from a request body or an agent's words, and every sheet is
saved and read behind that workspace's wall.

A sheet's day starts at the owner's gathering time (05:00 unless the settings say otherwise), not at
midnight: agents that start at 20:00 and at 01:00 work the same night and must read the same sheet.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from agentzaaheen.core.store import Database, FactSheetRows, SheetRow, WorkspaceRow


def sheet_day(now: datetime, zone: ZoneInfo, starts: time) -> date:
    """The day whose sheet is used at ``now``; each day starts at ``starts``, the owner's time."""
    if now.tzinfo is None:
        raise ValueError("the time must be timezone-aware")
    local = now.astimezone(zone)
    return local.date() if local.time() >= starts else local.date() - timedelta(days=1)


class FactSheetControl:
    """Saves and reads fact sheets, each through its own workspace's handle."""

    def __init__(self, db: Database, tenant: UUID) -> None:
        self._db = db
        self._tenant = tenant

    def _rows(self, workspace: WorkspaceRow) -> FactSheetRows:
        # The workspace comes from the server's own list, or a task's saved record: this is its door.
        return FactSheetRows(self._db.scoped(self._tenant, workspace.workspace_id))

    async def save(
        self,
        workspace: WorkspaceRow,
        day: date,
        sheet: dict[str, Any],
        checkpoint: dict[str, Any] | None,
        *,
        made_at: datetime,
    ) -> bool:
        """Save the day's sheet; ``False`` if it was used already, so it stays as it is."""
        return await self._rows(workspace).put(day, sheet, checkpoint, made_at=made_at)

    async def use(self, workspace: WorkspaceRow, day: date, *, at: datetime) -> SheetRow | None:
        """The day's sheet for a reader; it never changes again."""
        return await self._rows(workspace).use(day, at=at)

    async def on(self, workspace: WorkspaceRow, day: date) -> SheetRow | None:
        """The day's sheet, only looked at."""
        return await self._rows(workspace).on(day)

    async def checked_before(self, workspace: WorkspaceRow, day: date) -> SheetRow | None:
        """The newest earlier sheet made when the code could be read."""
        return await self._rows(workspace).checked_before(day)

    async def days(self, workspace: WorkspaceRow) -> list[date]:
        """Every day the workspace has a sheet for, newest first."""
        return await self._rows(workspace).days()

    async def forget(self, workspace: WorkspaceRow, today: date) -> int:
        """Delete the workspace's sheets that are too old to keep; how many."""
        return await self._rows(workspace).forget(today)
