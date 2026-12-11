"""Reading the timeline: what changed and when, one day at a time (V1 review item 5).

- ``GET /api/activity``: the Board's day, each active workspace's changes by its address.
- ``GET /api/workspaces/{slug}/activity``: one workspace's day (the door picks it).

Both take ``?day=YYYY-MM-DD``, the owner's date; without it, today. A day runs
from midnight to midnight in the time zone of the settings, like the daily
summaries. Every line was written by code from our own words when the change
was recorded (``core.policy.timeline``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Mapping, Sequence
from datetime import date
from typing import Protocol

from fastapi import FastAPI, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.store import Change, StoreError, WorkspaceRow


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ChangeOut(_View):
    """One change: when, its kind (``site.down``, ``site.up``, ``health.changed``), from and to, in words."""

    at: AwareDatetime
    kind: str = Field(max_length=60)
    from_state: str | None = Field(max_length=30)
    to_state: str = Field(max_length=30)
    line: str = Field(max_length=400)


class ActivityOut(_View):
    """One workspace's changes on ``day``, oldest first. ``connected``: changes are kept here (a database)."""

    connected: bool
    day: date | None
    changes: tuple[ChangeOut, ...]


class BoardActivityOut(_View):
    """Each active workspace's changes on ``day``, by its address; a workspace with none is left out."""

    connected: bool
    day: date | None
    workspaces: dict[str, tuple[ChangeOut, ...]]


class WorkspaceTimeline(Protocol):
    """What the timeline routes need (``LaptopTimeline`` in real use)."""

    async def today(self) -> date:
        """The owner's date now (in the time zone of the settings)."""
        ...

    async def day(self, workspace: WorkspaceRow, day: date) -> Sequence[Change]:
        """One workspace's changes on ``day``, oldest first."""
        ...

    async def board_day(self, day: date) -> Mapping[str, Sequence[Change]]:
        """Each active workspace's changes on ``day``, by its address (one with none is left out)."""
        ...


def change_out(change: Change) -> ChangeOut:
    """One kept change as shown."""
    return ChangeOut(
        at=change.at,
        kind=change.kind,
        from_state=change.from_state,
        to_state=change.to_state,
        line=change.line,
    )


def timeline_routes(app: FastAPI, timeline: WorkspaceTimeline | None) -> None:
    """The routes for the Board's day of changes and one workspace's."""

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="timeline.store_unavailable") from None

    @app.get("/api/activity")
    async def board_activity(day: date | None = None) -> BoardActivityOut:
        if timeline is None:
            return BoardActivityOut(connected=False, day=day, workspaces={})
        chosen = day if day is not None else await stored(timeline.today())
        found = await stored(timeline.board_day(chosen))
        return BoardActivityOut(
            connected=True,
            day=chosen,
            workspaces={slug: tuple(change_out(c) for c in changes) for slug, changes in found.items()},
        )

    @app.get("/api/workspaces/{slug}/activity")
    async def workspace_activity(workspace: InWorkspace, day: date | None = None) -> ActivityOut:
        if timeline is None:
            return ActivityOut(connected=False, day=day, changes=())
        chosen = day if day is not None else await stored(timeline.today())
        changes = await stored(timeline.day(workspace, chosen))
        return ActivityOut(connected=True, day=chosen, changes=tuple(change_out(c) for c in changes))
