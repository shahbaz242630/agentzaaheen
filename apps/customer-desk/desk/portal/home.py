"""Home and Logs: every project together, as the owner sees them.

Each number comes from the same place as on the project's own pages. The live business tells its share
through ``live.home_items``; whatever it does not tell is left out, never guessed.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from desk.portal import live
from desk.portal.data import empty
from desk.portal.samples import clock_of, daily, logs, shown_on, story_of, views
from desk.portal.samples.story import Story
from desk.store import Tx
from desk.world import Mine, W, World

type Json = dict[str, Any]

STILL_EMPTY = ("archived", "standby", "github/repos")
LINES = 200


class LogFilters(BaseModel):
    """The Logs page's filters."""

    model_config = ConfigDict(extra="forbid")

    level: Literal["info", "warning", "error"] = "info"
    days: int = Field(default=1, ge=1, le=30)
    project: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9_.-]{0,63}$")
    trace: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")


class NewProject(BaseModel):
    """What the page sends to add a project."""

    model_config = ConfigDict(extra="forbid", str_max_length=200)

    name: str
    repo: str | None = None


class Nothing(BaseModel):
    """No words at all."""

    model_config = ConfigDict(extra="forbid")


class Everything:
    """All businesses one desk shows at one moment."""

    def __init__(self, tx: Tx, desk_id: str, now: datetime) -> None:
        self.now, self.clock = now, clock_of(tx, desk_id)
        row = tx.one("SELECT created_at FROM desks WHERE id = ?", desk_id)
        self.opened = now if row is None else datetime.fromisoformat(row["created_at"])
        self.stories: list[Story] = [story_of(tx, desk_id, slug, now) for slug in shown_on(tx, desk_id)]
        self.live = live.project(tx, desk_id, now)
        self.live_flags = [
            e for c in live.cards(tx, desk_id, now) for e in c["entries"] if e["tone"] in {"warn", "alert"}
        ]
        tells = getattr(live, "home_items", None)
        told = tells(tx, desk_id, now) if callable(tells) else None
        self.told: Json = told if isinstance(told, dict) else {}

    def share(self, name: str) -> list[Json]:
        """One list the live business tells, such as ``notifications``, ``activity`` or ``logs``."""
        found = self.told.get(name)
        return [one for one in found if isinstance(one, dict)] if isinstance(found, list) else []

    def live_line(self, day: date) -> Json | None:
        """Its line on Home. Its desk is new, so there is one for the newest day only."""
        if day != self.clock.summary_days(self.now)[0]:
            return None
        given = self.told.get("summary")
        if isinstance(given, dict) and {"day", "made_at", "health", "line"} == given.keys():
            return given
        line = daily.HEALTH_WORDS[self.live["health"]]
        if self.live_flags:
            line += f"; {views.plural(len(self.live_flags), 'thing to look at', 'things to look at')}"
        made = max(self.clock.made_at(day), self.opened)  # nothing was worked out before the desk was there
        return {
            "day": day.isoformat(), "made_at": made.isoformat(),
            "health": self.live["health"],
            "line": f"{line}.",
        }  # fmt: skip

    @property
    def days(self) -> list[date]:
        """The days there is something to tell of, the newest first. A desk without samples opened today."""
        found = self.clock.summary_days(self.now)
        return found if self.stories else found[:1]

    def lines(self, day: date) -> dict[str, Json]:
        """Each project's line for one day."""
        found = {told.about.id: daily.line(told, day) for told in self.stories}
        found[self.live["id"]] = self.live_line(day)
        return {slug: line for slug, line in found.items() if line is not None}

    def briefing(self, day: date) -> Json:
        """The message of one morning, from the same lines."""
        at, lines = self.clock.made_at(day), self.lines(day)
        told = [
            (t.about.name, lines[t.about.id], t.board_did(at - timedelta(days=1), at)) for t in self.stories
        ]  # fmt: skip
        if self.live["id"] in lines:
            told.insert(0, (self.live["name"], lines[self.live["id"]], (0, 0)))
        return daily.briefing(told, day, self.clock)


def _all(world: World, mine: str) -> Everything:
    with world.store.tx() as tx:
        return Everything(tx, mine, world.clock())


def register(app: FastAPI) -> None:
    """The routes of Home and Logs."""
    _summaries(app)

    @app.get("/api/notifications")
    async def notifications(mine: Mine, world: W) -> Json:
        every = _all(world, mine)
        items = [one for told in every.stories for one in views.notifications(told)]
        items += every.share("notifications")
        items.sort(key=lambda one: datetime.fromisoformat(one["finished_at"]), reverse=True)
        return {"connected": True, "items": items}

    @app.get("/api/activity")
    async def activity(mine: Mine, world: W, day: date | None = None) -> Json:
        every = _all(world, mine)
        chosen = day or every.clock.day(every.now)
        found = {told.about.id: daily.activity(told, chosen) for told in every.stories}
        if chosen == every.clock.day(every.now):
            found[every.live["id"]] = every.share("activity")
        changed = {slug: changes for slug, changes in found.items() if changes}
        return {"connected": True, "day": chosen.isoformat(), "workspaces": changed}

    @app.get("/api/logs")
    async def read_logs(asked: Annotated[LogFilters, Query()], mine: Mine, world: W) -> Json:
        every = _all(world, mine)
        found = [
            line
            for told in every.stories if asked.project in {None, told.about.id}
            for line in logs.lines(told)
        ]  # fmt: skip
        if asked.project in {None, every.live["id"]}:
            found += every.share("logs")
        if asked.project is None:
            found += logs.briefings(every.clock, every.now, every.days)
        midnight = every.clock.at(every.clock.day(every.now), "00:00")
        since = midnight - timedelta(days=asked.days - 1)
        return logs.page(found, level=asked.level, since=since, trace=asked.trace, limit=LINES)

    @app.post("/api/workspaces")
    async def add(body: NewProject, mine: Mine) -> None:
        del body, mine
        raise HTTPException(403, "demo.no_new_projects")

    def still_empty(name: str) -> None:
        @app.get(f"/api/{name}", name=name)
        async def read(mine: Mine) -> Any:  # noqa: ANN401  # JSON
            del mine
            return empty(name)

    for name in STILL_EMPTY:
        still_empty(name)


def _summaries(app: FastAPI) -> None:
    @app.get("/api/summaries")
    async def newest(mine: Mine, world: W) -> Json:
        every = _all(world, mine)
        return {"connected": True, "workspaces": every.lines(every.clock.summary_days(every.now)[0])}

    @app.get("/api/summaries/days")
    async def days(mine: Mine, world: W) -> Json:
        every = _all(world, mine)
        return daily.days(every.clock, every.now, every.days)

    @app.get("/api/summaries/day/{day}")
    async def on(day: date, mine: Mine, world: W) -> Json:
        return {"connected": True, "workspaces": _all(world, mine).lines(day)}

    @app.post("/api/summaries/make")
    async def make(body: Nothing, mine: Mine, world: W) -> Json:
        """The page's "make them now": they are always worked out afresh, so there is nothing to change."""
        del body
        every = _all(world, mine)
        day = every.clock.day(every.now)
        if day not in every.clock.summary_days(every.now):
            raise HTTPException(409, "demo.not_yet")
        return {"made": len(every.lines(day)), "failed": 0}

    @app.get("/api/briefings")
    async def briefings(mine: Mine, world: W) -> Json:
        every = _all(world, mine)
        shown = every.days[: daily.SHOWN]
        return {"connected": True, "briefings": [every.briefing(day) for day in shown]}

    @app.get("/api/briefings/days")
    async def briefing_days(mine: Mine, world: W) -> Json:
        every = _all(world, mine)
        return daily.days(every.clock, every.now, every.days)

    @app.get("/api/briefings/day/{day}")
    async def briefing_on(day: date, mine: Mine, world: W) -> Json:
        every = _all(world, mine)
        known = day in every.days
        return {"connected": True, "day": day.isoformat(), "briefing": every.briefing(day) if known else None}
