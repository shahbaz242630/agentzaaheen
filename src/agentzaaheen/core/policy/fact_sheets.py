"""Keeping and handing out each project's fact sheet, one workspace at a time (31 Dec 2026).

A sheet is a read: code gathers what it may read already and saves it; nothing is switched on and
nothing spends. This is the door: the workspace comes from the server's own list (the job) or from the
task's own saved record (a run), never from a request body or an agent's words, and every sheet is
saved and read behind that workspace's wall.

A sheet's day starts at the owner's gathering time (05:00 unless the settings say otherwise), not at
midnight, like the daily summary it stands beside: 01:00 still belongs to the evening before.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from agentzaaheen.core.policy.email_drafts import EMAIL_THREAD
from agentzaaheen.core.store import Database, FactSheetRows, NewSheet, Records, SheetRow, WorkspaceRow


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

    async def save(self, workspace: WorkspaceRow, new: NewSheet) -> None:
        """Save a new sheet, in place of the one nobody was given yet."""
        await self._rows(workspace).put(new)

    async def use(
        self, workspace: WorkspaceRow, sheet_id: UUID, *, at: datetime, night: bool
    ) -> SheetRow | None:
        """Hand a sheet out; it never changes again. ``night``: to a night's agents."""
        return await self._rows(workspace).use(sheet_id, at=at, night=night)

    async def get(self, workspace: WorkspaceRow, sheet_id: UUID) -> SheetRow | None:
        """One of the workspace's sheets by its id."""
        return await self._rows(workspace).get(sheet_id)

    async def newest(self, workspace: WorkspaceRow) -> SheetRow | None:
        """The workspace's sheet made last."""
        return await self._rows(workspace).newest()

    async def last_night(self, workspace: WorkspaceRow) -> SheetRow | None:
        """The sheet the workspace's agents of a night were given last."""
        return await self._rows(workspace).last_night()

    async def forget(self, workspace: WorkspaceRow, now: datetime) -> int:
        """Delete the workspace's sheets that are too old to keep; how many."""
        return await self._rows(workspace).forget(now)

    async def proposals_waiting(self, workspace_id: UUID) -> int:
        """How many proposals of agents wait for a person, each one counted (email drafts apart)."""
        return await self._records(workspace_id).count_waiting(not_kind=EMAIL_THREAD)

    async def email_drafts_waiting(self, workspace_id: UUID) -> int:
        """How many email drafts of agents wait for a person: a count only."""
        return await self._records(workspace_id).count_proposed(EMAIL_THREAD)

    def _records(self, workspace_id: UUID) -> Records:
        return Records(self._db.scoped(self._tenant, workspace_id))
