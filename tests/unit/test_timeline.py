"""The timeline: its words, its routes, and the laptop job that records it (V1 review item 5).

Only changes are recorded, never every check: a site down or back up from the
uptime alerts, and a project's health moving to another colour. "Unknown" is
never recorded; the first minutes after a start compare nothing; the last
colour comes from what was kept, so a restart writes no change that did not
happen; a change that cannot be saved is tried again next time.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.views import Health, ModelList, ProjectDetail, ProjectSummary
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.notify import BACKEND, Alert
from agentzaaheen.core.policy import TimelineControl, health_change, site_change
from agentzaaheen.core.store import (
    BACKEND_CHANGED,
    HEALTH_CHANGED,
    SITE_DOWN,
    SITE_UP,
    Change,
    StoreError,
    StoreErrorCode,
    WorkspaceRow,
)
from tools.dashboard_summaries import MAX_WAITING, AlertLog
from tools.dashboard_timeline import LaptopTimeline

NOW = datetime(2026, 10, 25, 3, 0, tzinfo=UTC)  # 07:00 in Dubai
DAY = date(2026, 10, 25)
DUBAI = ZoneInfo("Asia/Dubai")
SHOP = WorkspaceRow(UUID("00000000-0000-4000-8000-0000000000e2"), "shop", "Shop")
CAFE = WorkspaceRow(UUID("00000000-0000-4000-8000-0000000000e3"), "cafe", "Cafe")


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


# ---------------------------------------------------------------- the words


def test_a_health_change_says_both_colours_in_the_dashboards_words() -> None:
    change = health_change(NOW, "ok", "alert")
    assert (change.kind, change.from_state, change.to_state) == (HEALTH_CHANGED, "ok", "alert")
    assert change.line == "Health went from All good to Urgent."
    first = health_change(NOW, None, "warn")
    assert (first.from_state, first.line) == (None, "Health first recorded: Needs a look.")
    odd = health_change(NOW, "purple", "ok")  # never written, but never trusted either
    assert (odd.from_state, odd.line) == (None, "Health first recorded: All good.")


def test_a_site_change_uses_the_alerts_own_template_words() -> None:
    down = site_change(
        NOW,
        down=True,
        title="Agent Zaaheen: Shop is down",
        message="api down (did not answer); 1 of 2 addresses down. Details on the dashboard.",
    )
    assert (down.kind, down.from_state, down.to_state) == (SITE_DOWN, "up", "down")
    assert down.line == "Shop is down: api down (did not answer); 1 of 2 addresses down."
    up = site_change(NOW, down=False, title="Agent Zaaheen: Shop is back up", message="")
    assert (up.kind, up.from_state, up.to_state, up.line) == (SITE_UP, "down", "up", "Shop is back up")
    long = site_change(NOW, down=True, title="T", message="x" * 500)
    assert len(long.line) == 400
    assert long.line.endswith("...")


# ---------------------------------------------------------------- the routes


class Kept:
    def __init__(self, *, down: bool = False) -> None:
        self.down = down
        self.asked: list[tuple[str, date]] = []

    def _check(self) -> None:
        if self.down:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    async def today(self) -> date:
        self._check()
        return DAY

    async def day(self, workspace: WorkspaceRow, day: date) -> Sequence[Change]:
        self._check()
        self.asked.append((workspace.slug, day))
        return [health_change(NOW, "ok", "warn")] if day == DAY else []

    async def board_day(self, day: date) -> Mapping[str, Sequence[Change]]:
        self._check()
        return {"zaaheen": [health_change(NOW, "ok", "warn")]} if day == DAY else {}


def client(kept: Kept | None) -> TestClient:
    return TestClient(create_app(SamplePortfolio(NOW), timeline=kept), base_url="http://127.0.0.1")


def test_without_a_database_the_timeline_says_not_connected() -> None:
    c = client(None)
    assert c.get("/api/activity").json() == {"connected": False, "day": None, "workspaces": {}}
    assert c.get("/api/workspaces/zaaheen/activity?day=2026-10-25").json() == {
        "connected": False, "day": "2026-10-25", "changes": [],
    }  # fmt: skip


def test_without_a_day_it_is_today_and_the_workspace_comes_from_the_address() -> None:
    kept = Kept()
    found = client(kept).get("/api/workspaces/eva/activity").json()
    assert kept.asked == [("eva", DAY)]
    assert found["day"] == "2026-10-25"
    assert found["changes"] == [
        {
            "at": "2026-10-25T03:00:00Z",
            "kind": "health.changed",
            "from_state": "ok",
            "to_state": "warn",
            "line": "Health went from All good to Needs a look.",
        }
    ]
    assert client(kept).get("/api/workspaces/eva/activity?day=2026-10-24").json()["changes"] == []
    assert client(kept).get("/api/workspaces/nope/activity").status_code == 404


def test_the_boards_day_lists_each_workspace_with_changes() -> None:
    c = client(Kept())
    assert list(c.get("/api/activity").json()["workspaces"]) == ["zaaheen"]
    assert c.get("/api/activity?day=2026-10-24").json() == {
        "connected": True, "day": "2026-10-24", "workspaces": {},
    }  # fmt: skip
    assert c.get("/api/activity?day=soon").status_code == 422


def test_a_database_that_is_down_is_said_in_words() -> None:
    c = client(Kept(down=True))
    for answer in (c.get("/api/activity"), c.get("/api/workspaces/zaaheen/activity?day=2026-10-25")):
        assert (answer.status_code, answer.json()) == (503, {"detail": "timeline.store_unavailable"})


# ---------------------------------------------------------------- the alerts waiting for the timeline


def test_alerts_wait_for_the_timeline_in_order_and_can_be_put_back() -> None:
    log = AlertLog(lambda: NOW)
    first, second = _alert("shop", down=True), _alert("shop", down=False)
    log.add([first])
    log.add([second])
    assert log.take_new() == [(NOW, first), (NOW, second)]
    assert log.take_new() == []
    log.add([second])
    log.put_back([(NOW, first)])
    assert log.take_new() == [(NOW, first), (NOW, second)]
    log.add([first] * (MAX_WAITING + 5))
    assert len(log.take_new()) == MAX_WAITING  # a database down for days cannot fill the memory


# ---------------------------------------------------------------- the laptop job


class Clock:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


class Colours:
    """A portfolio whose projects' colours a test sets."""

    def __init__(self, **health: Health) -> None:
        self.health = dict(health)

    def projects(self) -> tuple[ProjectSummary, ...]:
        return ()

    def project(self, project_id: str) -> ProjectDetail | None:
        if project_id not in self.health:
            return None
        summary = ProjectSummary(id=project_id, name=project_id, summary="", health=self.health[project_id],
                                 escalations=0, sample=False)  # fmt: skip
        return ProjectDetail(project=summary, cards=())

    def models(self) -> ModelList:
        return SamplePortfolio(NOW).models()


class Store:
    """A fake timeline store: what was recorded, and whether a save fails."""

    def __init__(self, kept: dict[str, list[Change]] | None = None) -> None:
        self.kept: dict[str, list[Change]] = kept or {}
        self.failing = False
        self.reads = 0

    async def record(self, workspace: WorkspaceRow, change: Change) -> None:
        if self.failing:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        self.kept.setdefault(workspace.slug, []).append(change)

    async def between(self, workspace: WorkspaceRow, start: datetime, end: datetime) -> list[Change]:
        return [c for c in self.kept.get(workspace.slug, []) if start <= c.at < end]

    async def last(self, workspace: WorkspaceRow, kind: str) -> Change | None:
        self.reads += 1
        if self.failing:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        found = [c for c in self.kept.get(workspace.slug, []) if c.kind == kind]
        return found[-1] if found else None


def job(
    store: Store, colours: Colours, clock: Clock, alerts: AlertLog | None = None, *, settle: int = 0
) -> LaptopTimeline:
    async def control() -> TimelineControl:
        return store  # type: ignore[return-value]  # the same calls, kept in memory

    async def zone() -> ZoneInfo:
        return DUBAI

    return LaptopTimeline(
        control=control,
        portfolio=colours,
        directory=WorkspaceDirectory((SHOP, CAFE)),
        clock=clock,
        zone=zone,
        alerts=alerts,
        settle=timedelta(minutes=settle),
    )


def _alert(project: str, *, down: bool) -> Alert:
    word = "down" if down else "back up"
    return Alert(project_id=project, down=down, title=f"Agent Zaaheen: Shop is {word}",
                 message="api answering again.", priority="high")  # fmt: skip


def test_only_changes_of_colour_are_recorded_and_unknown_never_is() -> None:
    store, colours, clock = Store(), Colours(shop=Health.OK, cafe=Health.UNKNOWN), Clock(NOW)
    timeline = job(store, colours, clock)
    assert run(timeline.tick()) == 1  # the first colour kept for the shop; the cafe is unknown
    assert run(timeline.tick()) == 0  # the same colour: nothing
    colours.health["shop"] = Health.ALERT
    clock.at = NOW + timedelta(minutes=1)
    assert run(timeline.tick()) == 1
    colours.health["shop"] = Health.UNKNOWN  # not read: never a change
    assert run(timeline.tick()) == 0
    lines = [c.line for c in store.kept["shop"]]
    assert lines == ["Health first recorded: All good.", "Health went from All good to Urgent."]
    assert "cafe" not in store.kept
    assert store.reads == 1  # the last colour is read from the store once, then remembered


def test_a_restart_compares_with_what_was_kept_and_waits_for_the_first_reads() -> None:
    kept = {"shop": [health_change(NOW - timedelta(days=1), "ok", "warn")]}
    store, colours, clock = Store(kept), Colours(shop=Health.OK), Clock(NOW)
    timeline = job(store, colours, clock, settle=5)
    assert run(timeline.tick()) == 0  # still reading the connected services for the first time
    clock.at = NOW + timedelta(minutes=5)
    colours.health["shop"] = Health.WARN  # the same as kept: no fake change after a restart
    assert run(timeline.tick()) == 0
    colours.health["shop"] = Health.OK
    assert run(timeline.tick()) == 1
    assert store.kept["shop"][-1].line == "Health went from Needs a look to All good."


def test_a_change_that_cannot_be_saved_is_tried_again() -> None:
    store, colours, clock, alerts = Store(), Colours(shop=Health.OK), Clock(NOW), AlertLog(lambda: NOW)
    timeline = job(store, colours, clock, alerts)
    alerts.add([_alert("shop", down=True), _alert("shop", down=False)])
    store.failing = True
    assert run(timeline.tick()) == 0
    store.failing = False
    assert run(timeline.tick()) == 3  # both alerts, in order, then the colour
    assert [c.kind for c in store.kept["shop"]] == [SITE_DOWN, SITE_UP, HEALTH_CHANGED]


def test_a_paused_backend_is_kept_as_its_own_kind_and_never_counted_as_a_site_down() -> None:
    store, alerts = Store(), AlertLog(lambda: NOW)
    paused = Alert("shop", True, "Agent Zaaheen: Shop's backend is paused",
                   "Supabase: first seen 25 Oct 03:00 UTC. Details on the dashboard.", "high",
                   kind=BACKEND, state="paused", was="fine")  # fmt: skip
    alerts.add([paused])
    assert run(job(store, Colours(), Clock(NOW), alerts).tick()) == 1
    (change,) = store.kept["shop"]
    assert (change.kind, change.from_state, change.to_state) == (BACKEND_CHANGED, "fine", "paused")
    assert change.line == "Shop's backend is paused: Supabase: first seen 25 Oct 03:00 UTC."
    counted = alerts.count("shop", NOW)
    assert (counted.opened, counted.closed) == (0, 0)


def test_alerts_for_a_project_that_is_not_an_active_workspace_are_left_out() -> None:
    store, alerts = Store(), AlertLog(lambda: NOW)
    timeline = job(store, Colours(), Clock(NOW), alerts)
    alerts.add([_alert("gone", down=True)])
    assert run(timeline.tick()) == 0
    assert store.kept == {}
    assert run(job(store, Colours(), Clock(NOW)).tick()) == 0  # no uptime watch: nothing to take


def test_a_day_runs_midnight_to_midnight_in_the_owners_zone() -> None:
    # 23:59 and 00:00 in Dubai
    at = [datetime(2026, 10, 24, 19, 59, tzinfo=UTC), datetime(2026, 10, 24, 20, 0, tzinfo=UTC)]
    store = Store({"shop": [health_change(t, "ok", "warn") for t in at]})
    timeline = job(store, Colours(), Clock(NOW))
    assert run(timeline.today()) == DAY
    assert [c.at for c in run(timeline.day(SHOP, DAY))] == [at[1]]
    assert [c.at for c in run(timeline.day(SHOP, DAY - timedelta(days=1)))] == [at[0]]
    assert {k: len(v) for k, v in run(timeline.board_day(DAY)).items()} == {"shop": 1}


def test_a_check_that_crashes_does_not_end_the_job() -> None:
    class Broken(Colours):
        def project(self, project_id: str) -> ProjectDetail | None:
            raise RuntimeError("boom")

    async def body() -> int:
        timeline = job(Store(), Broken(), Clock(NOW))
        timeline._check_every_s = 0.0  # check as fast as possible
        await timeline.start()
        await asyncio.sleep(0.05)
        await timeline.close()
        await timeline.close()  # closing twice is harmless
        return 1

    assert run(body()) == 1


@pytest.mark.parametrize("health", [Health.OK, Health.WARN, Health.ALERT])
def test_every_colour_has_words(health: Health) -> None:
    assert health_change(NOW, None, health.value).line.startswith("Health first recorded: ")
