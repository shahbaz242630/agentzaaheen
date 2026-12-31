"""Fact sheets against a real Postgres: their walls, their one version a day, how long they are kept.

Four made-up projects through the same job as in ``tests/unit/test_dashboard_fact_sheets.py``.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

import pytest

from agentzaaheen.core.policy.fact_sheets import FactSheetControl
from agentzaaheen.core.sdk.fact_sheet import FactSheet, FactState
from agentzaaheen.core.store import FactSheetRows, StoreError, StoreErrorCode
from tests.fixtures.fact_projects import (
    BAKERY,
    DAY,
    EVERYONE,
    GARDEN,
    HARBOUR,
    LIBRARY,
    MORNING,
    NIGHT,
    World,
)
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run

TENANT = UUID("00000000-0000-4000-8000-0000000000e1")
STRANGER = UUID("00000000-0000-4000-8000-0000000000e2")
SHEET, OTHER = {"one": 1}, {"two": 2}


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, *(w.workspace_id for w in EVERYONE)))
    run(add_workspaces(test_db.app_url, STRANGER, GARDEN.workspace_id))


def test_one_sheet_a_day_made_again_until_it_is_used(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            rows = FactSheetRows(db.scoped(TENANT, GARDEN.workspace_id))
            assert await rows.on(DAY) is None
            assert await rows.use(DAY, at=MORNING) is None
            assert await rows.put(DAY, SHEET, None, made_at=MORNING)
            assert await rows.put(DAY, OTHER, SHEET, made_at=MORNING + timedelta(hours=1))
            used = await rows.use(DAY, at=NIGHT)
            assert used is not None
            assert (used.sheet, used.checkpoint, used.used_at) == (OTHER, SHEET, NIGHT)
            assert not await rows.put(DAY, SHEET, None, made_at=NIGHT + timedelta(hours=1))
            again = await rows.use(DAY, at=NIGHT + timedelta(hours=2))
            assert again == used
            assert await rows.days() == [DAY]

    run(body())


def test_the_database_itself_keeps_a_used_sheet_as_it_is(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            scope = db.scoped(TENANT, GARDEN.workspace_id)
            await FactSheetRows(scope).put(DAY, SHEET, None, made_at=MORNING)
            await FactSheetRows(scope).use(DAY, at=NIGHT)
            async with scope.connection() as conn:
                await conn.execute("UPDATE agentzaaheen.fact_sheets SET sheet = '{}'::jsonb")

    with pytest.raises(StoreError) as caught:
        run(body())
    assert caught.value.code is StoreErrorCode.REJECTED


def test_no_project_sees_or_writes_anothers_sheet(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            control = FactSheetControl(db, TENANT)
            await control.save(GARDEN, DAY, SHEET, SHEET, made_at=MORNING)
            for other in (LIBRARY, HARBOUR, BAKERY):
                assert await control.on(other, DAY) is None
                assert await control.use(other, DAY, at=NIGHT) is None
                assert await control.days(other) == []
                assert await control.checked_before(other, DAY + timedelta(days=1)) is None
                assert await control.forget(other, DAY + timedelta(days=500)) == 0
            assert await FactSheetControl(db, STRANGER).on(GARDEN, DAY) is None  # same id, another tenant
            kept = await control.on(GARDEN, DAY)
            assert kept is not None
            assert kept.used_at is None  # nobody else's "use" touched it
        # Past our own code: a query with no filter at all, from next door.
        conn = await connect_as(test_db.app_url, TENANT, BAKERY.workspace_id)
        try:
            assert await conn.fetchval("SELECT count(*) FROM agentzaaheen.fact_sheets") == 0
            assert await conn.execute("DELETE FROM agentzaaheen.fact_sheets") == "DELETE 0"
        finally:
            await conn.close()

    run(body())


def test_the_newest_good_check_is_found_and_kept_however_old(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            rows = FactSheetRows(db.scoped(TENANT, GARDEN.workspace_id))
            for back, checkpoint in ((200, SHEET), (150, SHEET), (100, None), (95, None), (10, None)):
                day = DAY - timedelta(days=back)
                await rows.put(day, SHEET, checkpoint, made_at=MORNING - timedelta(days=back))
            found = await rows.checked_before(DAY)
            assert found is not None
            assert found.day == DAY - timedelta(days=150)
            assert await rows.checked_before(DAY - timedelta(days=200)) is None
            assert await rows.forget(DAY) == 3
            assert await rows.days() == [DAY - timedelta(days=10), DAY - timedelta(days=150)]
            await rows.put(DAY, SHEET, SHEET, made_at=MORNING)
            assert await rows.forget(DAY) == 1  # a newer good check: the old one may go
            assert await rows.forget(DAY) == 0

    run(body())


def test_the_job_over_four_projects_a_restart_and_a_missed_day(test_db: ScratchDb) -> None:
    async def body() -> None:
        world = World()
        async with open_db(test_db.app_url) as db:
            control = FactSheetControl(db, TENANT)
            assert await world.job(control).tick() == len(EVERYONE)
            world.asked.clear()
            assert await world.job(control).tick() == 0  # a restart: the database knows what was made
            assert world.asked == []
            garden = world.github["garden"]
            garden.merge(1, {"docs/faq.md": "# FAQ"}, "Only in the garden")
            garden.used_up()
            world.clock.later(days=1)
            await world.job(control).tick()
            garden.heal()
            world.clock.later(days=1)
            job = world.job(control)
            await job.tick()
            sheets: dict[str, FactSheet] = {}
            for workspace in EVERYONE:
                sheet = await job.for_run(workspace)
                assert sheet is not None
                assert sheet.project == workspace.slug
                sheets[workspace.slug] = sheet
            assert sheets["garden"].get("changes.pull.1") is not None
            for other in ("library", "harbour", "bakery"):
                assert "Only in the garden" not in sheets[other].model_dump_json()
            main = sheets["bakery"].get("changes.main")
            assert main is not None
            assert (main.state, main.says[:15]) == (FactState.KNOWN, "Nothing changed")
            row = await control.on(GARDEN, DAY + timedelta(days=2))
            assert row is not None
            assert row.used_at is not None

    run(body())
