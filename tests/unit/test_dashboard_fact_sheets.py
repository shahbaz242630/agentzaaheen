"""The fact sheet job over four made-up projects, kept in memory (31 Dec 2026).

The same job against a real Postgres, with its walls, is in ``tests/integration/test_fact_sheets.py``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from agentzaaheen.core.api.fact_standing import Link
from agentzaaheen.core.policy.fact_sheets import sheet_day
from agentzaaheen.core.registry import load_registry
from agentzaaheen.core.sdk.fact_sheet import FactSheet, FactState, Section
from agentzaaheen.core.store import WorkspaceRow
from tests.fixtures.fact_projects import (
    BAKERY,
    DAY,
    EVERYONE,
    GARDEN,
    HARBOUR,
    LIBRARY,
    LIVE,
    MORNING,
    NIGHT,
    ZONE,
    Kept,
    World,
    down,
)
from tools.dashboard_fact_sheets import LaptopFactSheets, SheetDesk, services_of
from tools.dashboard_github_keys import GitHubKeys
from tools.fact_sheet_code import Before, CodeRead

PLUGINS = Path(__file__).resolve().parents[2] / "src" / "agentzaaheen" / "plugins"
SITE = "src/pages/index.tsx"


def run[T](body: Callable[[], Awaitable[T]]) -> T:
    async def go() -> T:
        return await body()

    return asyncio.run(go())


def setup() -> tuple[World, Kept, LaptopFactSheets]:
    world, kept = World(), Kept()
    return world, kept, world.job(kept)


def tick(job: LaptopFactSheets) -> int:
    return run(job.tick)


def sheet(kept: Kept, workspace: WorkspaceRow) -> FactSheet:
    """The project's sheet made last."""
    return FactSheet.model_validate(max(kept.rows[workspace.slug], key=lambda row: row.made_at).sheet)


def given(job: LaptopFactSheets, workspace: WorkspaceRow = GARDEN) -> FactSheet:
    """What a night's agent is given now."""
    found = run(lambda: job.for_run(workspace))
    assert found is not None
    return found


def words(found: FactSheet) -> str:
    return " ".join(fact.says for fact in found.facts)


def main(found: FactSheet) -> tuple[FactState, str]:
    fact = found.get("changes.main")
    assert fact is not None
    return fact.state, fact.says


def test_every_project_gets_its_sheet_and_none_is_named_in_code() -> None:
    _world, kept, job = setup()
    assert tick(job) == len(EVERYONE)
    assert kept.made() == {w.slug for w in EVERYONE}
    full = sheet(kept, GARDEN)
    health = full.get("health.all")
    assert health is not None
    assert health.says == "4 connected sources were read, and each said all is well."
    mrr = full.get("numbers.shop-pay.mrr")
    assert mrr is not None
    assert mrr.earlier is not None
    assert (mrr.value, mrr.earlier.value, mrr.earlier.day) == ("USD 960.00", "USD 900.00", date(2026, 12, 9))
    assert "2 proposals of agents wait" in words(full)


def test_a_project_with_nothing_connected_knows_nothing_and_says_so() -> None:
    _world, kept, job = setup()
    tick(job)
    bare = sheet(kept, LIBRARY)
    assert {f.state for f in bare.facts if f.section is not Section.OPEN} == {FactState.NOT_SET_UP}
    assert main(bare) == (
        FactState.NOT_SET_UP, "What changed in the code is not known: no code is connected."
    )  # fmt: skip
    assert "fine" not in words(bare)
    assert not any(fact.value for fact in bare.facts)


def test_a_project_whose_sources_all_fail_is_never_fine_nothing_or_zero() -> None:
    world, kept, job = setup()
    tick(job)  # a first good check, so there is something "nothing changed" could be said against
    world.github["harbour"].used_up()
    world.clock.later(days=1)
    tick(job)
    dark = sheet(kept, HARBOUR)
    assert main(dark)[0] is FactState.UNKNOWN
    said = words(dark).lower()
    assert "nothing changed" not in said
    assert "all is well" not in said
    assert "no pull request is open" not in said
    assert not any(fact.value for fact in dark.facts)
    read = [f for f in dark.facts if f.state is FactState.KNOWN]
    assert read == []


def test_a_quiet_hour_costs_three_small_calls_and_a_sheet_is_made_once_an_hour() -> None:
    world, kept, job = setup()
    tick(job)
    first = sheet(kept, BAKERY)
    world.asked.clear()
    world.clock.later(minutes=59)
    assert tick(job) == 0
    assert world.asked == []
    world.clock.later(minutes=1)
    assert tick(job) == len(EVERYONE)
    assert [a for a in world.asked if a.startswith("bakery")] == [
        "bakery /repos/owner/bakery/pulls",
        "bakery /repos/owner/bakery",
        "bakery /repos/owner/bakery/git/ref/heads/main",
    ]
    again = sheet(kept, BAKERY)
    assert again.made_at - first.made_at == timedelta(hours=1)
    assert main(first)[0] is FactState.UNKNOWN  # the first check of all
    assert main(again)[1].startswith("Nothing changed on the main branch since 2026-12-10 04:00 UTC")


def test_a_feature_moves_through_the_days() -> None:
    world, kept, job = setup()
    assert main(given(job))[0] is FactState.UNKNOWN  # the first check
    world.clock.later(days=1)
    state, said = main(given(job))
    assert (state, said.startswith("Nothing changed on the main branch since 2026-12-10")) == (
        FactState.KNOWN, True,
    )  # fmt: skip
    code = world.github["garden"]
    live = f"export default () => <main>{LIVE.format('Seed swap')}</main>"
    code.merge(7, {SITE: live}, "Seed swap is live")
    world.clock.later(hours=12)
    tick(job)
    world.clock.later(hours=2)  # the same commit, looked at again
    world.asked.clear()
    tick(job)
    assert not [asked for asked in world.asked if "garden/compare" in asked]
    world.clock.later(hours=10)
    today = given(job)
    assert today.get("changes.pull.7") is not None
    assert "no longer see the planned mark" in words(today)
    world.clock.later(days=1)  # a night's agents were told: it is not news any more
    assert main(given(job))[1].startswith("Nothing changed")
    assert kept.writes > 4


def test_missed_days_are_in_the_next_sheet() -> None:
    world, kept, job = setup()
    given(job)
    code = world.github["garden"]
    code.merge(1, {"docs/faq.md": "# FAQ"}, "The first missed day")
    code.used_up()
    world.clock.later(days=1)
    missed = given(job)
    assert main(missed)[0] is FactState.UNKNOWN
    assert "since 2026-12-10" in main(missed)[1]
    world.clock.later(days=1)  # the dashboard was off for a whole day
    code.merge(2, {"docs/guide.md": "# Guide"}, "The second")
    code.heal()
    world.clock.later(days=1)
    found = given(world.job(kept))
    assert found.get("changes.pull.1") is not None
    assert found.get("changes.pull.2") is not None
    assert "since 2026-12-10" in main(found)[1]


def test_a_read_that_fails_for_long_takes_back_nothing_changed() -> None:
    world, kept, job = setup()
    given(job)
    world.clock.later(days=1)
    tick(job)
    assert main(sheet(kept, GARDEN))[1].startswith("Nothing changed")
    world.github["garden"].used_up("/git/ref/")
    world.clock.later(hours=1)
    tick(job)  # it knows less, and the one from an hour ago is still good
    assert main(sheet(kept, GARDEN))[1].startswith("Nothing changed")
    world.clock.later(hours=1)
    tick(job)
    state, said = main(sheet(kept, GARDEN))
    assert state is FactState.UNKNOWN
    assert "GitHub asked us to slow down" in said
    world.clock.later(minutes=15)  # tried again sooner than an hour
    world.github["garden"].heal()
    assert tick(job) >= 1
    assert main(sheet(kept, GARDEN))[1].startswith("Nothing changed on the main branch since 2026-12-10")


def test_a_key_that_cannot_be_opened_is_not_a_project_without_code() -> None:
    world, kept, job = setup()
    world.vault.locked = True
    tick(job)
    for workspace in (GARDEN, BAKERY):
        found = sheet(kept, workspace)
        assert main(found)[0] is FactState.UNKNOWN
        pulls = found.get("open.pulls")
        assert pulls is not None
        assert pulls.state is FactState.UNKNOWN
    assert main(sheet(kept, LIBRARY))[0] is FactState.NOT_SET_UP


def test_connections_that_cannot_be_read_make_no_project_look_bare() -> None:
    world, kept, job = setup()
    world.links_down = world.history_down = True
    tick(job)
    bare = sheet(kept, LIBRARY)
    assert not [f for f in bare.facts if f.state is FactState.NOT_SET_UP]
    assert sheet(kept, GARDEN).get("numbers.earlier") is not None


def test_a_connection_that_was_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    world, kept, _job = setup()

    async def links(_workspace: WorkspaceRow) -> dict[str, Link]:
        return {"github": Link("refused_now_writes")}

    world.vault.repos.clear()
    monkeypatch.setattr(world, "links", links)
    tick(world.job(kept))
    state, said = main(sheet(kept, GARDEN))
    assert state is FactState.UNKNOWN
    assert "the owner must give a new read-only one" in said


def test_the_key_given_at_start_reads_a_saved_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    world, kept, _job = setup()

    async def nobody(_workspace: WorkspaceRow) -> dict[str, Link]:
        return {}

    async def saved() -> dict[str, str]:
        return {"garden": "owner/garden"}

    monkeypatch.setattr(world, "links", nobody)
    monkeypatch.setattr(world, "saved", saved)
    start = replace(world.job(kept)._from.code, keys=GitHubKeys(SecretStr("key-of-garden")), saved=saved)

    def read(workspace: WorkspaceRow) -> CodeRead:
        return run(lambda: start.read(workspace, {}, Before(), now=MORNING, holds_customer=lambda _t: False))

    assert read(GARDEN).changes.checkpoint is not None
    bare = read(LIBRARY).changes.facts[0]  # a key, and no repository chosen for this project
    assert (bare.state, "no repository is chosen" in bare.says) == (FactState.NOT_SET_UP, True)

    async def unread() -> dict[str, str]:
        raise down()

    lost = replace(start, saved=unread)
    found = run(lambda: lost.read(GARDEN, {}, Before(), now=MORNING, holds_customer=lambda _t: False))
    assert found.changes.facts[0].state is FactState.UNKNOWN


def test_customers_never_reach_a_sheet() -> None:
    world, kept, job = setup()
    world.customers = ("Made Upperson",)
    given(job)
    code = world.github["garden"]
    code.merge(1, {"src/a.ts": "a"}, "Refund for Made Upperson")
    code.merge(2, {"src/a.ts": "b"}, "Call +971 50 123 4567")
    code.merge(3, {"src/a.ts": "c"}, "A plain title")
    world.clock.later(days=1)
    tick(job)
    kept_text = str(kept.rows["garden"][-1])
    assert "Upperson" not in kept_text
    assert "123 4567" not in kept_text
    assert "A plain title" in kept_text
    world.names_down = True  # the list of names cannot be read: no one's words are kept at all
    world.clock.later(days=1)
    tick(job)
    assert "A plain title" not in str(kept.rows["garden"][-1])
    note = sheet(kept, GARDEN).get("connected.names")
    assert note is not None
    assert note.state is FactState.UNKNOWN


def test_all_of_a_night_reads_the_same_sheet() -> None:
    world, kept, job = setup()
    tick(job)
    world.clock.at = NIGHT
    first = given(job)
    assert first.made_at == NIGHT  # the morning's was old, so it was made again first
    world.github["garden"].merge(5, {"docs/faq.md": "# FAQ"}, "In the night")
    world.clock.later(hours=9)  # past midnight and past 05:00, and a restart in between
    after = world.job(kept)
    assert tick(after) == len(EVERYONE)  # newer ones are made meanwhile
    assert given(after) == first
    world.clock.later(hours=15)  # the next night: what this one missed is there
    assert given(after).get("changes.pull.5") is not None
    assert run(lambda: after.on(GARDEN, first.id)) == first  # the Board can still read exactly it
    assert run(lambda: after.on(GARDEN, uuid4())) is None


def test_the_first_sheet_after_a_start_waits_until_the_services_were_read() -> None:
    world, kept, _job = setup()
    job = world.job(kept, settle_s=0.2)
    real, ready = world.project, asyncio.Event()

    async def body() -> FactSheet | None:
        world.project = lambda slug: real(slug) if ready.is_set() else None  # type: ignore[method-assign]
        asyncio.get_running_loop().call_later(0.1, ready.set)
        return await job.for_run(GARDEN)

    found = asyncio.run(body())
    assert found is not None
    health = found.get("health.all")
    assert health is not None
    assert health.state is FactState.KNOWN


def test_a_checkpoint_that_no_longer_reads_is_said_and_an_older_one_still_counts() -> None:
    world, kept, job = setup()
    given(job)
    world.clock.later(days=1)
    given(job)
    row = kept.rows["garden"][-1]
    assert row.checkpoint is not None
    world.github["garden"].merge(1, {"docs/faq.md": "# FAQ"}, "FAQ")
    odd = {**row.checkpoint, "files": "another shape"}  # its marks still read: that is enough to go on
    kept.rows["garden"][-1] = replace(row, checkpoint=odd, sheet={"version": 0})
    world.clock.later(days=1)
    assert given(job).get("changes.pull.1") is not None
    kept.rows["garden"] = [replace(r, checkpoint={"x": 1}, base=None) for r in kept.rows["garden"]]
    world.clock.later(days=1)
    lost = given(job).get("changes.main")
    assert lost is not None
    assert (lost.state, lost.reason) == (FactState.UNKNOWN, "sheet.kept_unreadable")


def test_a_restart_reads_nothing_twice() -> None:
    world, kept, job = setup()
    tick(job)
    world.asked.clear()
    writes = kept.writes
    assert tick(world.job(kept)) == 0
    assert (world.asked, kept.writes) == ([], writes)


def test_a_run_finds_a_sheet_though_the_job_never_ran_and_two_ask_at_once() -> None:
    _world, kept, job = setup()

    async def both() -> list[FactSheet | None]:
        return list(await asyncio.gather(job.for_run(GARDEN), job.for_run(GARDEN)))

    one, two = run(both)
    assert one == two
    assert one is not None
    assert kept.writes == 1


def test_a_database_that_is_down_gives_no_sheet_and_stops_nothing() -> None:
    _world, kept, job = setup()
    kept.fail = True
    assert run(lambda: job.for_run(GARDEN)) is None
    assert run(lambda: job.on(GARDEN, uuid4())) is None  # both fail in the same way
    assert tick(job) == 0
    kept.fail = False
    assert tick(job) == 0  # not at once again
    _world.clock.later(minutes=10)
    assert tick(job) == len(EVERYONE)


def test_a_bug_in_one_project_does_not_stop_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    world, kept, job = setup()
    real = world.project

    def odd(slug: str) -> Any:
        if slug == "garden":
            raise KeyError(slug)
        return real(slug)

    monkeypatch.setattr(world, "project", odd)
    assert tick(job) == len(EVERYONE) - 1
    assert "garden" not in kept.made()
    assert run(lambda: job.for_run(GARDEN)) is None


def test_a_sheet_from_days_ago_is_never_handed_out_as_todays(monkeypatch: pytest.MonkeyPatch) -> None:
    world, _kept, job = setup()
    tick(job)

    def odd(slug: str) -> Any:
        raise KeyError(slug)

    monkeypatch.setattr(world, "project", odd)
    world.clock.later(hours=25)
    assert run(lambda: job.for_run(GARDEN)) is not None  # yesterday's, and it says when it was made
    world.clock.later(hours=12)
    assert run(lambda: job.for_run(GARDEN)) is None


def test_anything_odd_in_a_look_does_not_end_the_job(monkeypatch: pytest.MonkeyPatch) -> None:
    _world, kept, job = setup()

    async def odd(*_: object) -> None:
        raise RuntimeError

    monkeypatch.setattr(kept, "newest", odd)
    assert tick(job) == 0


def test_old_sheets_go_once_a_day_and_never_the_last_a_night_was_given() -> None:
    world, _kept, job = setup()
    first = given(job)
    world.clock.later(days=91)
    tick(job)
    assert run(lambda: job.on(GARDEN, first.id)) == first
    second = given(job)
    world.clock.later(days=1)
    tick(job)
    assert run(lambda: job.on(GARDEN, first.id)) is None
    assert run(lambda: job.on(GARDEN, second.id)) == second


def test_a_project_that_answers_too_slowly_is_not_known(monkeypatch: pytest.MonkeyPatch) -> None:
    world, kept, job = setup()
    monkeypatch.setattr(job, "_from", replace(job._from, code=replace(job._from.code, within_s=0.05)))
    world.slow = "garden"
    assert tick(job) == len(EVERYONE)
    assert main(sheet(kept, GARDEN))[0] is FactState.UNKNOWN
    assert "too long to answer" in main(sheet(kept, GARDEN))[1]


def test_the_job_starts_and_stops() -> None:
    _world, kept, job = setup()

    async def body() -> None:
        await job.close()  # not started: nothing to stop
        await job.start()
        while len(kept.made()) < len(EVERYONE):
            await asyncio.sleep(0.01)
        await job.close()

    asyncio.run(asyncio.wait_for(body(), 10))


def test_a_sheets_day_starts_with_the_owners_morning() -> None:
    five = time(5, 0)
    assert sheet_day(MORNING, ZONE, five) == DAY
    assert sheet_day(NIGHT + timedelta(hours=8, minutes=59), ZONE, five) == DAY  # 04:59 the next day
    assert sheet_day(NIGHT + timedelta(hours=9), ZONE, five) == DAY + timedelta(days=1)
    with pytest.raises(ValueError, match="timezone"):
        sheet_day(datetime(2026, 12, 10, 8, 0), ZONE, five)  # noqa: DTZ001


def test_the_services_come_from_the_connectors_own_manifests() -> None:
    registry = load_registry(PLUGINS)
    found = {s.id: s for s in services_of(registry, PLUGINS, off=frozenset({"stripe"}))}
    assert "stripe" not in found
    assert (found["github"].area, found["github"].card) == ("Code", "github")
    assert (found["paddle"].card, found["paddle"].more) == ("paddle", ("clients",))
    assert found["gmail"].card is None  # signed in to: it fills no card
    assert "availability" not in found  # not something a project connects


def test_the_desk_hands_out_nothing_until_the_job_is_there() -> None:
    async def body() -> None:
        desk, world = SheetDesk(), World()
        assert await desk.for_run(GARDEN) is None
        desk.open(None)  # an install that makes none
        assert await desk.on(GARDEN, UUID(int=1)) is None
        desk.open(world.job(Kept()))
        made = await desk.for_run(GARDEN, asked=True)
        assert made is not None
        assert await desk.on(GARDEN, made.id) == made

    asyncio.run(body())


def test_nobody_waits_long_and_the_last_sheet_is_handed_out_with_its_age() -> None:
    async def body() -> None:
        world, kept = World(), Kept()
        first = await world.job(kept).for_run(GARDEN)
        assert first is not None
        world.clock.later(hours=18)  # the next night: after a start the first reads take a while
        job = world.job(kept, settle_s=60)
        job._wait_s = job._wait_person_s = 0.01
        for asked in (False, True):
            assert await job.for_run(GARDEN, asked=asked) == first
        night = await kept.last_night(GARDEN)
        assert night is not None
        assert night.night_at is not None
        assert night.night_at < world.clock()  # an old one never becomes the new night's
        world.clock.later(hours=9)
        assert await job.for_run(GARDEN) is None  # too old to be handed out at all

    asyncio.run(body())


def test_a_person_gets_one_of_a_few_hours_ago_at_once() -> None:
    async def body() -> None:
        world, kept = World(), Kept()
        first = await world.job(kept).for_run(GARDEN, asked=True)
        world.clock.later(hours=3)
        job = world.job(kept, settle_s=3600)
        async with job._lock(GARDEN):  # the job is making the new one just now
            assert await job.for_run(GARDEN, asked=True) == first

    asyncio.run(body())
