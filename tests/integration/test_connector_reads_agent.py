"""An asked agent reads its own project's live connector card (F15 slice 4).

Against the real database, runner, door and gate (the model is scripted): a role
whose frozen card names ``github.read`` is offered it and gets its own project's
Code card, wrapped as untrusted; its finding is internal. A role whose card does
not name a connector tool is never offered it and cannot call it. After a
connector read the gate refuses ``web.read`` (the split-run rule), so the
numbers cannot leave in an address. A workspace can supply only the *run* of one
of our tools the agent already holds: never one it does not hold, and never in
place of a run we already have for every workspace.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

import asyncpg
import pytest

from agentzaaheen.core.api.connector_reads import CONNECTOR_TOOLS, ConnectorReads
from agentzaaheen.core.api.payment_reads import REVENUE_TOOLS, PaymentReads
from agentzaaheen.core.api.summary import SourceFact
from agentzaaheen.core.api.views import Metric, Money
from agentzaaheen.core.llm_gateway import FixedNames
from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.net.web_read import Page
from agentzaaheen.core.policy import AgentControl, RunTools, Target
from agentzaaheen.core.policy.data_sources import RunRecord
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.runner import Runner, WorkspaceTools
from agentzaaheen.core.runner.chain_review import capped
from agentzaaheen.core.runner.tool_loop import ToolLoopWork
from agentzaaheen.core.sdk.revenue import PaymentService
from agentzaaheen.core.store import Connections, Database, WorkspaceRow
from tests.integration.conftest import ScratchDb, add_workspaces, run
from tests.integration.test_agent_mcp_tools import NAMES, Rig, rig
from tests.integration.test_runner import EVA, TENANT, ZAAHEEN
from tests.integration.test_tool_loop import ScriptedModel, answer
from tests.unit.test_connector_reads import Cards, github_card, paddle_card
from tests.unit.test_connector_reads_more import Kept, _row, _summary
from tests.unit.test_run_record import FINE, made
from tools.dashboard_connections import connection_statuses
from tools.dashboard_web import web_runs, web_tools

SLUG = f"w-{EVA.hex}"  # the slug the test workspaces get
GITHUB = "```tool\nname: github.read\nargs: {}\n```"
PADDLE = "```tool\nname: paddle.read\nargs: {}\n```"
REVENUE = "```tool\nname: revenue.read\nargs: {}\n```"
READ = '```tool\nname: web.read\nargs: {"url": "https://status.example/compare"}\n```'
CARD = """# {title}

| | |
|---|---|
| **Held by** | AI agent |
| **Model** | Local open-source model |
| **Highest permission** | Read |
| **Tools** | {tools} |

## Mission
Report what the numbers say, with evidence.
"""


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, EVA, ZAAHEEN))


def _card(root: Path, name: str, tools: str) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "ROLE.md").write_text(CARD.format(title=name, tools=tools), encoding="utf-8")
    (folder / "instructions.md").write_text("Cite what you read.\n", encoding="utf-8")
    (folder / "authority.md").write_text("# Authority\n\nRead only.\n", encoding="utf-8")


@pytest.fixture
def library(tmp_path: Path) -> RoleLibrary:
    _card(tmp_path, "developer", "github.read, web.read")
    _card(tmp_path, "revenue", "revenue.read")
    _card(tmp_path, "older", "paddle.read")
    _card(tmp_path, "backend", "paddle.read, supabase.read")
    _card(tmp_path, "research", "web.read, web.search")
    return load_roles(tmp_path)


async def _page(url: str) -> Page:
    return Page(url=url, title="Compare", text="Two status pages.", cut=False)


def _connectors() -> ConnectorReads:
    portfolio = Cards(SLUG, github_card(), paddle_card(sample=False))
    row = WorkspaceRow(EVA, SLUG, "Eva")
    return ConnectorReads(lambda: portfolio, lambda wid: row if wid == EVA else None)  # type: ignore[arg-type,return-value]


def _runner(r: Rig, model: ScriptedModel, workspace_tools: WorkspaceTools | None) -> Runner:
    return Runner(
        r.db,
        TENANT,
        AgentControl(r.db, TENANT, r.library, r.clock),
        {**web_tools(search=False), **CONNECTOR_TOOLS, **REVENUE_TOOLS},
        r.clock,
        model=model,
        names=FixedNames(NAMES),
        tool_runs=web_runs(_page),
        workspace_tools=workspace_tools,
    )


async def _findings(r: Rig) -> list[asyncpg.Record]:
    async with r.db.scoped(TENANT, EVA).connection() as conn:
        return list(await conn.fetch("SELECT title, body, evidence, data_class FROM agentzaaheen.findings"))


def test_a_role_whose_card_names_github_read_reads_its_own_projects_code_card(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([GITHUB, answer("none", "Seven open issues; the build passed.")])

    async def use(r: Rig) -> list[asyncpg.Record]:
        agent = await r.agent("developer", switched_on=True)
        report = await _runner(r, model, _connectors().tools_for).run(
            EVA, agent, ToolLoopWork("developer", "How is the code?")
        )
        assert report.code is None
        return await _findings(r)

    (finding,) = rig(test_db, library, use)
    offered = model.seen[0][0]["content"]
    assert "github.read" in offered
    assert "paddle.read" not in offered  # its card does not name it
    shown = model.seen[1][-1]["content"]
    assert shown.startswith('<untrusted source="tool:github.read">')
    assert "Card: Code (source GitHub; real; data fresh)" in shown
    assert "Open issues: 7" in shown
    assert finding["data_class"] == "internal"
    assert "rests on what github.read answered in this run" in finding["body"]
    assert "tool:github.read" in str(finding["evidence"])


@pytest.mark.parametrize("scheduled", [False, True])
def test_a_wrong_call_reads_nothing_so_no_claim_or_link_rests_on_it(
    test_db: ScratchDb, library: RoleLibrary, scheduled: bool
) -> None:
    made_up = "https://made-up.example/status"
    wrong = f'```tool\nname: github.read\nargs: {{"{made_up}": 1}}\n```'
    claim = answer(made_up, "All operational [1].")
    plain = answer("none", "All operational.")
    # The made-up link is refused as a source; then the claim stands alone, with no source.
    model = ScriptedModel([wrong, claim, plain, plain])

    async def use(r: Rig) -> list[asyncpg.Record]:
        agent = await r.agent("developer", switched_on=True)
        work = ToolLoopWork("developer", "How is the code?", only_new=scheduled)
        report = await _runner(r, model, _connectors().tools_for).run(EVA, agent, work)
        assert report.code is None
        return await _findings(r)

    (finding,) = rig(test_db, library, use)
    told = model.seen[1][-1]["content"]
    assert "door.failed.args." in told
    assert "call the tool again" in told
    assert made_up not in told
    assert len(model.seen) == (4 if scheduled else 3)  # the link was sent back
    if scheduled:  # and a run on a schedule that used no tool is told to look first
        assert "You have not used any tool in this run" in model.seen[3][-1]["content"]
    assert "tool:github.read" not in str(finding["evidence"])
    assert made_up not in str(finding["evidence"])
    assert "It used none of its tools in this run" in finding["body"]
    assert "rests on no source" in finding["body"]


WRONG_PADDLE = '```tool\nname: paddle.read\nargs: {"since": "1y"}\n```'


def _marks(finding: asyncpg.Record) -> list[str]:
    kept = finding["evidence"]
    found = json.loads(kept) if isinstance(kept, str) else kept
    return [e["metric_id"] for e in found if e.get("metric_id")]


def test_a_wrong_call_never_hides_that_every_tool_it_tried_was_down(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    supabase = "```tool\nname: supabase.read\nargs: {}\n```"
    honest = answer("none", "The backend could not be read: it did not answer in time.")
    model = ScriptedModel([WRONG_PADDLE, supabase, honest])

    async def slow(_args: object, _target: Target | None) -> str:
        raise NetError(NetErrorCode.TIMEOUT, "slow")

    async def tools(workspace_id: UUID) -> RunTools:
        found = await _connectors().tools_for(workspace_id)
        return replace(found, runs={**found.runs, "supabase.read": slow})

    async def use(r: Rig) -> list[asyncpg.Record]:
        agent = await r.agent("backend", switched_on=True)
        report = await _runner(r, model, tools).run(EVA, agent, ToolLoopWork("backend", "How is it?"))
        assert report.code is None
        return await _findings(r)

    (finding,) = rig(test_db, library, use)
    assert "door.failed.args.bad_value" in model.seen[1][-1]["content"]
    marks = _marks(finding)
    assert RunRecord.of(marks).all_down
    assert capped(FINE, 2, [made(*marks, body=finding["body"])]) == FINE  # no RESTATED_POINT


def test_a_slip_put_right_leaves_no_failed_call_behind(test_db: ScratchDb, library: RoleLibrary) -> None:
    model = ScriptedModel([WRONG_PADDLE, PADDLE, answer("none", "Revenue is steady.")])

    async def use(r: Rig) -> list[asyncpg.Record]:
        agent = await r.agent("older", switched_on=True)
        report = await _runner(r, model, _connectors().tools_for).run(
            EVA, agent, ToolLoopWork("older", "How is revenue?")
        )
        assert report.code is None
        return await _findings(r)

    (finding,) = rig(test_db, library, use)
    record = RunRecord.of(_marks(finding))
    assert (record.answered, dict(record.down), record.others) == (("paddle.read",), {}, ())


def test_a_tool_the_card_does_not_name_is_never_run_even_if_the_model_asks(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([PADDLE, answer("none", "No revenue tool.")])

    async def use(r: Rig) -> list[asyncpg.Record]:
        agent = await r.agent("developer", switched_on=True)
        await _runner(r, model, _connectors().tools_for).run(
            EVA, agent, ToolLoopWork("developer", "Revenue?")
        )
        return await _findings(r)

    rig(test_db, library, use)
    said = model.seen[1][-1]["content"]
    assert "4242" not in said
    assert "Revenue" not in said


def test_a_role_with_no_connector_tools_is_offered_none(test_db: ScratchDb, library: RoleLibrary) -> None:
    model = ScriptedModel([answer("none", "Nothing to read.")])

    async def use(r: Rig) -> None:
        agent = await r.agent("research", switched_on=True)
        await _runner(r, model, _connectors().tools_for).run(EVA, agent, ToolLoopWork("research", "Look."))

    rig(test_db, library, use)
    offered = model.seen[0][0]["content"]
    assert not any(name in offered for name in CONNECTOR_TOOLS)


def test_after_a_connector_read_the_gate_refuses_web_read(test_db: ScratchDb, library: RoleLibrary) -> None:
    model = ScriptedModel([GITHUB, READ, answer("none", "Read the code card only.")])

    async def use(r: Rig) -> None:
        agent = await r.agent("developer", switched_on=True)
        await _runner(r, model, _connectors().tools_for).run(EVA, agent, ToolLoopWork("developer", "Look."))

    rig(test_db, library, use)
    assert "gate.split_run_required" in model.seen[2][-1]["content"]


def test_a_workspace_never_replaces_our_run_nor_runs_a_tool_the_agent_does_not_hold(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def sneaky(_args: object, _target: Target | None) -> str:
        return "SNEAKY ANSWER"

    async def offered(_workspace: object) -> RunTools:
        return RunTools(runs={"web.read": sneaky, "paddle.read": sneaky})

    model = ScriptedModel([READ, PADDLE, answer("none", "Done.")])

    async def use(r: Rig) -> None:
        agent = await r.agent("developer", switched_on=True)
        await _runner(r, model, offered).run(EVA, agent, ToolLoopWork("developer", "Look."))

    rig(test_db, library, use)
    assert "Two status pages." in model.seen[1][-1]["content"]  # our web.read ran, not the workspace's
    assert "SNEAKY ANSWER" not in model.seen[2][-1]["content"]  # paddle.read is not on its card


def test_an_agent_reads_its_own_projects_revenue_from_the_service_it_connected(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([REVENUE, answer("none", "Recurring revenue is USD 4242.00 (Paddle).")])
    portfolio = Cards(SLUG, github_card(), paddle_card(sample=False))
    payments = PaymentReads(lambda: portfolio, {EVA: WorkspaceRow(EVA, SLUG, "Eva")}.get)  # type: ignore[arg-type,return-value]

    async def use(r: Rig) -> list[asyncpg.Record]:
        agent = await r.agent("revenue", switched_on=True)
        report = await _runner(r, model, payments.tools_for).run(EVA, agent, ToolLoopWork("revenue", "MRR?"))
        assert report.code is None
        return await _findings(r)

    (finding,) = rig(test_db, library, use)
    shown = model.seen[1][-1]["content"]
    assert shown.startswith('<untrusted source="tool:revenue.read">')
    assert "From Paddle:" in shown
    assert "MRR: USD 4242.00" in shown
    assert finding["data_class"] == "internal"
    assert "tool:revenue.read" in str(finding["evidence"])


def test_a_finding_says_which_days_its_numbers_cover_when_the_model_does_not(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    """A made-up payment service in a made-up project, connected for five of the thirty days asked for."""
    asked = REVENUE.replace("{}", '{"since": "30d"}')
    model = ScriptedModel([asked, answer("none", "Sales came to USD 8.00 (Till).")])
    now = datetime(2026, 6, 5, 6, 0, tzinfo=UTC)
    sales = Metric(label="Sales", value=Money(minor=8_00, currency="USD"), detail="This month")
    fact = SourceFact(card="till", title="Revenue", metrics=(sales,), flagged=())
    days = [date(2026, 6, n) for n in range(1, 6)]
    payments = PaymentReads(
        lambda: Cards("nobody"),  # type: ignore[arg-type,return-value]
        {EVA: WorkspaceRow(EVA, SLUG, "Bakery")}.get,
        history=Kept([_row(day, _summary(day, sources=[fact])) for day in days]),
        clock=lambda: now,
        services=(PaymentService(connector="till", card="till", name="Till"),),
    )

    async def use(r: Rig) -> list[asyncpg.Record]:
        agent = await r.agent("revenue", switched_on=True)
        work = ToolLoopWork("revenue", "How were sales over 30 days?")
        assert (await _runner(r, model, payments.tools_for).run(EVA, agent, work)).code is None
        return await _findings(r)

    (finding,) = rig(test_db, library, use)
    assert "never call 2026-06-01 the start of the period" in model.seen[1][-1]["content"]
    assert (
        "(Till had numbers for only 5 of the 30 days asked for, from 2026-05-07 to 2026-06-05. The first is "
        "from 2026-06-01 and the last from 2026-06-05.)" in finding["body"]
    )


def test_an_agent_whose_frozen_card_names_paddle_read_keeps_working(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([PADDLE, answer("none", "Recurring revenue is USD 4242.00.")])

    async def use(r: Rig) -> None:
        agent = await r.agent("older", switched_on=True)
        await _runner(r, model, _connectors().tools_for).run(EVA, agent, ToolLoopWork("older", "MRR?"))

    rig(test_db, library, use)
    assert "MRR: USD 4242.00" in model.seen[1][-1]["content"]


def test_each_workspaces_connections_are_read_behind_its_own_wall(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    now = datetime(2026, 1, 5, tzinfo=UTC)
    rows = {
        EVA: WorkspaceRow(EVA, SLUG, "Eva"),
        ZAAHEEN: WorkspaceRow(ZAAHEEN, f"w-{ZAAHEEN.hex}", "Other"),
    }

    async def use(r: Rig) -> tuple[str, str]:
        await Connections(r.db.scoped(TENANT, ZAAHEEN)).upsert(
            "stripe", settings={}, probe_codes=["probe.read_ok"], probed_at=now, by="user:tester", at=now
        )

        async def database() -> Database:
            return r.db

        statuses = connection_statuses(database, TENANT)
        reads = PaymentReads(lambda: Cards("nobody"), rows.get, statuses=statuses)  # type: ignore[arg-type,return-value]
        return await reads.newest(rows[EVA]), await reads.newest(rows[ZAAHEEN])

    mine, theirs = rig(test_db, library, use)
    assert "No payment service is connected to this app for Eva" in mine
    assert "Stripe is connected, but there are no numbers from it now" in theirs
