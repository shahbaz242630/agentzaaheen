"""An asked agent reads a web page through the door and the gate (F15 slice 2, ADR-SEC-013).

Against the real database and runner: a role whose frozen card names ``web.read`` gets it;
the page comes back wrapped as untrusted, with its address to cite as a source; after
the run has read a laptop folder's passages (private), the gate refuses ``web.read``
(the split-run rule), so no folder words can leave in a page address.
"""

from __future__ import annotations

from pathlib import Path

import asyncpg

from agentzaaheen.core.llm_gateway import FixedNames
from agentzaaheen.core.net.model import SearchResult
from agentzaaheen.core.net.web_read import Page
from agentzaaheen.core.policy import AgentControl
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.runner import Runner
from agentzaaheen.core.runner.tool_loop import ToolLoopWork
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


SEARCH = '```tool\nname: web.search\nargs: {"q": "open source status page"}\n```'


async def _results(words: str) -> list[SearchResult]:
    return [SearchResult("Cachet", "https://cachethq.io/", "The open source status page.")]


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
