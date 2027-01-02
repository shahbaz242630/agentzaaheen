"""Agent quality batch 2 on the real database, runner and task worker (21 Dec 2026).

- One answer may keep several findings, each with its own kind, severity and sources.
- A P1 with no cited link is kept as P2, with a note.
- A declined task ends finished with the outcome ``declined`` (not a failure), its finding says why.
- The agent is told the tenant's own product name; one that cannot be read never stops the task.
"""

from __future__ import annotations

from uuid import UUID

import pytest

from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.runner.tool_loop import DECLINED_NOTE, ToolLoopWork
from agentzaaheen.core.store import (
    TASK_DECLINED,
    AgentTask,
    AgentTasks,
    StoreError,
    StoreErrorCode,
    TaskState,
)
from tests.integration.conftest import ScratchDb
from tests.integration.test_agent_mcp_tools import Rig, rig
from tests.integration.test_agent_quality_runs import PAGE, READ, SEARCH, _runner
from tests.integration.test_custom_mcp_calls import Answer
from tests.integration.test_dashboard_ask import ME, WORKSPACE, Switches, research_agent
from tests.integration.test_dashboard_ask import _workspaces as _workspaces  # noqa: PLC0414  # the same projects
from tests.integration.test_dashboard_ask import library as library  # noqa: PLC0414  # the same roles
from tests.integration.test_runner import EVA, TENANT
from tests.integration.test_tool_loop import PAGE as SERVER_PAGE
from tests.integration.test_tool_loop import SEARCH as SERVER_SEARCH
from tests.integration.test_tool_loop import ScriptedModel, findings
from tests.unit.test_log_door_lines import lines
from tools.dashboard_ask import LaptopAsk

TWO = (
    "```answer\n"
    f"title: Price cut\nkind: risk\nseverity: P2\nsources: {PAGE}\nThe price fell by a quarter [1].\n"
    "---\n"
    "title: Outage\nkind: incident\nseverity: P1\nsources: none\nThe status page was red this morning.\n"
    "```"
)
DECLINE = "```answer\ndeclined: Welcome emails are not analytics; the content-writer agent should do it.\n```"


def test_one_answer_keeps_several_findings_with_their_kind_and_severity(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([SEARCH, READ, TWO])

    async def use(r: Rig) -> tuple[object, list[tuple[str, str, str, str]]]:
        agent = await r.agent("research", switched_on=True)
        report = await _runner(r, model).run(EVA, agent, ToolLoopWork("research", "Watch the competitor."))
        rows = await findings(r)
        return report, sorted((f["title"], f["kind"], f["severity"], f["body"]) for f in rows)

    report, rows = rig(test_db, library, use)
    assert (report.outcome, report.findings, report.declined) == ("ok", 2, False)  # type: ignore[attr-defined]
    (outage, price) = rows
    assert price[:3] == ("Price cut", "risk", "P2")
    assert outage[:3] == ("Outage", "incident", "P2")  # P1 needs a cited link
    assert "Code keeps P1 only with a cited source link, so it stands as P2 here" in outage[3]


def test_a_declined_task_ends_finished_as_declined_with_its_reason(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([DECLINE])

    async def use(r: Rig) -> tuple[AgentTask, list[tuple[str, str, str]]]:
        agent = await research_agent(r)
        asking = LaptopAsk(Switches(r), model, r.library, clock=r.clock)
        await asking.ask(WORKSPACE, agent, "List three things a welcome email should include.", actor=ME)
        await asking.wait()
        (task,) = await AgentTasks(r.db.scoped(TENANT, EVA)).of_agent(agent)
        return task, [(f["title"], f["severity"], f["body"]) for f in await findings(r)]

    task, rows = rig(test_db, library, use)
    assert (task.state, task.outcome, task.code) == (TaskState.FINISHED, TASK_DECLINED, None)
    ((title, severity, body),) = rows
    assert title == "Declined: Welcome emails are not analytics; the content-writer agent should do it."
    assert severity == "P3"
    assert body.endswith(f"({DECLINED_NOTE})")
    assert "rests on" not in body  # a declined task claims nothing, so no source note


def test_the_agent_is_told_the_tenants_product_name(test_db: ScratchDb, library: RoleLibrary) -> None:
    model = ScriptedModel([SERVER_SEARCH, f"```answer\ntitle: Pages\nsources: {SERVER_PAGE}\nTwo [1].\n```"])

    async def product() -> str:
        return "Acme Helpers"

    async def use(r: Rig) -> UUID:
        agent = await research_agent(r)
        r.server.answer = Answer(f"See {SERVER_PAGE}.")
        asking = LaptopAsk(Switches(r), model, r.library, clock=r.clock, product=product)
        await asking.ask(WORKSPACE, agent, "Find status pages.", actor=ME)
        await asking.wait()
        return agent

    rig(test_db, library, use)
    assert model.seen[0][0]["content"].startswith("You are one agent of Acme Helpers,")


def test_a_product_name_that_cannot_be_read_never_stops_the_task(
    test_db: ScratchDb, library: RoleLibrary, capsys: pytest.CaptureFixture[str]
) -> None:
    model = ScriptedModel([SERVER_SEARCH, f"```answer\ntitle: Pages\nsources: {SERVER_PAGE}\nTwo [1].\n```"])

    async def product() -> str:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "the database is down")

    async def use(r: Rig) -> TaskState:
        agent = await research_agent(r)
        r.server.answer = Answer(f"See {SERVER_PAGE}.")
        asking = LaptopAsk(Switches(r), model, r.library, clock=r.clock, product=product)
        await asking.ask(WORKSPACE, agent, "Find status pages.", actor=ME)
        await asking.wait()
        (task,) = await AgentTasks(r.db.scoped(TENANT, EVA)).of_agent(agent)
        return task.state

    assert rig(test_db, library, use) is TaskState.FINISHED
    assert model.seen[0][0]["content"].startswith("You are one agent of this team,")
    (said,) = lines(capsys, "agent_product_name_unread")
    assert said["code"] == "store.unavailable"
