"""Reading the daily summaries and the Board's briefings (F17 slice 6, ADR-039).

- ``GET /api/summaries``: the Board's cards, each workspace's newest summary in one line.
- ``GET /api/workspaces/{slug}/summaries``: one workspace's last 7 days in full (the door picks it).
- ``GET /api/briefings``: the Board's last 7 briefings, the exact words, and whether each was sent.
  What the Board decided by itself (ADR-051) is left out for anyone but owners and admins.
- ``POST /api/summaries/make``: make today's summaries again now (it reads and saves; nothing is sent).
- ``GET /api/summaries/days``, ``/api/workspaces/{slug}/summaries/days`` and ``/api/briefings/days``:
  every day that has one, newest first, and today (the owner's date), for the date picker (V1 review 4).
- ``GET /api/summaries/day/{day}``, ``/api/workspaces/{slug}/summaries/day/{day}`` and
  ``/api/briefings/day/{day}``: exactly that day; ``None`` (or no line) when none was made that day.

Every summary was written by code from facts Agent Zaaheen holds; a saved one that no
longer reads as a summary is shown as unreadable, never guessed.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any, Literal, Protocol

from fastapi import Depends, FastAPI, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from agentzaaheen.core.api.principal import current
from agentzaaheen.core.api.summary import DailySummary, first_line, for_everyone, read_summary
from agentzaaheen.core.api.views import Health
from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.policy import Channel, Operation, authorize
from agentzaaheen.core.store import BriefingRow, StoreError, SummaryRow, WorkspaceRow


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SummaryLine(_View):
    """A workspace's newest summary as its Board card shows it. ``line`` is ``None`` if unreadable."""

    day: date
    made_at: AwareDatetime
    health: Health
    line: str | None = Field(max_length=400)


class SummaryOut(_View):
    """One day of one workspace. ``summary`` is ``None`` if the saved facts no longer read as one."""

    day: date
    made_at: AwareDatetime
    line: str | None = Field(max_length=400)
    summary: DailySummary | None


class WorkspaceSummariesOut(_View):
    """A workspace's last days, newest first. ``connected``: summaries are kept here (a database)."""

    connected: bool
    days: tuple[SummaryOut, ...]


class BoardSummariesOut(_View):
    """Each workspace's newest summary line, by its address; a workspace with none is left out."""

    connected: bool
    workspaces: dict[str, SummaryLine]


class BriefingOut(_View):
    """One morning briefing: the exact words, and whether they reached the phone."""

    day: date
    made_at: AwareDatetime
    title: str
    message: str
    state: Literal["waiting", "sent", "not_sent"]
    sent_at: AwareDatetime | None
    reason: str | None


class BriefingsOut(_View):
    """The Board's last briefings, newest first."""

    connected: bool
    briefings: tuple[BriefingOut, ...]


class DaysOut(_View):
    """The days that have a summary (or briefing), newest first, and today: the owner's date now."""

    connected: bool
    today: date | None
    days: tuple[date, ...]


class SummaryDayOut(_View):
    """One workspace's chosen day; ``summary`` is ``None`` when none was made that day."""

    connected: bool
    day: date
    summary: SummaryOut | None


class BriefingDayOut(_View):
    """The Board's chosen day; ``briefing`` is ``None`` when none was made that day."""

    connected: bool
    day: date
    briefing: BriefingOut | None


class MadeOut(_View):
    """Today's summaries made again: how many were saved and how many could not be made."""

    made: int = Field(ge=0)
    failed: int = Field(ge=0)


class WorkspaceSummaries(Protocol):
    """What the summary routes need (``LaptopSummaries`` in real use)."""

    async def newest(self) -> Mapping[str, SummaryRow]:
        """Each active workspace's newest summary, by its address."""
        ...

    async def recent(self, workspace: WorkspaceRow) -> Sequence[SummaryRow]:
        """One workspace's last 7 days, newest first."""
        ...

    async def briefings(self) -> Sequence[BriefingRow]:
        """The Board's last 7 briefings, newest first."""
        ...

    async def make_now(self) -> tuple[int, int]:
        """Make today's summaries again; how many were saved and how many failed."""
        ...

    async def today(self) -> date:
        """The owner's date now (in the time zone of the settings)."""
        ...

    async def days(self, workspace: WorkspaceRow) -> Sequence[date]:
        """Every day the workspace has a summary for, newest first."""
        ...

    async def on_day(self, workspace: WorkspaceRow, day: date) -> SummaryRow | None:
        """The workspace's summary for ``day``, or ``None``."""
        ...

    async def board_days(self) -> Sequence[date]:
        """Every day any active workspace has a summary for, newest first."""
        ...

    async def board_on(self, day: date) -> Mapping[str, SummaryRow]:
        """Each active workspace's summary for ``day``, by its address (one with none is left out)."""
        ...

    async def briefing_days(self) -> Sequence[date]:
        """Every day the Board has a briefing for, newest first."""
        ...

    async def briefing_on(self, day: date) -> BriefingRow | None:
        """The Board's briefing for ``day``, or ``None``."""
        ...


def summary_out(row: SummaryRow) -> SummaryOut:
    """One saved day as shown."""
    summary = read_summary(row.facts)
    return SummaryOut(
        day=row.day,
        made_at=row.made_at,
        line=None if summary is None else first_line(summary),
        summary=summary,
    )


def _line(row: SummaryRow) -> SummaryLine:
    summary = read_summary(row.facts)
    if summary is None:
        return SummaryLine(day=row.day, made_at=row.made_at, health=Health.UNKNOWN, line=None)
    return SummaryLine(day=row.day, made_at=row.made_at, health=summary.health, line=first_line(summary))


def _reads_board_lines() -> bool:
    """Whether the person acting may read what the Board decided, in every project: an owner or admin."""
    asking = current()
    if asking is None:  # sign-in off: this computer's owner
        return True
    role, now = asking.tenant_role, datetime.now(UTC)  # None: a person of some workspaces only
    if role is None:
        return False
    return authorize(role, Operation.BOARD_OFF, Channel.DASHBOARD, step_up_at=None, now=now).allowed


def _briefing(row: BriefingRow) -> BriefingOut:
    """A saved briefing as the person acting may read it: the Board's lines for owners and admins only."""
    full = _reads_board_lines()
    return BriefingOut(
        day=row.day,
        made_at=row.made_at,
        title=row.title,
        message=row.message if full else for_everyone(row.message),
        state=row.state,
        sent_at=row.sent_at,
        reason=row.reason,
    )


def summary_routes(
    app: FastAPI, summaries: WorkspaceSummaries | None, refuse_foreign: Callable[..., Any]
) -> None:
    """The routes for the Board's summary lines, a workspace's days, the briefings, and "make now"."""

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="summaries.store_unavailable") from None

    @app.get("/api/summaries")
    async def board_summaries() -> BoardSummariesOut:
        if summaries is None:
            return BoardSummariesOut(connected=False, workspaces={})
        newest = await stored(summaries.newest())
        return BoardSummariesOut(connected=True, workspaces={s: _line(r) for s, r in newest.items()})

    @app.get("/api/workspaces/{slug}/summaries")
    async def workspace_summaries(workspace: InWorkspace) -> WorkspaceSummariesOut:
        if summaries is None:
            return WorkspaceSummariesOut(connected=False, days=())
        rows = await stored(summaries.recent(workspace))
        return WorkspaceSummariesOut(connected=True, days=tuple(summary_out(r) for r in rows))

    @app.get("/api/briefings")
    async def briefings() -> BriefingsOut:
        if summaries is None:
            return BriefingsOut(connected=False, briefings=())
        rows = await stored(summaries.briefings())
        return BriefingsOut(connected=True, briefings=tuple(_briefing(r) for r in rows))

    async def days_out(source: WorkspaceSummaries, found: Awaitable[Sequence[date]]) -> DaysOut:
        days = await stored(found)
        return DaysOut(connected=True, today=await stored(source.today()), days=tuple(days))

    @app.get("/api/summaries/days")
    async def board_days() -> DaysOut:
        if summaries is None:
            return DaysOut(connected=False, today=None, days=())
        return await days_out(summaries, summaries.board_days())

    @app.get("/api/summaries/day/{day}")
    async def board_day(day: date) -> BoardSummariesOut:
        if summaries is None:
            return BoardSummariesOut(connected=False, workspaces={})
        found = await stored(summaries.board_on(day))
        return BoardSummariesOut(connected=True, workspaces={s: _line(r) for s, r in found.items()})

    @app.get("/api/workspaces/{slug}/summaries/days")
    async def workspace_days(workspace: InWorkspace) -> DaysOut:
        if summaries is None:
            return DaysOut(connected=False, today=None, days=())
        return await days_out(summaries, summaries.days(workspace))

    @app.get("/api/workspaces/{slug}/summaries/day/{day}")
    async def workspace_day(workspace: InWorkspace, day: date) -> SummaryDayOut:
        if summaries is None:
            return SummaryDayOut(connected=False, day=day, summary=None)
        row = await stored(summaries.on_day(workspace, day))
        return SummaryDayOut(connected=True, day=day, summary=None if row is None else summary_out(row))

    @app.get("/api/briefings/days")
    async def briefing_days() -> DaysOut:
        if summaries is None:
            return DaysOut(connected=False, today=None, days=())
        return await days_out(summaries, summaries.briefing_days())

    @app.get("/api/briefings/day/{day}")
    async def briefing_day(day: date) -> BriefingDayOut:
        if summaries is None:
            return BriefingDayOut(connected=False, day=day, briefing=None)
        row = await stored(summaries.briefing_on(day))
        return BriefingDayOut(connected=True, day=day, briefing=None if row is None else _briefing(row))

    @app.post("/api/summaries/make", dependencies=[Depends(refuse_foreign)])
    async def make_now() -> MadeOut:
        if summaries is None:
            raise HTTPException(status_code=503, detail="summaries.not_connected")
        made, failed = await stored(summaries.make_now())
        return MadeOut(made=made, failed=failed)
