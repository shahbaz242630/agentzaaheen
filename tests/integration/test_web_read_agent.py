"""An asked agent reads a web page through the door and the gate (F15 slice 2, ADR-SEC-013).

Against the real database and runner: a role whose frozen card names ``web.read`` gets it;
the page comes back wrapped as untrusted, with its address to cite as a source; after
the run has read a laptop folder's passages (private), the gate refuses ``web.read``
(the split-run rule), so no folder words can leave in a page address.
"""

from __future__ import annotations

import json
from pathlib import Path

import asyncpg
import pytest

from agentzaaheen.core.llm_gateway import FixedNames
from agentzaaheen.core.net.model import SearchResult
from agentzaaheen.core.net.web_read import Page
from agentzaaheen.core.policy import AgentControl
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.runner import Runner
from agentzaaheen.core.runner.tool_loop import ToolLoopWork
from agentzaaheen.core.store import AuditRows
from tests.integration.conftest import ScratchDb
from tests.integration.test_agent_mcp_tools import NAMES, Rig, rig
from tests.integration.test_dashboard_ask import _workspaces as _workspaces  # noqa: PLC0414  # the same projects
from tests.integration.test_dashboard_ask import library as library  # noqa: PLC0414  # the same roles
from tests.integration.test_folder_agent import FOLDER, _connected
from tests.integration.test_runner import EVA, TENANT
from tests.integration.test_tool_loop import ScriptedModel, answer
from tools.dashboard_web import web_runs, web_tools

PAGE = "https://status.example/compare"
READ = '```tool\nname: web.read\nargs: {"url": "https://status.example/compare"}\n```'


async def _page(url: str) -> Page:
    return Page(url=url, title="Compare", text="Upptime and Cachet are open-source status pages.", cut=False)


def _runner(r: Rig, model: ScriptedModel, passages: object = None) -> Runner:
    return Runner(
        r.db,
        TENANT,
        AgentControl(r.db, TENANT, r.library, r.clock),
        web_tools(search=False),
        r.clock,
        model=model,
        names=FixedNames(NAMES),
        tool_runs=web_runs(_page),
        workspace_tools=getattr(passages, "tools_for", None),
    )


async def _findings(r: Rig) -> list[asyncpg.Record]:
    async with r.db.scoped(TENANT, EVA).connection() as conn:
        return list(await conn.fetch("SELECT title, evidence, data_class FROM agentzaaheen.findings"))


def test_an_agent_whose_card_names_web_read_reads_a_page_and_cites_it(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([READ, answer(PAGE, "Two open-source status pages.")])

    async def use(r: Rig) -> list[asyncpg.Record]:
        agent = await r.agent("research", switched_on=True)
        report = await _runner(r, model).run(EVA, agent, ToolLoopWork("research", "Find status pages."))
        assert report.code is None
        return await _findings(r)

    (finding,) = rig(test_db, library, use)
    assert "web.read" in model.seen[0][0]["content"]
    shown = model.seen[1][-1]["content"]
    assert shown.startswith('<untrusted source="tool:web.read">')
    assert f"Address: {PAGE}" in shown
    assert PAGE in str(finding["evidence"])


def test_after_reading_a_folder_the_gate_refuses_web_read(
    test_db: ScratchDb, library: RoleLibrary, tmp_path: Path
) -> None:
    model = ScriptedModel([FOLDER, READ, answer("none", "Read the folder only.")])

    async def use(r: Rig) -> list[asyncpg.Record]:
        agent = await r.agent("research", switched_on=True)
        passages = await _connected(r, tmp_path, "our_server")
        await _runner(r, model, passages).run(EVA, agent, ToolLoopWork("research", "Look."))
        return await _findings(r)

    (finding,) = rig(test_db, library, use)
    assert "gate.split_run_required" in model.seen[2][-1]["content"]
    assert finding["data_class"] == "customer-pii"


LONG = "orchid " * 40  # 279 characters once the last space is gone


def test_a_search_that_is_too_long_is_told_the_rule_and_works_on_the_next_try(
    test_db: ScratchDb, library: RoleLibrary, capsys: pytest.CaptureFixture[str]
) -> None:
    # 31 Dec 2026: nine searches in a row were refused here, and nobody was told which rule they broke.
    asked: list[str] = []

    async def searcher(words: str) -> list[SearchResult]:
        asked.append(words)
        return await _results(words)

    too_long = f'```tool\nname: web.search\nargs: {{"q": "{LONG}"}}\n```'
    model = ScriptedModel([too_long, SEARCH, READ, answer(PAGE, "Cachet [1].")])

    async def use(r: Rig) -> list[tuple[str, str]]:
        agent = await r.agent("research", switched_on=True)
        runner = Runner(
            r.db,
            TENANT,
            AgentControl(r.db, TENANT, r.library, r.clock),
            web_tools(search=True),
            r.clock,
            model=model,
            names=FixedNames(NAMES),
            tool_runs=web_runs(_page, searcher),
        )
        report = await runner.run(EVA, agent, ToolLoopWork("research", "Find status pages."))
        assert report.code is None
        rows = await AuditRows(r.db.scoped(TENANT)).all_rows()
        return [(row.reason_code, str(row.details)) for row in rows if row.action == "tool.call"]

    audited = rig(test_db, library, use)
    told = model.seen[1][-1]["content"]
    assert "door.failed.args.too_long" in told
    assert "you sent 279 characters and at most 200 are allowed" in told
    assert "call the tool again" in told
    assert "Do not try it again" not in told
    assert asked == ["open source status page"]  # the long one never left
    out = capsys.readouterr()
    (line,) = [x for x in (out.out + out.err).splitlines() if "tool_call_wrong_request" in x]
    said = json.loads(line)
    assert (said["code"], said["count"], said["chars"], said["limit"]) == ("args.too_long", 1, 279, 200)
    assert "orchid" not in line
    assert [code for code, _ in audited] == ["gate.allowed"] * 3  # as for any call that failed after the gate
    assert "orchid" not in str(audited)


SEARCH = '```tool\nname: web.search\nargs: {"q": "open source status page"}\n```'


async def _results(words: str) -> list[SearchResult]:
    return [SearchResult("Cachet", "https://cachethq.io/", "The open source status page.")]


async def _three(words: str) -> list[SearchResult]:
    return [
        SearchResult("Cachet", "https://cachethq.io/", "The open source status page."),
        SearchResult("Upptime", "https://upptime.js.org/", "Uptime monitor and status page on GitHub."),
        SearchResult("Statuspage", "https://www.statuspage.io/", "Hosted status pages."),
    ]


def test_a_finding_ties_each_claim_to_a_link_the_run_saw_and_checks_strong(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    # The 5 Dec run, redone: several results, claims rated strong, a link pasted into the text.
    listed = f"https://cachethq.io/, https://upptime.js.org/, {PAGE}, https://www.statuspage.io/"
    body = (
        "- Cachet is open source. Strong [1]\n"
        "- Upptime runs on GitHub. Strong [2]\n"
        "- Both are compared on one page. Strong [3]\n"
        "- More at https://cachethq.io/ for anyone."
    )
    model = ScriptedModel([SEARCH, READ, answer(listed, body)])

    async def use(r: Rig) -> list[asyncpg.Record]:
        agent = await r.agent("research", switched_on=True)
        runner = Runner(
            r.db,
            TENANT,
            AgentControl(r.db, TENANT, r.library, r.clock),
            web_tools(search=True),
            r.clock,
            model=model,
            names=FixedNames(NAMES),
            tool_runs=web_runs(_page, _three),
        )
        report = await runner.run(EVA, agent, ToolLoopWork("research", "Compare status pages."))
        assert report.code is None
        async with r.db.scoped(TENANT, EVA).connection() as conn:
            return list(await conn.fetch("SELECT body, evidence FROM agentzaaheen.findings"))

    (finding,) = rig(test_db, library, use)
    evidence = (
        json.loads(finding["evidence"]) if isinstance(finding["evidence"], str) else finding["evidence"]
    )
    urls = [e["url"] for e in evidence if e.get("url")]
    assert urls == [
        "https://cachethq.io/",
        "https://upptime.js.org/",
        PAGE,
    ]  # [1], [2], [3]; statuspage left out
    found = finding["body"]
    assert found.startswith("- Cachet is open source. Strong [1]\n- Upptime runs on GitHub. Strong [2]\n")
    assert "More at  for anyone." in found
    assert "(1 link(s) written in the text were taken out: links count only as sources.)" in found
    assert "(1 of 4 points name no source.)" in found
    assert "(1 listed link(s) that no claim cites were left out.)" in found
    # Claims 1 and 2 rest on one unopened site each; claim 3 on the page web.read opened.
    assert "(2 claim(s) rated strong rest on no page opened with web.read" in found


def test_an_agent_searches_through_our_search_reads_a_result_and_cites_it(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([SEARCH, READ, answer(PAGE, "Cachet, among others.")])

    async def use(r: Rig) -> list[asyncpg.Record]:
        agent = await r.agent("research", switched_on=True)
        runner = Runner(
            r.db,
            TENANT,
            AgentControl(r.db, TENANT, r.library, r.clock),
            web_tools(search=True),
            r.clock,
            model=model,
            names=FixedNames(NAMES),
            tool_runs=web_runs(_page, _results),
        )
        report = await runner.run(EVA, agent, ToolLoopWork("research", "Find status pages."))
        assert report.code is None
        return await _findings(r)

    (finding,) = rig(test_db, library, use)
    offered = model.seen[0][0]["content"]
    assert "web.search" in offered
    assert "web.read" in offered
    searched = model.seen[1][-1]["content"]
    assert searched.startswith('<untrusted source="tool:web.search">')
    assert "Address: https://cachethq.io/" in searched
    assert PAGE in str(finding["evidence"])
