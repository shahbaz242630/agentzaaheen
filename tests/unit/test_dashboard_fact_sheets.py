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

import pytest
from pydantic import SecretStr

from agentzaaheen.core.api.fact_standing import Link
from agentzaaheen.core.policy.fact_sheets import sheet_day
from agentzaaheen.core.registry import load_registry
from agentzaaheen.core.sdk.fact_sheet import FactSheet, FactState, Section
from agentzaaheen.core.store import SheetRow, WorkspaceRow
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
    World,
    down,
)
from tools.dashboard_fact_sheets import LaptopFactSheets, services_of
from tools.dashboard_github_keys import GitHubKeys
from tools.fact_sheet_code import Before, CodeRead

PLUGINS = Path(__file__).resolve().parents[2] / "src" / "agentzaaheen" / "plugins"
SITE = "src/pages/index.tsx"


class Kept:
    """An in-memory stand-in for ``FactSheetControl``; ``fail`` makes the database unreachable."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, date], SheetRow] = {}
        self.fail = False
        self.writes = 0

    def _check(self) -> None:
        if self.fail:
            raise down()

    async def save(
        self, workspace: WorkspaceRow, day: date, sheet: Any, checkpoint: Any, *, made_at: datetime
    ) -> bool:
        self._check()
        old = self.rows.get((workspace.slug, day))
        if old is not None and old.used_at is not None:
            return False
        self.writes += 1
        self.rows[workspace.slug, day] = SheetRow(day, made_at, None, sheet, checkpoint)
        return True

    async def use(self, workspace: WorkspaceRow, day: date, *, at: datetime) -> SheetRow | None:
        self._check()
        row = self.rows.get((workspace.slug, day))
        if row is not None and row.used_at is None:
            row = self.rows[workspace.slug, day] = SheetRow(day, row.made_at, at, row.sheet, row.checkpoint)
        return row

    async def on(self, workspace: WorkspaceRow, day: date) -> SheetRow | None:
        self._check()
        return self.rows.get((workspace.slug, day))

    async def checked_before(self, workspace: WorkspaceRow, day: date) -> SheetRow | None:
        found = [r for (s, d), r in self.rows.items() if s == workspace.slug and d < day and r.checkpoint]
        return max(found, key=lambda r: r.day, default=None)

    async def forget(self, workspace: WorkspaceRow, today: date) -> int:
        old = [k for k in self.rows if k[0] == workspace.slug and k[1] < today - timedelta(days=90)]
        for key in old:
            del self.rows[key]
        return len(old)


def run[T](body: Callable[[], Awaitable[T]]) -> T:
    async def go() -> T:
        return await body()

    return asyncio.run(go())


def setup() -> tuple[World, Kept, LaptopFactSheets]:
    world, kept = World(), Kept()
    return world, kept, world.job(kept)


def tick(job: LaptopFactSheets) -> int:
    return run(job.tick)


def sheet(kept: Kept, workspace: WorkspaceRow, day: date = DAY) -> FactSheet:
    return FactSheet.model_validate(kept.rows[workspace.slug, day].sheet)


def words(found: FactSheet) -> str:
    return " ".join(fact.says for fact in found.facts)


def main(found: FactSheet) -> tuple[FactState, str]:
    fact = found.get("changes.main")
    assert fact is not None
    return fact.state, fact.says


def test_every_project_gets_its_sheet_and_none_is_named_in_code() -> None:
    _world, kept, job = setup()
    assert tick(job) == len(EVERYONE)
    assert {s for s, _ in kept.rows} == {w.slug for w in EVERYONE}
    full = sheet(kept, GARDEN)
    health = full.get("health.all")
    assert health is not None
    assert health.says.startswith("4 connected sources were read")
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
    dark = sheet(kept, HARBOUR, DAY + timedelta(days=1))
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
    assert main(again) == main(first)


def test_a_feature_moves_through_the_days() -> None:
    world, kept, job = setup()
    tick(job)
    assert main(sheet(kept, GARDEN))[0] is FactState.UNKNOWN  # the first check
    world.clock.later(days=1)
    tick(job)
    state, said = main(sheet(kept, GARDEN, DAY + timedelta(days=1)))
    assert (state, said.startswith("Nothing changed on the main branch since 2026-12-10")) == (
        FactState.KNOWN, True,
    )  # fmt: skip
    code = world.github["garden"]
    code.merge(
        7, {SITE: f"export default () => <main>{LIVE.format('Seed swap')}</main>"}, "Seed swap is live"
    )
    world.clock.later(hours=2)
    tick(job)
    today = sheet(kept, GARDEN, DAY + timedelta(days=1))
    assert today.get("changes.pull.7") is not None
    assert "still on its page and no longer marked as planned" in words(today)
    world.clock.later(hours=2)  # and it is still today's news two hours later
    tick(job)
    assert sheet(kept, GARDEN, DAY + timedelta(days=1)).get("changes.pull.7") is not None
    world.clock.later(days=1)  # the next day it is not news any more
    tick(job)
    assert main(sheet(kept, GARDEN, DAY + timedelta(days=2)))[1].startswith("Nothing changed")


def test_missed_days_are_in_the_next_sheet() -> None:
    world, kept, job = setup()
    tick(job)
    code = world.github["garden"]
    code.merge(1, {"docs/faq.md": "# FAQ"}, "The first missed day")
    code.used_up()
    world.clock.later(days=1)
    tick(job)
    missed = sheet(kept, GARDEN, DAY + timedelta(days=1))
    assert "since 2026-12-10" in main(missed)[1]
    world.clock.later(days=1)  # the dashboard was off for a whole day
    code.merge(2, {"docs/guide.md": "# Guide"}, "The second")
    code.heal()
    world.clock.later(days=1)
    tick(world.job(kept))
    found = sheet(kept, GARDEN, DAY + timedelta(days=3))
    assert found.get("changes.pull.1") is not None
    assert found.get("changes.pull.2") is not None
    assert "since 2026-12-10" in main(found)[1]


def test_a_read_that_fails_later_in_the_day_takes_back_nothing_changed() -> None:
    world, kept, job = setup()
    tick(job)
    world.clock.later(days=1)
    tick(job)
    day = DAY + timedelta(days=1)
    assert main(sheet(kept, GARDEN, day))[1].startswith("Nothing changed")
    world.github["garden"].used_up("/git/ref/")
    world.clock.later(hours=1)
    tick(job)
    state, said = main(sheet(kept, GARDEN, day))
    assert state is FactState.UNKNOWN
    assert "GitHub asked us to slow down" in said
    world.clock.later(minutes=15)  # tried again sooner than an hour
    world.github["garden"].heal()
    assert tick(job) >= 1
    assert main(sheet(kept, GARDEN, day))[1].startswith("Nothing changed on the main branch since 2026-12-10")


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
    tick(job)
    code = world.github["garden"]
    code.merge(1, {"src/a.ts": "a"}, "Refund for Made Upperson")
    code.merge(2, {"src/a.ts": "b"}, "Call +971 50 123 4567")
    code.merge(3, {"src/a.ts": "c"}, "A plain title")
    world.clock.later(days=1)
    tick(job)
    day = DAY + timedelta(days=1)
    kept_text = str(kept.rows["garden", day])
    assert "Upperson" not in kept_text
    assert "123 4567" not in kept_text
    assert "A plain title" in kept_text
    world.names_down = True  # the list of names cannot be read: no one's words are kept at all
    world.clock.later(days=1)
    code.merge(4, {"src/a.ts": "d"}, "Another plain title")
    tick(job)
    assert "Another plain title" not in str(kept.rows["garden", DAY + timedelta(days=2)])


def test_all_of_a_night_reads_the_same_sheet() -> None:
    world, kept, job = setup()
    tick(job)
    world.clock.at = NIGHT
    first = run(lambda: job.for_run(GARDEN))
    assert first is not None
    assert first.made_at == NIGHT  # the morning's was old, so it was made again first
    world.github["garden"].merge(5, {"docs/faq.md": "# FAQ"}, "In the night")
    world.clock.later(hours=6)  # past midnight, and a restart in between
    after = world.job(kept)
    world.asked.clear()
    assert tick(after) == len(EVERYONE) - 1
    assert not [a for a in world.asked if a.startswith("garden")]  # used: nothing is read for it any more
    assert run(lambda: after.for_run(GARDEN)) == first
    world.clock.later(hours=6)  # the next day has begun: what the night missed is there
    next_day = run(lambda: after.for_run(GARDEN))
    assert next_day is not None
    assert next_day.get("changes.pull.5") is not None
    assert run(lambda: after.on(GARDEN, DAY)) == first
    assert run(lambda: after.on(GARDEN, date(2020, 1, 1))) is None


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
    assert tick(job) == 0
    kept.fail = False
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
    assert ("garden", DAY) not in kept.rows
    assert run(lambda: job.for_run(GARDEN)) is None


def test_anything_odd_in_a_look_does_not_end_the_job(monkeypatch: pytest.MonkeyPatch) -> None:
    _world, kept, job = setup()

    async def odd(*_: object) -> None:
        raise RuntimeError

    monkeypatch.setattr(kept, "on", odd)
    assert tick(job) == 0


def test_old_sheets_go_with_the_first_of_a_day() -> None:
    world, kept, job = setup()
    tick(job)
    world.clock.later(days=91)
    tick(job)
    assert ("garden", DAY) not in kept.rows


def test_the_job_starts_and_stops() -> None:
    _world, kept, job = setup()

    async def body() -> None:
        await job.close()  # not started: nothing to stop
        await job.start()
        while len(kept.rows) < len(EVERYONE):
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
    assert found["gmail"].card is None  # signed in to: it fills no card
    assert "availability" not in found  # not something a project connects
