"""Real runs after the agent quality review (21 Dec 2026), on the real database and runner.

- A research run's first answer with no page opened goes back once; it opens a page, or is kept
  with a note that it opened none. It never loops: asked once, then kept.
- A second run is shown today's date and its own first finding, fenced as untrusted.
- A run on a local model keeps the tokens and the model name its server said; its cost stays 0.
- A run its own schedule started does not save again what it said lately; a run a person asked always does.
- An earlier-findings read that fails leaves them out; the run still works.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import timedelta

import asyncpg
import pytest

from agentzaaheen.core.llm_gateway import FixedNames
from agentzaaheen.core.net.model import SearchResult
from agentzaaheen.core.net.web_read import Page
from agentzaaheen.core.policy import AgentControl
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.runner import Runner, RunReport
from agentzaaheen.core.runner.recent_work import HEADING
from agentzaaheen.core.runner.tool_loop import NO_PAGE_OPENED, NOT_ALL_OPENED, ToolLoopWork
from agentzaaheen.core.sdk import ModelUsage, used
from agentzaaheen.core.store import StoreError, StoreErrorCode
from tests.integration.conftest import ScratchDb
from tests.integration.test_agent_mcp_tools import NAMES, Rig, rig
from tests.integration.test_dashboard_ask import _workspaces as _workspaces  # noqa: PLC0414  # the same projects
from tests.integration.test_dashboard_ask import library as library  # noqa: PLC0414  # the same roles
from tests.integration.test_runner import EVA, TENANT
from tests.integration.test_tool_loop import ScriptedModel, answer
from tests.unit.test_log_door_lines import lines
from tools.dashboard_web import web_runs, web_tools

PAGE = "https://cachethq.io/"
SEARCH = '```tool\nname: web.search\nargs: {"q": "open source status page"}\n```'
READ = f'```tool\nname: web.read\nargs: {{"url": "{PAGE}"}}\n```'


async def _page(url: str) -> Page:
    return Page(url=url, title="Cachet", text="Cachet is an open-source status page.", cut=False)


async def _results(words: str) -> list[SearchResult]:
    return [SearchResult("Cachet", PAGE, "The open source status page.")]


def _runner(
    r: Rig, model: object, results: Callable[[str], Awaitable[list[SearchResult]]] = _results
) -> Runner:
    return Runner(
        r.db,
        TENANT,
        AgentControl(r.db, TENANT, r.library, r.clock),
        web_tools(search=True),
        r.clock,
        model=model,  # type: ignore[arg-type]  # a scripted model with the client's chat()
        names=FixedNames(NAMES),
        tool_runs=web_runs(_page, results),
    )


async def _bodies(r: Rig) -> list[str]:
    async with r.db.scoped(TENANT, EVA).connection() as conn:
        return [row["body"] for row in await conn.fetch("SELECT body FROM agentzaaheen.findings")]


def test_a_first_answer_with_no_page_opened_goes_back_and_the_page_is_read(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([SEARCH, answer(PAGE, "Cachet [1]."), READ, answer(PAGE, "Cachet [1].")])

    async def use(r: Rig) -> list[str]:
        agent = await r.agent("research", switched_on=True)
        report = await _runner(r, model).run(EVA, agent, ToolLoopWork("research", "Find status pages."))
        assert report.code is None
        return await _bodies(r)

    (body,) = rig(test_db, library, use)
    assert "search at least two different angles" in model.seen[0][0]["content"]
    refused = model.seen[2][-1]["content"]
    assert "you have not opened any page yet" in refused
    assert model.seen[3][-1]["content"].startswith('<untrusted source="tool:web.read">')
    assert NO_PAGE_OPENED not in body


def test_an_answer_that_insists_is_kept_once_with_a_note_and_never_loops(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([SEARCH, answer(PAGE, "Cachet [1]."), answer(PAGE, "Cachet [1].")])

    async def use(r: Rig) -> list[str]:
        agent = await r.agent("research", switched_on=True)
        report = await _runner(r, model).run(EVA, agent, ToolLoopWork("research", "Find status pages."))
        assert (report.outcome, report.code) == ("ok", None)
        return await _bodies(r)

    (body,) = rig(test_db, library, use)
    assert len(model.seen) == 3  # one search, the refused answer, the kept one
    assert f"({NO_PAGE_OPENED})" in body


def test_with_no_calls_left_the_answer_is_kept_with_the_note(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([SEARCH] * 6 + [answer(PAGE, "Cachet is open source. Strong [1].")])

    async def use(r: Rig) -> list[str]:
        agent = await r.agent("research", switched_on=True)
        report = await _runner(r, model).run(EVA, agent, ToolLoopWork("research", "Find status pages."))
        assert report.code is None
        return await _bodies(r)

    (body,) = rig(test_db, library, use)
    assert len(model.seen) == 7  # never sent back: no calls were left
    assert f"({NO_PAGE_OPENED})" in body
    # "Strong" on one unopened site is still caught.
    assert "1 claim(s) rated strong rest on no page opened with web.read" in body


OTHER = "https://other.example/pricing"
READ_OTHER = f'```tool\nname: web.read\nargs: {{"url": "{OTHER}"}}\n```'
BOTH = "- Cachet is free [1].\n- Other has plans [2]."


async def _two_results(words: str) -> list[SearchResult]:
    return [SearchResult("Cachet", PAGE, "Free."), SearchResult("Other", OTHER, "Credits.")]


def _compare(test_db: ScratchDb, library: RoleLibrary, model: ScriptedModel) -> str:
    """One research run that compares two products; its finding's body."""

    async def use(r: Rig) -> list[str]:
        agent = await r.agent("research", switched_on=True)
        runner = _runner(r, model, _two_results)
        report = await runner.run(EVA, agent, ToolLoopWork("research", "Compare Cachet and Other."))
        assert (report.outcome, report.code) == ("ok", None)
        return await _bodies(r)

    (body,) = rig(test_db, library, use)
    return body


def test_an_answer_that_leans_on_an_unopened_page_goes_back_and_the_page_is_read(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    full = "- Cachet is free [1].\n- Other has Flex and Flex Plus [2]."
    both = f"{PAGE}, {OTHER}"
    model = ScriptedModel([SEARCH, READ, answer(both, BOTH), READ_OTHER, answer(both, full)])
    body = _compare(test_db, library, model)
    asked = model.seen[3][-1]["content"]
    assert OTHER in asked
    assert PAGE not in asked  # it was opened
    assert "Flex Plus" in body
    assert NOT_ALL_OPENED not in body


def test_an_answer_that_still_leans_on_it_is_kept_with_a_note_and_never_loops(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    both = f"{PAGE}, {OTHER}"
    model = ScriptedModel([SEARCH, READ, answer(both, BOTH), answer(both, BOTH)])
    body = _compare(test_db, library, model)
    assert len(model.seen) == 4
    assert f"({NOT_ALL_OPENED})" in body


def test_an_answer_sent_back_to_open_pages_is_used_when_no_later_one_is(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    both = f"{PAGE}, {OTHER}"
    model = ScriptedModel([SEARCH, READ, answer(both, BOTH), "no block", "no block", "no block"])
    body = _compare(test_db, library, model)
    assert "Other has plans [2]." in body
    assert f"({NOT_ALL_OPENED})" in body


class CountingModel(ScriptedModel):
    """A scripted local model that says its counts with each answer, as the model client does."""

    async def chat(
        self, messages: Sequence[Mapping[str, str]], *, max_tokens: int, temperature: float
    ) -> str:
        used(ModelUsage(1_000, 50, "gemma-4-26b-a4b"))
        return await super().chat(messages, max_tokens=max_tokens, temperature=temperature)


async def _runs(r: Rig) -> list[asyncpg.Record]:
    async with r.db.scoped(TENANT, EVA).connection() as conn:
        sql = (
            "SELECT tokens_in, tokens_out, cost_minor_units, model FROM agentzaaheen.runs ORDER BY started_at"
        )
        return list(await conn.fetch(sql))


def test_a_second_run_sees_the_date_and_its_first_finding_and_tokens_are_kept(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    first = answer(PAGE, "Cachet is an open-source status page [1].")
    second = answer(PAGE, "Nothing changed since the last look [1].")
    model = CountingModel([SEARCH, READ, first, READ, second])

    async def use(r: Rig) -> list[asyncpg.Record]:
        agent = await r.agent("research", switched_on=True)
        runner = _runner(r, model)
        await runner.run(EVA, agent, ToolLoopWork("research", "Find status pages."))
        r.clock.now += timedelta(days=1)
        await runner.run(EVA, agent, ToolLoopWork("research", "What changed?"))
        return await _runs(r)

    runs = rig(test_db, library, use)
    shown_first, shown_second = model.seen[0][0]["content"], model.seen[3][0]["content"]
    assert "Today is" in shown_first
    assert "earlier_findings" not in shown_first  # nothing found yet
    assert HEADING in shown_second
    assert '<earlier_findings trust="untrusted">' in shown_second
    assert ": Status pages: Cachet is an open-source status page." in shown_second  # its number taken out
    assert [(row["tokens_in"], row["tokens_out"], row["cost_minor_units"]) for row in runs] == [
        (3_000, 150, 0),
        (2_000, 100, 0),
    ]
    model_row = runs[0]["model"]
    said = json.loads(model_row) if isinstance(model_row, str) else model_row
    assert (said["model_id"], said["provider"], said["tier"]) == ("gemma-4-26b-a4b", "local", 1)


def test_a_model_that_says_no_counts_leaves_zero_and_no_model(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([SEARCH, READ, answer(PAGE, "Cachet [1].")])

    async def use(r: Rig) -> list[asyncpg.Record]:
        agent = await r.agent("research", switched_on=True)
        await _runner(r, model).run(EVA, agent, ToolLoopWork("research", "Find status pages."))
        return await _runs(r)

    (row,) = rig(test_db, library, use)
    assert (row["tokens_in"], row["tokens_out"], row["model"]) == (0, 0, None)


def test_earlier_findings_that_cannot_be_read_never_stop_the_run(
    test_db: ScratchDb,
    library: RoleLibrary,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    model = ScriptedModel([SEARCH, READ, answer(PAGE, "Cachet [1].")])

    async def broken(self: object, agent: str, *, limit: int = 5) -> list[object]:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "the database is down")

    monkeypatch.setattr("agentzaaheen.core.store.Records.agent_runs", broken)

    async def use(r: Rig) -> str | None:
        agent = await r.agent("research", switched_on=True)
        report = await _runner(r, model).run(EVA, agent, ToolLoopWork("research", "Find status pages."))
        return report.code

    assert rig(test_db, library, use) is None
    assert "earlier_findings" not in model.seen[0][0]["content"]
    assert "Today is" in model.seen[0][0]["content"]
    (said,) = lines(capsys, "past_findings_unreadable")
    assert said["code"] == "store.unavailable"


def _twice(
    test_db: ScratchDb, library: RoleLibrary, second: str, *, only_new: bool
) -> tuple[RunReport, list[str], list[str]]:
    """The same task on two days; the second run's report, the findings kept and each run's outcome."""
    model = ScriptedModel([SEARCH, READ, answer(PAGE, "Cachet has 40 stars [1]."), SEARCH, READ, second])

    async def use(r: Rig) -> tuple[RunReport, list[str], list[str]]:
        agent = await r.agent("research", switched_on=True)
        runner = _runner(r, model)
        work = ToolLoopWork("research", "Find status pages.", only_new=only_new)
        assert (await runner.run(EVA, agent, work)).findings == 1  # the first time it is always new
        r.clock.now += timedelta(days=1)
        report = await runner.run(EVA, agent, work)
        async with r.db.scoped(TENANT, EVA).connection() as conn:
            rows = await conn.fetch("SELECT outcome FROM agentzaaheen.runs ORDER BY started_at")
        return report, await _bodies(r), [row["outcome"] for row in rows]

    return rig(test_db, library, use)


def test_a_scheduled_run_does_not_save_the_same_finding_again(
    test_db: ScratchDb, library: RoleLibrary, capsys: pytest.CaptureFixture[str]
) -> None:
    same = answer(PAGE, "The stars Cachet has: 40 [1].")
    report, bodies, outcomes = _twice(test_db, library, same, only_new=True)
    assert (report.outcome, report.code, report.findings) == ("nothing_found", "run.nothing_new", 0)
    assert len(bodies) == 1
    assert outcomes == ["ok", "nothing_found"]
    (said,) = lines(capsys, "agent_findings_repeated")
    assert said["count"] == 1


def test_a_scheduled_run_saves_a_number_that_moved(test_db: ScratchDb, library: RoleLibrary) -> None:
    moved = answer(PAGE, "Cachet has 41 stars [1].")
    report, bodies, _ = _twice(test_db, library, moved, only_new=True)
    assert (report.outcome, report.code, report.findings) == ("ok", None, 1)
    assert len(bodies) == 2


def test_a_person_who_asks_twice_is_answered_twice(test_db: ScratchDb, library: RoleLibrary) -> None:
    same = answer(PAGE, "Cachet has 40 stars [1].")
    report, bodies, _ = _twice(test_db, library, same, only_new=False)
    assert (report.outcome, report.findings, len(bodies)) == ("ok", 1, 2)
