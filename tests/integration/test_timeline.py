"""The timeline and the chosen-day reads against a real Postgres (V1 review items 4 and 5).

The timeline: a change kept behind its workspace's wall, read back by day in
order, the newest of a kind found, never written into another workspace or an
archived one, never changed or deleted by the app. The laptop job end to end:
a colour recorded once, a restart that finds the same colour writes nothing.
The date picker: exactly one day's summary or briefing (or none), and every
day that has one, newest first, each behind the same walls as before.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from agentzaaheen.core.api.views import Health, ModelList, ProjectDetail, ProjectSummary
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.policy import (
    SummaryControl,
    TimelineControl,
    backend_change,
    health_change,
    site_change,
)
from agentzaaheen.core.store import (
    BACKEND_CHANGED,
    HEALTH_CHANGED,
    SITE_DOWN,
    Briefings,
    DailySummaries,
    StateChange,
    StoreError,
    Timeline,
    WorkspaceLifecycle,
    WorkspaceRow,
)
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tools.dashboard_timeline import LaptopTimeline

TENANT = UUID("00000000-0000-4000-8000-0000000000f1")
SHOP_ID = UUID("00000000-0000-4000-8000-0000000000f2")
CAFE_ID = UUID("00000000-0000-4000-8000-0000000000f3")
OTHER_TENANT = UUID("00000000-0000-4000-8000-0000000000f4")
SHOP = WorkspaceRow(SHOP_ID, "shop", "Shop")
CAFE = WorkspaceRow(CAFE_ID, "cafe", "Cafe")
DUBAI = ZoneInfo("Asia/Dubai")
DAY = date(2026, 10, 25)
NOW = datetime(2026, 10, 25, 3, 0, tzinfo=UTC)
OWNER = "user:0f0f0f0f-0000-4000-8000-000000000001"


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, SHOP_ID, CAFE_ID))


# ---------------------------------------------------------------- the timeline store


def test_changes_are_kept_in_order_read_by_time_and_the_newest_of_a_kind_found(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = Timeline(db.scoped(TENANT, SHOP_ID))
            first = health_change(NOW, None, "ok")
            down = site_change(NOW + timedelta(minutes=5), down=True, title="Shop is down", message="")
            later = health_change(NOW + timedelta(minutes=5), "ok", "alert")  # the same moment: kept order
            paused = backend_change(
                NOW, was="fine", now="paused", title="Shop's backend is paused", message=""
            )
            unknown = backend_change(
                NOW, was=None, now="unread", title="Shop's backend cannot be read", message=""
            )
            for change in (paused, unknown, first, down, later):
                await shop.add(change)
            assert await shop.between(NOW, NOW + timedelta(hours=1)) == [
                paused, unknown, first, down, later,
            ]  # fmt: skip
            assert await shop.last(BACKEND_CHANGED) == unknown
            assert await shop.between(NOW + timedelta(minutes=1), NOW + timedelta(minutes=5)) == []
            assert await shop.last(HEALTH_CHANGED) == later
            assert await shop.last(SITE_DOWN) == down
            assert await shop.last("agent.work_done") is None
            # The wall: the cafe sees none of the shop's changes.
            cafe = Timeline(db.scoped(TENANT, CAFE_ID))
            assert await cafe.between(NOW, NOW + timedelta(hours=1)) == []
            assert await cafe.last(HEALTH_CHANGED) is None
            with pytest.raises(StoreError):
                Timeline(db.scoped(TENANT))  # a tenant-only handle cannot read a workspace's timeline

    run(body())


def test_a_change_cannot_go_into_another_workspace_nor_be_changed_or_deleted(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await Timeline(db.scoped(TENANT, SHOP_ID)).add(health_change(NOW, None, "ok"))
        conn = await connect_as(test_db.app_url, TENANT, SHOP_ID)
        try:
            with pytest.raises(Exception, match="row-level security"):
                await conn.execute(
                    "INSERT INTO agentzaaheen.timeline (tenant_id, project_id, at, kind, to_state, line)"
                    " VALUES ($1, $2, $3, 'health.changed', 'ok', 'x')",
                    TENANT, CAFE_ID, NOW,
                )  # fmt: skip
            with pytest.raises(Exception, match="permission denied"):
                await conn.execute("UPDATE agentzaaheen.timeline SET line = 'changed'")
            with pytest.raises(Exception, match="permission denied"):
                await conn.execute("DELETE FROM agentzaaheen.timeline")
            with pytest.raises(Exception, match="check constraint"):
                await conn.execute(
                    "INSERT INTO agentzaaheen.timeline (tenant_id, project_id, at, kind, to_state, line)"
                    " VALUES ($1, $2, $3, 'Not A Kind', 'ok', 'x')",
                    TENANT, SHOP_ID, NOW,
                )  # fmt: skip
        finally:
            await conn.close()
        other = await connect_as(test_db.app_url, OTHER_TENANT, SHOP_ID)
        try:  # another tenant naming the same workspace sees nothing
            assert await other.fetchval("SELECT count(*) FROM agentzaaheen.timeline") == 0
        finally:
            await other.close()

    run(body())


def test_nothing_new_lands_in_an_archived_workspace(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await WorkspaceLifecycle(db.scoped(TENANT, CAFE_ID)).archive(StateChange(OWNER, NOW, NOW))
            with pytest.raises(StoreError):
                await Timeline(db.scoped(TENANT, CAFE_ID)).add(health_change(NOW, None, "ok"))

    run(body())


# ---------------------------------------------------------------- the laptop job, end to end


class Colours:
    def __init__(self, health: Health) -> None:
        self.health = health

    def projects(self) -> tuple[ProjectSummary, ...]:
        return ()

    def project(self, project_id: str) -> ProjectDetail | None:
        summary = ProjectSummary(id=project_id, name=project_id, summary="", health=self.health,
                                 escalations=0, sample=False)  # fmt: skip
        return ProjectDetail(project=summary, cards=())

    def models(self) -> ModelList:
        raise NotImplementedError


def test_a_restart_that_finds_the_same_colour_writes_nothing(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            control = TimelineControl(db, TENANT)

            async def opened() -> TimelineControl:
                return control

            async def zone() -> ZoneInfo:
                return DUBAI

            def started(colours: Colours) -> LaptopTimeline:
                return LaptopTimeline(
                    control=opened, portfolio=colours, directory=WorkspaceDirectory((SHOP,)),
                    clock=lambda: NOW, zone=zone, settle=timedelta(0),
                )  # fmt: skip

            colours = Colours(Health.WARN)
            assert await started(colours).tick() == 1
            assert await started(colours).tick() == 0  # the dashboard started again: nothing new
            colours.health = Health.OK
            assert await started(colours).tick() == 1
            changes = await started(colours).day(SHOP, DAY)
            assert [c.line for c in changes] == [
                "Health first recorded: Needs a look.",
                "Health went from Needs a look to All good.",
            ]
            assert await started(colours).board_day(DAY) == {"shop": changes}

    run(body())


# ---------------------------------------------------------------- the date picker's reads


def test_one_day_is_read_exactly_and_the_days_come_newest_first(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            shop = DailySummaries(db.scoped(TENANT, SHOP_ID))
            for back in (0, 1, 3):  # a gap two days back
                await shop.put(DAY - timedelta(days=back), {"n": back}, made_at=NOW - timedelta(days=back))
            assert await shop.days() == [DAY, DAY - timedelta(days=1), DAY - timedelta(days=3)]
            found = await shop.on(DAY - timedelta(days=3))
            assert found is not None
            assert found.facts == {"n": 3}
            assert await shop.on(DAY - timedelta(days=2)) is None  # no summary was made that day
            assert await DailySummaries(db.scoped(TENANT, CAFE_ID)).days() == []  # the wall
            assert await DailySummaries(db.scoped(TENANT, CAFE_ID)).on(DAY) is None

            briefings = Briefings(db.scoped(TENANT))
            assert await briefings.open(DAY, title="Briefing", message="One.", made_at=NOW)
            earlier = DAY - timedelta(days=4)
            assert await briefings.open(earlier, title="Briefing", message="Two.", made_at=NOW)
            assert await briefings.days() == [DAY, DAY - timedelta(days=4)]
            row = await briefings.on(DAY - timedelta(days=4))
            assert row is not None
            assert row.message == "Two."
            assert await briefings.on(DAY - timedelta(days=1)) is None
            assert await Briefings(db.scoped(OTHER_TENANT)).days() == []  # the tenant wall

            control = SummaryControl(db, TENANT, lambda: NOW)
            assert await control.days(SHOP) == await shop.days()
            assert await control.on(SHOP, DAY) == await shop.on(DAY)
            assert await control.briefing_days() == [DAY, DAY - timedelta(days=4)]
            assert await control.briefing_on(DAY) == await briefings.on(DAY)

    run(body())
