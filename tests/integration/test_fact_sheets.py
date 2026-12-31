"""Fact sheets against a real Postgres: their walls, their one version a day, how long they are kept.

Four made-up projects through the same job as in ``tests/unit/test_dashboard_fact_sheets.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.policy.email_drafts import EMAIL_THREAD
from agentzaaheen.core.policy.fact_sheets import FactSheetControl
from agentzaaheen.core.sdk.fact_sheet import FactSheet, FactState
from agentzaaheen.core.store import FactSheetRows, NewSheet, Records, StoreError, StoreErrorCode
from tests.fixtures.fact_projects import (
    BAKERY,
    EVERYONE,
    GARDEN,
    HARBOUR,
    LIBRARY,
    MORNING,
    NIGHT,
    World,
)
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_store_records import action, run_record

TENANT = UUID("00000000-0000-4000-8000-0000000000e1")
STRANGER = UUID("00000000-0000-4000-8000-0000000000e2")
SHEET, OTHER = {"one": 1}, {"two": 2}
TODAY = datetime.now(UTC)  # the database itself judges how old a used sheet is


def new(at: datetime = MORNING, **more: Any) -> NewSheet:
    fields: dict[str, Any] = {"day": at.date(), "sheet": SHEET, "base": None, "checkpoint": None}
    return NewSheet(sheet_id=uuid4(), made_at=at, **(fields | more))


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, *(w.workspace_id for w in EVERYONE)))
    run(add_workspaces(test_db.app_url, STRANGER, GARDEN.workspace_id))


def test_an_unused_sheet_is_replaced_and_a_used_one_stays(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            rows = FactSheetRows(db.scoped(TENANT, GARDEN.workspace_id))
            assert await rows.newest() is None
            assert await rows.use(uuid4(), at=MORNING, night=True) is None
            first, second = (
                new(),
                new(MORNING + timedelta(hours=1), sheet=OTHER, base=SHEET, checkpoint=OTHER),
            )
            await rows.put(first)
            await rows.put(second)
            assert await rows.get(first.sheet_id) is None
            asked = await rows.use(second.sheet_id, at=NIGHT, night=False)
            assert asked is not None
            assert (asked.sheet, asked.base, asked.checkpoint) == (OTHER, SHEET, OTHER)
            assert (asked.used_at, asked.night_at) == (NIGHT, None)
            assert await rows.last_night() is None
            again = await rows.use(second.sheet_id, at=NIGHT + timedelta(hours=1), night=False)
            assert again == asked
            night = await rows.use(second.sheet_id, at=NIGHT + timedelta(hours=2), night=True)
            assert night is not None
            assert (night.used_at, night.night_at) == (NIGHT, NIGHT + timedelta(hours=2))
            assert await rows.use(second.sheet_id, at=NIGHT + timedelta(hours=3), night=True) == night
            third = new(NIGHT + timedelta(hours=4))
            await rows.put(third)  # beside the used one, never in its place
            assert await rows.get(second.sheet_id) == night == await rows.last_night()
            newest = await rows.newest()
            assert newest is not None
            assert newest.sheet_id == third.sheet_id

    run(body())


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE agentzaaheen.fact_sheets SET sheet = '{}'::jsonb",
        "UPDATE agentzaaheen.fact_sheets SET used_at = NULL",
        "UPDATE agentzaaheen.fact_sheets SET night_at = NULL",
        "UPDATE agentzaaheen.fact_sheets SET night_at = now() + interval '1 day'",
        "DELETE FROM agentzaaheen.fact_sheets",
    ],
)
def test_the_database_itself_refuses_to_change_or_delete_a_used_sheet(test_db: ScratchDb, sql: str) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            scope = db.scoped(TENANT, GARDEN.workspace_id)
            made = new(TODAY - timedelta(days=89))
            await FactSheetRows(scope).put(made)
            await FactSheetRows(scope).use(made.sheet_id, at=made.made_at, night=True)
            async with scope.connection() as conn:
                await conn.execute(sql)

    with pytest.raises(StoreError) as caught:
        run(body())
    assert caught.value.code is StoreErrorCode.REJECTED


def test_no_project_sees_or_writes_anothers_sheet(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            control, mine = FactSheetControl(db, TENANT), new()
            await control.save(GARDEN, mine)
            for other in (LIBRARY, HARBOUR, BAKERY):
                assert await control.get(other, mine.sheet_id) is None
                assert await control.use(other, mine.sheet_id, at=NIGHT, night=True) is None
                assert await control.newest(other) is None
                assert await control.last_night(other) is None
                assert await control.forget(other, NIGHT + timedelta(days=500)) == 0
            stranger = FactSheetControl(db, STRANGER)
            assert await stranger.get(GARDEN, mine.sheet_id) is None  # same project id, another tenant
            kept = await control.get(GARDEN, mine.sheet_id)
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


def test_old_sheets_go_but_never_the_last_a_night_was_given(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            rows = FactSheetRows(db.scoped(TENANT, GARDEN.workspace_id))
            made = {back: new(TODAY - timedelta(days=back)) for back in (200, 150, 120, 80)}
            for back, one in made.items():
                await rows.put(one)
                await rows.use(one.sheet_id, at=one.made_at, night=back in {200, 150})
            assert await rows.forget(TODAY) == 2  # 200 and 120
            assert await rows.get(made[150].sheet_id) is not None  # the last a night was given
            assert await rows.get(made[80].sheet_id) is not None
            assert await rows.forget(TODAY + timedelta(days=400)) == 0  # a wrong clock deletes nothing early

    run(body())


def test_only_the_newest_few_that_people_asked_for_are_kept_of_a_day(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            rows = FactSheetRows(db.scoped(TENANT, GARDEN.workspace_id))
            old = (TODAY - timedelta(days=3)).replace(hour=1)
            for start, days in ((old, "past"), (TODAY - timedelta(hours=6), "today")):
                asked = [new(start + timedelta(minutes=n), day=start.date()) for n in range(5)]
                for place, one in enumerate(asked):
                    await rows.put(one)
                    await rows.use(one.sheet_id, at=one.made_at, night=place == 0)
                if days == "past":
                    past = asked
            assert await rows.forget(TODAY) == 1  # of the past day's four; its night's is not one of them
            left = [one.sheet_id for one in past if await rows.get(one.sheet_id) is not None]
            assert left == [past[0].sheet_id, *(one.sheet_id for one in past[2:])]
            assert await rows.forget(TODAY) == 0
            assert await rows.forget(TODAY + timedelta(days=400)) == 0  # a wrong clock deletes nothing early

    run(body())


def test_the_database_refuses_to_delete_one_of_the_newest_few(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            scope = db.scoped(TENANT, GARDEN.workspace_id)
            for n in range(3):
                one = new(TODAY - timedelta(days=3, minutes=n))
                await FactSheetRows(scope).put(one)
                await FactSheetRows(scope).use(one.sheet_id, at=one.made_at, night=False)
            async with scope.connection() as conn:
                await conn.execute("DELETE FROM agentzaaheen.fact_sheets")

    with pytest.raises(StoreError) as caught:
        run(body())
    assert caught.value.code is StoreErrorCode.REJECTED


def test_an_archived_project_keeps_nothing_older_than_90_days(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            control = FactSheetControl(db, TENANT)
            old, unused = new(TODAY - timedelta(days=100)), new(TODAY - timedelta(days=95))
            await control.save(GARDEN, old)
            await control.use(GARDEN, old.sheet_id, at=old.made_at, night=True)
            await control.save(GARDEN, unused)
            assert await control.archived() == []
            conn = await connect_as(test_db.app_url, TENANT, GARDEN.workspace_id)
            try:
                await conn.execute(
                    "UPDATE agentzaaheen.workspaces SET state = 'archived', step_up_at = now(),"
                    " state_changed_by = 'user:chairman', state_changed_at = now() WHERE workspace_id = $1",
                    GARDEN.workspace_id,
                )
            finally:
                await conn.close()
            (gone,) = await control.archived()
            assert gone.workspace_id == GARDEN.workspace_id
            assert await control.forget(gone, TODAY, archived=True) == 2
            assert await control.newest(gone) is None

    run(body())


def test_every_waiting_proposal_is_counted_and_email_drafts_apart(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            records, control = Records(db.scoped(TENANT, GARDEN.workspace_id)), FactSheetControl(db, TENANT)
            parent = run_record(tenant_id=TENANT, project_id=GARDEN.workspace_id)
            await records.add_run(parent)

            async def propose(kind: str) -> UUID:
                one = action(
                    parent.id, id=uuid4(), tenant_id=TENANT, project_id=GARDEN.workspace_id,
                    idempotency_key=uuid4().hex, target_kind=kind, target_ref="x",
                )  # fmt: skip
                await records.add_action(one)
                return one.id

            for _ in range(60):  # more than the page lists, and the newest are all decided
                await propose("mcp_tool")
            for _ in range(55):
                await records.reject_action(await propose("mcp_tool"), at=NIGHT)
            for _ in range(3):
                await propose(EMAIL_THREAD)
            assert await control.proposals_waiting(GARDEN.workspace_id) == 60
            assert await control.email_drafts_waiting(GARDEN.workspace_id) == 3
            assert await control.proposals_waiting(BAKERY.workspace_id) == 0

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
            for workspace in EVERYONE:
                assert await world.job(control).for_run(workspace) is not None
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
                assert await job.on(workspace, sheet.id) == sheet
                sheets[workspace.slug] = sheet
            assert sheets["garden"].get("changes.pull.1") is not None
            for other in (LIBRARY, HARBOUR, BAKERY):
                assert "Only in the garden" not in sheets[other.slug].model_dump_json()
                assert await job.on(other, sheets["garden"].id) is None
            main = sheets["bakery"].get("changes.main")
            assert main is not None
            assert (main.state, main.says[:15]) == (FactState.KNOWN, "Nothing changed")

    run(body())
