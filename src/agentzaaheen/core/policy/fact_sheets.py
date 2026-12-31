"""Keeping and handing out each project's fact sheet, one workspace at a time (31 Dec 2026).

A sheet is a read: code gathers what it may read already and saves it; nothing is switched on and
nothing spends. This is the door: the workspace comes from the server's own list (the job) or from the
task's own saved record (a run), never from a request body or an agent's words, and every sheet is
saved and read behind that workspace's wall.

A sheet's day starts at the owner's gathering time (05:00 unless the settings say otherwise), not at
midnight, like the daily summary it stands beside: 01:00 still belongs to the evening before.

A **night** is the project's own: a row of scheduled starts, of agents and of chains, with less than
:data:`GAP` between one and the next (:func:`night_began`). So the agents of one evening share a sheet, a
chain that works on past midnight stays in it, and a run in the morning before gets its own.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from agentzaaheen.core.policy.email_drafts import EMAIL_THREAD
from agentzaaheen.core.store import (
    AgentChains,
    AgentSchedules,
    Database,
    FactSheetRows,
    NewSheet,
    Records,
    SheetRow,
    WorkspaceRow,
    WorkspaceRows,
)

GAP = timedelta(hours=4)  # scheduled starts closer than this belong to one night
_A_DAY = timedelta(days=1)
_LOOK_BACK = 9  # days: every weekday's schedule once, and the night before it
Start = tuple[time, int]  # a schedule: the local time and the weekdays (Monday 1 ... Sunday 64)


def sheet_day(now: datetime, zone: ZoneInfo, starts: time) -> date:
    """The day whose sheet is used at ``now``; each day starts at ``starts``, the owner's time."""
    if now.tzinfo is None:
        raise ValueError("the time must be timezone-aware")
    local = now.astimezone(zone)
    return local.date() if local.time() >= starts else local.date() - timedelta(days=1)


def night_began(now: datetime, zone: ZoneInfo, starts: Sequence[Start], day_starts: time) -> datetime | None:
    """When the night an agent works in at ``now`` began, by the project's schedules; ``None``: it has none.

    That is the first of the scheduled starts that lead up to ``now`` with no gap of :data:`GAP`. A schedule
    that goes round the clock has no such gap: then the sheet's own day counts (:func:`sheet_day`).
    """
    today = now.astimezone(zone).date()
    begun: list[datetime] = []
    for day in (today - timedelta(days=back) for back in range(_LOOK_BACK)):
        for at, days in starts:
            began = datetime.combine(day, at, zone).astimezone(UTC)
            if days & (1 << day.weekday()) and began <= now:
                begun.append(began)
    if not begun:
        return None
    begun.sort(reverse=True)
    first = begun[0]
    for earlier in begun[1:]:
        if first - earlier >= GAP:
            break
        first = earlier
        if begun[0] - first >= _A_DAY:
            return datetime.combine(sheet_day(now, zone, day_starts), day_starts, zone).astimezone(UTC)
    return first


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

    async def forget(self, workspace: WorkspaceRow, now: datetime, *, archived: bool = False) -> int:
        """Delete the workspace's sheets that are not kept any longer; how many."""
        return await self._rows(workspace).forget(now, archived=archived)

    async def starts(self, workspace: WorkspaceRow) -> list[Start]:
        """When the workspace's agents and chains start on their schedules; empty: none does."""
        scope = self._db.scoped(self._tenant, workspace.workspace_id)
        agents = [(one.schedule_time, one.schedule_days) for one in await AgentSchedules(scope).scheduled()]
        chains = [(one.schedule_time, one.schedule_days) for one in await AgentChains(scope).scheduled()]
        return [(at, days) for at, days in (*agents, *chains) if at is not None and days]

    async def archived(self) -> list[WorkspaceRow]:
        """The archived workspaces: nothing is made for them, and what they have is still cleaned up."""
        return await WorkspaceRows(self._db.scoped(self._tenant)).archived()

    async def proposals_waiting(self, workspace_id: UUID) -> int:
        """How many proposals of agents wait for a person, each one counted (email drafts apart)."""
        return await self._records(workspace_id).count_waiting(not_kind=EMAIL_THREAD)

    async def email_drafts_waiting(self, workspace_id: UUID) -> int:
        """How many email drafts of agents wait for a person: a count only."""
        return await self._records(workspace_id).count_proposed(EMAIL_THREAD)

    def _records(self, workspace_id: UUID) -> Records:
        return Records(self._db.scoped(self._tenant, workspace_id))
