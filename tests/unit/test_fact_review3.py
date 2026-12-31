"""What the last independent review before the merge found (31 Dec 2026): each test failed before its fix."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from agentzaaheen.core.api.fact_changes import what_changed
from agentzaaheen.core.api.facts import project_facts
from agentzaaheen.core.api.live import build_card, health_of
from agentzaaheen.core.api.views import Card, Health, ProjectDetail, ProjectSummary, Tone
from agentzaaheen.core.sdk import CardRecipe, HeartbeatReport
from agentzaaheen.core.sdk.fact_sheet import FactSheet, FactState
from agentzaaheen.plugins.connectors.healthchecks.adapter import HealthchecksSource
from tests.fixtures.fact_projects import FILES, GARDEN, Kept, World
from tests.unit.test_dashboard_fact_sheets import run, tick
from tests.unit.test_fact_changes import checked, garden, look, told
from tests.unit.test_fact_review import night
from tests.unit.test_fact_review2 import DOWN, HOUR, LATE, UP, beats, shop
from tests.unit.test_fact_sections import NOW, fact, sheet
from tools.dashboard_watch_reads import heartbeats_text

DOWN_LINE = "1 check is down: it did not report in time, or it reported a failure"


# ---- A1: checks that cannot be read


class Healthchecks:
    """Answers with these checks."""

    def __init__(self, *checks: object) -> None:
        self._checks = list(checks)

    async def get_json(self, _path: str, _params: object) -> dict[str, object]:
        return {"checks": self._checks}


def check(slug: object, status: str, key: str | None = "a" * 40) -> dict[str, object]:
    return {"slug": slug, "status": status, "unique_key": key, "name": "Made up", "tags": ""}


def read(*checks: object, mine: frozenset[str] | None = None) -> HeartbeatReport:
    async def body() -> HeartbeatReport:
        source = HealthchecksSource(Healthchecks(*checks))
        if mine is None:
            return await source.fetch(now=NOW)
        batch = (await source.shared(now=NOW)).keep(mine)
        assert isinstance(batch, HeartbeatReport)
        return batch

    return asyncio.run(body())


def card_of(report: HeartbeatReport) -> Card:
    recipe = CardRecipe(card_id="heartbeats", title="Heartbeats", source_label="Healthchecks")
    return build_card(recipe, report, read_at=NOW, schedule=HOUR, now=NOW)


def lines(card: Card) -> list[tuple[str, Tone]]:
    return [(entry.text, entry.tone) for entry in card.entries]


@pytest.mark.parametrize("slug", ["", None, "a" * 120, "my_backup", "db.dump"])
def test_a1_a_check_that_is_down_counts_though_its_name_cannot_be_used(slug: object) -> None:
    card = card_of(read(check("site", "up"), check(slug, "down")))
    assert lines(card) == [(DOWN_LINE, Tone.ALERT)]
    assert health_of([card]) is Health.ALERT
    assert [m.value.model_dump()["value"] for m in card.metrics] == [1, 1, 0]


@pytest.mark.parametrize(
    "odd", [check("bk", "started"), check("my_backup", "up"), check(None, "new"), "what"]
)
def test_a1_checks_that_cannot_be_read_are_said_and_never_all_up(odd: object) -> None:
    card = card_of(read(check("site", "up"), odd))
    assert lines(card) == [("1 check could not be read", Tone.WARN)]
    two = card_of(read(check("site", "up"), odd, check("x_y", "up")))
    assert lines(two) == [("2 checks could not be read", Tone.WARN)]


def test_a1_a_project_hears_of_its_own_checks_and_of_those_nobody_can_place() -> None:
    mine, other = "a" * 40, "b" * 40
    account = (check("site", "up", mine), check("their_job", "down", other), check("my_job", "down", mine))
    assert lines(card_of(read(*account, mine=frozenset({mine})))) == [(DOWN_LINE, Tone.ALERT)]
    lost = (check("site", "up", mine), check("job", "down", None))  # whose it is cannot be told
    assert lines(card_of(read(*lost, mine=frozenset({mine})))) == [("1 check could not be read", Tone.WARN)]


def test_a1_an_agent_is_told_too() -> None:
    text = heartbeats_text(read(check("site", "up"), check("my_job", "down"), check("bk", "started")), None)
    assert "1 of 3 checks up" in text
    assert "1 check with a name this code cannot use: DOWN" in text
    assert "1 check could not be read" in text
    alone = heartbeats_text(read(check("my_job", "down")), None)
    assert "0 of 1 checks up" in alone


# ---- A2 and A5: late is fine, and what down means


def test_a2_late_inside_its_time_is_fine() -> None:
    card = beats(UP, LATE)
    assert lines(card) == [
        ("1 check is late, still inside its allowed time", Tone.INFO),
        ("Every check that is not paused is up, or late inside its allowed time", Tone.OK),
    ]
    assert health_of([card]) is Health.OK
    found = sheet([card])
    assert "need" not in fact(found, "health.heartbeats").says
    assert fact(found, "health.all").says == "1 connected source was read, and each said all is well."


def test_a5_down_may_be_a_failure_that_was_reported() -> None:
    assert lines(beats(UP, DOWN)) == [(DOWN_LINE, Tone.ALERT)]
    assert lines(beats(DOWN, DOWN)) == [
        ("2 checks are down: they did not report in time, or they reported a failure", Tone.ALERT)
    ]


# ---- A3: very many changed files


def test_a3_only_the_files_that_are_shown_are_quoted(monkeypatch: pytest.MonkeyPatch) -> None:
    world = garden()
    base = checked(world)
    world.push({f"docs/faq-{n:04}.md": "# FAQ" for n in range(400)}, "Very many")
    seen: list[str] = []

    def nobody(text: str) -> bool:
        seen.append(text)
        return False

    async def counted(*args: Any, **more: Any) -> Any:
        return await what_changed(*args, **(more | {"holds_customer": nobody}))

    monkeypatch.setattr("tests.unit.test_fact_changes.what_changed", counted)
    said = told(look(world, base))
    assert said["changes.more.files"].startswith("375 more changed files not listed")
    paths = {text for text in seen if text.startswith("docs/faq-")}
    assert len(paths) == 25


# ---- A4: the job goes on, and shuts down


def test_a4_an_unexpected_error_does_not_end_the_job(monkeypatch: pytest.MonkeyPatch) -> None:
    world, kept = World(), Kept()
    job = world.job(kept)
    job._check_every_s = 0.01
    times = 0

    async def odd() -> list[Any]:
        nonlocal times
        times += 1
        raise RuntimeError("odd")

    monkeypatch.setattr(job, "_archived", odd)

    async def body() -> None:
        await job.start()
        while times < 3:
            await asyncio.sleep(0.01)
        await job.close()

    asyncio.run(asyncio.wait_for(body(), 10))


@pytest.mark.parametrize("part", ["_directory", "_settle"])
def test_a4_a_job_that_broke_still_closes(part: str, monkeypatch: pytest.MonkeyPatch) -> None:
    job = World().job(Kept())

    async def odd() -> None:
        raise RuntimeError("odd")

    monkeypatch.setattr(job, part, odd if part == "_settle" else None)

    async def body() -> None:
        await job.start()
        await asyncio.sleep(0.05)
        await job.close()

    asyncio.run(body())


def test_a4_an_odd_error_while_cleaning_up_is_said(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    job = World().job(Kept())

    async def odd() -> list[Any]:
        raise RuntimeError("odd")

    monkeypatch.setattr(job, "_archived", odd)
    assert tick(job) == 4
    events = [json.loads(line)["event"] for line in capsys.readouterr().err.splitlines()]
    assert "fact_sheet_job_failed" in events


# ---- A6: failed payments are no open alert


def test_a6_failed_payments_are_not_an_open_alert_in_the_chats_facts() -> None:
    about = ProjectSummary(id="garden", name="Garden", summary="x", health=Health.OK, escalations=0,
                           sample=False)  # fmt: skip
    text = project_facts(ProjectDetail(project=about, cards=(shop(failed=2),)))
    assert "Open alerts (as the page lists them): none" in text
    assert "Failed payments this month: 2" in text  # still a line on its card
    text = project_facts(ProjectDetail(project=about, cards=(shop(failed=2, disputes=1),)))
    assert "Open alerts (as the page lists them): 1" in text


def test_a6_the_page_is_told_which_line_is_no_alert() -> None:
    failed, dispute = shop(failed=2, disputes=1).model_dump(mode="json")["entries"]
    assert failed["colours"] is False
    assert "colours" not in dispute  # only said when it matters: every other line is as before


# ---- B1: "the same services" after a night with a doubt


def services(world: World, job: Any, day: int) -> tuple[FactState, str]:
    found: FactSheet = night(world, job, day)
    said = found.get("changes.services")
    if said is not None:
        return said.state, said.says
    return FactState.KNOWN, " ".join(f.says for f in found.facts if f.id.startswith("changes.service."))


def unreadable(world: World, path: str) -> None:
    big = httpx.Response(200, json={"encoding": "none", "content": ""})
    world.github["garden"].answer(f"/contents/{path}", big)


def test_b1_a_service_in_doubt_is_settled_before_anything_is_the_same() -> None:
    world = World()
    job, code = world.job(Kept()), world.github["garden"]
    night(world, job)
    code.push({"package.json": '{"dependencies": {"next": "1"}}'}, "No more Stripe")
    unreadable(world, r"package\.json")
    assert services(world, job, 1)[0] is FactState.UNKNOWN
    code.push({"docs/one.md": "1"}, "A document")  # nothing the rules look at, and still not readable
    assert services(world, job, 2)[0] is FactState.UNKNOWN
    code.heal()
    code.push({"docs/two.md": "2"}, "Another")
    state, says = services(world, job, 3)
    assert state is FactState.KNOWN
    assert "no longer find Stripe" in says
    code.push({"docs/three.md": "3"}, "Another")
    assert "the same outside services" in services(world, job, 4)[1]


def test_b1_an_unread_file_that_shows_a_service_leaves_a_doubt_though_another_shows_it_too() -> None:
    world = World()
    job, code = world.job(Kept()), world.github["garden"]
    code.push({"src/pay/api.ts": 'fetch("https://api.stripe.com/v1")'}, "Shown twice")
    night(world, job)
    code.push({"src/pay/api.ts": 'fetch("https://api.stripe.com/v2")'}, "Changed")
    unreadable(world, r"package\.json")
    state, says = services(world, job, 1)
    assert state is FactState.UNKNOWN
    assert "same" not in says
    code.heal()
    code.push({"docs/one.md": "1"}, "A document")
    assert "are the same as at" in services(world, job, 2)[1]


def test_b1_a_first_check_that_could_not_read_a_file_is_settled_too() -> None:
    world = World()
    unreadable(world, r"package\.json")
    job, code = world.job(Kept()), world.github["garden"]
    night(world, job)
    code.heal()
    code.push({"docs/one.md": "1"}, "A document")
    state, says = services(world, job, 1)
    assert FILES["package.json"]  # it holds Stripe, which the first check could not see
    assert state is FactState.UNKNOWN  # Stripe may be new, or it was there and could not be seen
    assert "not every file that could tell was read both times" in says
    code.push({"docs/two.md": "2"}, "Another")
    assert "the same outside services" in services(world, job, 2)[1]


def test_b1_nothing_is_read_twice_for_a_settled_project() -> None:
    world = World()
    job, code = world.job(Kept()), world.github["garden"]
    night(world, job)
    code.push({"docs/one.md": "1"}, "A document")
    world.asked.clear()
    assert "no file they look at changed" in services(world, job, 1)[1]
    assert not [asked for asked in world.asked if "package.json" in asked]
    assert run(lambda: job.for_run(GARDEN)) is not None
