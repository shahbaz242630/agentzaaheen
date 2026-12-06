"""Giving an agent a custom MCP tool, and the tool in a real run (ADR-SEC-011, F20 slice 3b-1b).

Real database, real passkey (SoftAuthenticator), real runner and gate; the MCP
server is a fake. A tool is given tool by tool, signed with Windows Hello for
exactly that agent, tool and approved list; it counts only while its server is
approved with the same list and tick; an acting tool needs a role that may act;
an agent has at most 6. In a run, a given read tool goes through the door, the
gate and the caller, and comes back untrusted; a given acting tool becomes a
proposal. Every call is kept as a record, so the limits outlive a restart.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import pytest

from agentzaaheen.core.api.agents import DashboardAgents, GiveToolIn, ToolIn
from agentzaaheen.core.broker import SealedSlot
from agentzaaheen.core.llm_gateway import FixedNames, KnownNames
from agentzaaheen.core.net import NetError, NetErrorCode, check_mcp_url
from agentzaaheen.core.policy import (
    AgentControl,
    AgentMcpTools,
    AgentVerdict,
    Channel,
    CustomMcpControl,
    GiveVerdict,
    Giving,
    McpCaller,
    McpCallVerdict,
    PasskeyApprovals,
    RegistryControl,
    Target,
)
from agentzaaheen.core.policy import custom_mcp_calls as calls_module
from agentzaaheen.core.policy.agent_mcp_tools import TARGET_KIND
from agentzaaheen.core.policy.custom_mcp import KEY_NAME, key_connector
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.runner import Runner, RunTicket
from agentzaaheen.core.runner.door import ToolAnswer, wrapped
from agentzaaheen.core.sdk import DataClass, SourceError, ToolLevel, Trust
from agentzaaheen.core.store import (
    AgentMcpToolRows,
    AuditRows,
    Database,
    FailureCount,
    GivenMcpTool,
    McpCallRows,
    StoreError,
    StoreErrorCode,
    WorkspaceRow,
)
from agentzaaheen.core.vault import CredentialSlot
from tests.fixtures.name_prints import PRINTER
from tests.fixtures.principals import MEMBER, OWNER, VIEWER
from tests.fixtures.soft_authenticator import SoftAuthenticator
from tests.integration.conftest import ScratchDb, add_workspaces, connect_as, open_db, run
from tests.integration.test_claude_key import RING
from tests.integration.test_custom_mcp_approval import PRINT, URL, FakeTester, Found, Tool
from tests.integration.test_custom_mcp_calls import Answer, Server
from tests.integration.test_passkey_approvals import CODE, SITE, enrol, registry
from tests.integration.test_policy_agents import ME
from tests.integration.test_runner import EVA, NOW, TENANT, ZAAHEEN, Clock, FakeAgent, _hello
from tests.unit.test_registry_roles import pack

pytestmark = pytest.mark.usefixtures("acting_owner")  # dashboard parts called outside a request

OTHER_PRINT = "e" * 64
SEVEN = tuple(Tool(f"tool{i}", f"Tool {i}.") for i in range(7))
NAMES = KnownNames.of(["Grace Hopper"], PRINTER)
WORKSPACE = WorkspaceRow(EVA, "eva", "Eva")


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, EVA, ZAAHEEN))


@pytest.fixture
def library(tmp_path: Path) -> RoleLibrary:
    pack(tmp_path, "monitoring")
    pack(tmp_path, "ops", permission="Act")
    return load_roles(tmp_path)


@dataclass
class Rig:
    db: Database
    library: RoleLibrary
    mcp: CustomMcpControl
    tools: AgentMcpTools
    caller: McpCaller
    tester: FakeTester
    server: Server
    clock: Clock
    device: SoftAuthenticator
    slot: Callable[[UUID], SealedSlot]

    async def approve(
        self, name: str = "example", read_only: Sequence[str] = ("search",), found: Found | None = None
    ) -> UUID:
        """Add, test and approve a server (by default: search reads, send acts). Its id."""
        found = found or Found()
        self.tester.answer = found
        me = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": self.clock()}
        await self.mcp.add(name, URL, **me)  # type: ignore[arg-type]
        await self.mcp.test(name, **me)  # type: ignore[arg-type]
        self.clock.now += timedelta(seconds=1)
        options = await self.mcp.approve_options(name, found.fingerprint, read_only)
        signed = self.device.sign(options)
        await self.mcp.approve(name, found.fingerprint, read_only, signed, now=self.clock(), principal=OWNER)
        return next(s.id for s in await self.mcp.servers() if s.name == name)

    async def agent(self, role: str = "monitoring", *, switched_on: bool = False) -> UUID:
        rules = AgentControl(self.db, TENANT, self.library, lambda: NOW)
        assert await rules.give(EVA, role, **ME) is AgentVerdict.DONE
        (view,) = [v for v in (await rules.view(EVA)).agents if v.agent.role_id == role]
        if switched_on:
            await rules.set_workspace(EVA, enabled=True, cap_minor=1000, **ME, step_up_at=_hello(1))
            await rules.set_agent(
                EVA, view.agent.agent_id, enabled=True, cap_minor=500, **ME, step_up_at=_hello(2)
            )
        return view.agent.agent_id

    async def give(
        self, agent: UUID, server: UUID, tool: str = "search", *, fingerprint: str = PRINT, sign: bool = True
    ) -> GiveVerdict:
        giving = Giving(agent, server, tool, fingerprint)
        self.clock.now += timedelta(seconds=1)
        signed = self.device.sign(await self.tools.give_options(giving)) if sign else None
        return await self.tools.give(EVA, giving, signed, principal=OWNER)


def rig[T](test_db: ScratchDb, library: RoleLibrary, use: Callable[[Rig], Awaitable[T]]) -> T:
    async def body() -> T:
        clock, device = Clock(), SoftAuthenticator()
        async with open_db(test_db.app_url) as db:
            passkeys = PasskeyApprovals(
                db, TENANT, RegistryControl(db, TENANT, registry()), SITE, enrol_code=CODE, clock=clock
            )
            await enrol(passkeys, device)

            def slot(server_id: UUID, db: Database = db) -> SealedSlot:
                where = CredentialSlot(
                    tenant_id=TENANT,
                    project_id=EVA,
                    connector=key_connector(server_id),
                    name=KEY_NAME,
                    environment="production",
                )
                return SealedSlot(db.scoped(TENANT, EVA), RING, where, access="read_write")

            tester = FakeTester()
            mcp = CustomMcpControl(
                db,
                TENANT,
                taken=(),
                check_address=check_mcp_url,
                tester=tester,
                keys=slot,
                key_workspace=EVA,
                passkeys=passkeys,
            )
            server = Server()
            caller = McpCaller(
                db,
                TENANT,
                keys=slot,
                names=FixedNames(NAMES),
                lister=server.lister,
                calling=server.calling,
                clock=clock,
            )
            tools = AgentMcpTools(db, TENANT, passkeys=passkeys, caller=caller, clock=clock)
            return await use(Rig(db, library, mcp, tools, caller, tester, server, clock, device, slot))

    return run(body())


def audited(test_db: ScratchDb, action: str) -> list[tuple[str, str, str]]:
    async def body() -> list[tuple[str, str, str]]:
        async with open_db(test_db.app_url) as db:
            rows = await AuditRows(db.scoped(TENANT)).all_rows()
        return [(str(r.outcome), r.reason_code, str(r.details)) for r in rows if r.action == action]

    return run(body())


# ---- giving, signed with Windows Hello


def test_a_read_tool_is_given_once_signed_for_exactly_it(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> tuple[list[GiveVerdict], tuple[object, ...]]:
        server = await r.approve()
        agent = await r.agent()
        unsigned = await r.give(agent, server, sign=False)
        signed_for_send = r.device.sign(await r.tools.give_options(Giving(agent, server, "send", PRINT)))
        wrong = await r.tools.give(
            EVA, Giving(agent, server, "search", PRINT), signed_for_send, principal=OWNER
        )
        done = await r.give(agent, server)
        again = await r.give(agent, server)
        (seen,) = await r.tools.given(EVA)
        return [unsigned, wrong, done, again], (
            seen.agent_id == agent,
            seen.server,
            seen.tool,
            seen.level,
            seen.live,
        )

    verdicts, seen = rig(test_db, library, use)
    assert verdicts == [
        GiveVerdict.NEEDS_PASSKEY,
        GiveVerdict.PASSKEY_FAILED,
        GiveVerdict.DONE,
        GiveVerdict.ALREADY_GIVEN,
    ]
    assert seen == (True, "example", "search", "read", True)
    outcomes = [(o, code) for o, code, _ in audited(test_db, "agent_tools.give")]
    assert ("allow", "agent_tools.done") in outcomes
    assert ("deny", "agent_tools.needs_passkey") in outcomes


def test_a_signature_is_good_once(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[GiveVerdict]:
        server = await r.approve()
        agent = await r.agent()
        giving = Giving(agent, server, "search", PRINT)
        signed = r.device.sign(await r.tools.give_options(giving))
        first = await r.tools.give(EVA, giving, signed, principal=OWNER)
        await r.tools.take(EVA, giving, principal=OWNER)
        return [first, await r.tools.give(EVA, giving, signed, principal=OWNER)]

    assert rig(test_db, library, use) == [GiveVerdict.DONE, GiveVerdict.PASSKEY_FAILED]


def test_an_acting_tool_needs_a_role_that_may_act(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[GiveVerdict]:
        server = await r.approve()
        reader, actor = await r.agent("monitoring"), await r.agent("ops")
        return [await r.give(reader, server, "send"), await r.give(actor, server, "send")]

    assert rig(test_db, library, use) == [GiveVerdict.ABOVE_PERMISSION, GiveVerdict.DONE]


def test_only_a_tool_of_an_approved_list_can_be_given(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[GiveVerdict]:
        server = await r.approve()
        agent = await r.agent()
        stale = await r.give(agent, server, fingerprint=OTHER_PRINT)
        unknown_tool = await r.give(agent, server, "delete_everything")
        unknown_server = await r.give(agent, uuid4())
        unknown_agent = await r.give(uuid4(), server)
        await r.mcp.switch_off("example", principal=OWNER, channel=Channel.DASHBOARD, now=r.clock())
        switched_off = await r.give(agent, server)
        return [stale, unknown_tool, unknown_server, unknown_agent, switched_off]

    assert rig(test_db, library, use) == [
        GiveVerdict.NOT_APPROVED,
        GiveVerdict.UNKNOWN_TOOL,
        GiveVerdict.UNKNOWN_SERVER,
        GiveVerdict.UNKNOWN_AGENT,
        GiveVerdict.NOT_APPROVED,
    ]


def test_an_agent_has_at_most_six(test_db: ScratchDb, library: RoleLibrary) -> None:
    found = Found(tools=SEVEN, fingerprint=OTHER_PRINT)

    async def use(r: Rig) -> list[GiveVerdict]:
        server = await r.approve(read_only=[t.name for t in SEVEN], found=found)
        agent = await r.agent()
        return [await r.give(agent, server, t.name, fingerprint=OTHER_PRINT) for t in SEVEN]

    assert rig(test_db, library, use) == [GiveVerdict.DONE] * 6 + [GiveVerdict.FULL]


def test_two_tools_with_the_same_gate_name_are_not_both_given(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    found = Found(tools=(Tool("search", "One."), Tool("Search", "Two.")), fingerprint=OTHER_PRINT)

    async def use(r: Rig) -> list[GiveVerdict]:
        server = await r.approve(read_only=("search", "Search"), found=found)
        agent = await r.agent()
        return [
            await r.give(agent, server, "search", fingerprint=OTHER_PRINT),
            await r.give(agent, server, "Search", fingerprint=OTHER_PRINT),
        ]

    assert rig(test_db, library, use) == [GiveVerdict.DONE, GiveVerdict.NAME_CLASH]


def test_taking_a_tool_away_needs_no_passkey(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[object]:
        server = await r.approve()
        agent = await r.agent()
        await r.give(agent, server)
        giving = Giving(agent, server, "search", "")
        return [
            await r.tools.take(EVA, giving, principal=OWNER),
            await r.tools.take(EVA, giving, principal=OWNER),
            await r.tools.given(EVA),
        ]

    assert rig(test_db, library, use) == [GiveVerdict.DONE, GiveVerdict.NOT_GIVEN, []]
    assert [code for _, code, _ in audited(test_db, "agent_tools.take")] == [
        "agent_tools.done",
        "agent_tools.not_given",
    ]


def test_approving_again_means_giving_again(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[object]:
        server = await r.approve()
        agent = await r.agent()
        await r.give(agent, server)
        me = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": r.clock()}
        await r.mcp.switch_off("example", **me)  # type: ignore[arg-type]
        r.clock.now += timedelta(seconds=1)
        options = await r.mcp.approve_options("example", PRINT, ())  # search now acts
        await r.mcp.approve("example", PRINT, (), r.device.sign(options), now=r.clock(), principal=OWNER)
        (lapsed,) = await r.tools.given(EVA)
        refused = await r.give(agent, server)  # a read-only role cannot take the acting tool
        return [lapsed.live, refused]

    assert rig(test_db, library, use) == [False, GiveVerdict.ABOVE_PERMISSION]


def test_a_lapsed_tool_is_replaced_when_given_again(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[object]:
        server = await r.approve()
        agent = await r.agent()
        await r.give(agent, server)
        me = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": r.clock()}
        await r.mcp.switch_off("example", **me)  # type: ignore[arg-type]
        r.tester.answer = Found(fingerprint=OTHER_PRINT)  # the same names, other words: a new list
        await r.mcp.test("example", **me)  # type: ignore[arg-type]
        r.clock.now += timedelta(seconds=1)
        options = await r.mcp.approve_options("example", OTHER_PRINT, ("search",))
        await r.mcp.approve(
            "example", OTHER_PRINT, ("search",), r.device.sign(options), now=r.clock(), principal=OWNER
        )
        lapsed = [g.live for g in await r.tools.given(EVA)]
        again = await r.give(agent, server, fingerprint=OTHER_PRINT)
        return [lapsed, again, [g.live for g in await r.tools.given(EVA)]]

    assert rig(test_db, library, use) == [[False], GiveVerdict.DONE, [True]]


def test_a_removed_server_shows_as_gone(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> tuple[str | None, bool]:
        server = await r.approve()
        agent = await r.agent()
        await r.give(agent, server)
        await r.mcp.remove("example", principal=OWNER, channel=Channel.DASHBOARD, now=r.clock())
        (gone,) = await r.tools.given(EVA)
        return gone.server, gone.live

    assert rig(test_db, library, use) == (None, False)


def test_the_choices_are_every_tool_of_every_approved_server(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> list[tuple[str, str, str, str | None]]:
        await r.approve()
        me = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": r.clock()}
        await r.mcp.add("only-asked", URL, **me)  # type: ignore[arg-type]
        return [(c.server, c.tool, c.level, c.gate_name) for c in await r.tools.choices()]

    assert rig(test_db, library, use) == [
        ("example", "search", "read", "mcp.example.search"),
        ("example", "send", "act", "mcp.example.send"),
    ]


# ---- the database holds the same rules


async def _insert(conn: asyncpg.Connection, agent: UUID, server: UUID, **change: object) -> None:
    row: dict[str, object] = {
        "tool": "search",
        "level": "read",
        "fingerprint": PRINT,
        "given_by": "user:chairman",
        "step_up_at": NOW,
    }
    row.update(change)
    await conn.execute(
        "INSERT INTO agentzaaheen.agent_mcp_tools (tenant_id, project_id, agent_id, server_id, tool, level,"
        " fingerprint, given_by, given_at, step_up_at) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)",
        TENANT,
        EVA,
        agent,
        server,
        row["tool"],
        row["level"],
        row["fingerprint"],
        row["given_by"],
        NOW,
        row["step_up_at"],
    )


@pytest.mark.parametrize(
    "change",
    [
        {"level": "act"},  # search was ticked "only reads"
        {"tool": "send", "level": "read"},  # send acts
        {"tool": "nothing"},
        {"fingerprint": OTHER_PRINT},
        {"given_by": "system:agent"},
        {"step_up_at": None},
    ],
)
def test_the_database_refuses_a_giving_the_rules_would_refuse(
    test_db: ScratchDb, library: RoleLibrary, change: dict[str, object]
) -> None:
    async def use(r: Rig) -> tuple[UUID, UUID]:
        return await r.approve(), await r.agent()

    server, agent = rig(test_db, library, use)

    async def body() -> None:
        conn = await connect_as(test_db.app_url, TENANT, EVA)
        try:
            await _insert(conn, agent, server)  # the right one goes in
            await conn.execute("DELETE FROM agentzaaheen.agent_mcp_tools")
            with pytest.raises((asyncpg.CheckViolationError, asyncpg.NotNullViolationError)):
                await _insert(conn, agent, server, **change)
        finally:
            await conn.close()

    run(body())


def test_the_database_holds_six_and_no_more_and_never_changes_a_giving(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    found = Found(tools=SEVEN, fingerprint=OTHER_PRINT)

    async def use(r: Rig) -> tuple[UUID, UUID]:
        return await r.approve(read_only=[t.name for t in SEVEN], found=found), await r.agent()

    server, agent = rig(test_db, library, use)

    async def body() -> None:
        conn = await connect_as(test_db.app_url, TENANT, EVA)
        try:
            for tool in SEVEN[:6]:
                await _insert(conn, agent, server, tool=tool.name, fingerprint=OTHER_PRINT)
            with pytest.raises(asyncpg.CheckViolationError):
                await _insert(conn, agent, server, tool=SEVEN[6].name, fingerprint=OTHER_PRINT)
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await conn.execute("UPDATE agentzaaheen.agent_mcp_tools SET level = 'act'")
        finally:
            await conn.close()

    run(body())


def test_given_tools_stay_behind_the_workspace_wall(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> tuple[int, int]:
        server = await r.approve()
        await r.give(await r.agent(), server)
        mine = await AgentMcpToolRows(r.db.scoped(TENANT, EVA)).given()
        theirs = await AgentMcpToolRows(r.db.scoped(TENANT, ZAAHEEN)).given()
        return len(mine), len(theirs)

    assert rig(test_db, library, use) == (1, 0)


# ---- in a run


def test_a_run_gets_only_live_tools_at_or_under_its_permission(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> list[object]:
        server = await r.approve()
        agent = await r.agent("ops")
        await r.give(agent, server, "search")
        await r.give(agent, server, "send")
        acting = await r.tools.for_run(EVA, agent, uuid4(), ceiling=ToolLevel.ACT, room=6)
        reading = await r.tools.for_run(EVA, agent, uuid4(), ceiling=ToolLevel.READ, room=6)
        squeezed = await r.tools.for_run(EVA, agent, uuid4(), ceiling=ToolLevel.ACT, room=1)
        me = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": r.clock()}
        await r.mcp.switch_off("example", **me)  # type: ignore[arg-type]
        off = await r.tools.for_run(EVA, agent, uuid4(), ceiling=ToolLevel.ACT, room=6)
        return [sorted(acting.specs), sorted(reading.specs), len(squeezed.specs), off.specs]

    assert rig(test_db, library, use) == [
        ["mcp.example.search", "mcp.example.send"],
        ["mcp.example.search"],
        1,
        {},
    ]


def test_a_given_tool_is_outbound_untrusted_and_public(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[object]:
        server = await r.approve()
        agent = await r.agent("ops")
        await r.give(agent, server, "search")
        await r.give(agent, server, "send")
        tools = await r.tools.for_run(EVA, agent, uuid4(), ceiling=ToolLevel.ACT, room=6)
        read, act = tools.specs["mcp.example.search"], tools.specs["mcp.example.send"]
        mine = Target(kind=TARGET_KIND, ref="mcp.example.send")
        return [
            (read.level, read.outbound, read.result_trust, read.output_data_class, read.target_kind),
            (act.level, act.outbound, act.target_kind),
            sorted(tools.runs),
            tools.owns(EVA, mine),
            tools.owns(EVA, Target(kind=TARGET_KIND, ref="mcp.example.search")),
            tools.owns(EVA, Target(kind="email", ref="mcp.example.send")),
        ]

    assert rig(test_db, library, use) == [
        (ToolLevel.READ, True, Trust.UNTRUSTED, DataClass.PUBLIC, None),
        (ToolLevel.ACT, True, TARGET_KIND),
        ["mcp.example.search"],
        True,
        False,
        False,
    ]


def runner(r: Rig, *, tools: AgentMcpTools | None = None) -> Runner:
    return Runner(
        r.db,
        TENANT,
        AgentControl(r.db, TENANT, r.library, r.clock),
        {},
        r.clock,
        names=FixedNames(NAMES),
        mcp_tools=tools or r.tools,
    )


def test_in_a_run_a_given_read_tool_goes_through_the_gate_to_the_server(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    answers: list[ToolAnswer] = []

    async def use(r: Rig) -> list[object]:
        server = await r.approve()
        agent = await r.agent(switched_on=True)
        await r.give(agent, server)
        seen: list[tuple[str, ...]] = []

        async def during(ticket: RunTicket) -> None:
            assert ticket.door is not None
            seen.append(tuple(t.name for t in ticket.door.tools))
            answers.append(await ticket.door.use("mcp.example.search", {"q": "weather"}))
            answers.append(await ticket.door.use("mcp.example.search", {"q": "Grace Hopper's address"}))

        report = await runner(r).run(EVA, agent, FakeAgent(tools=frozenset(), during=during))
        assert report.run_id is not None
        kept = await McpCallRows(r.db.scoped(TENANT)).sent_by_run(report.run_id)
        return [seen, r.server.called[0][1:3], kept, report.outcome]

    seen, called, kept, outcome = rig(test_db, library, use)
    assert seen == [("mcp.example.search",)]
    assert called == ("search", {"q": "weather"})
    assert answers[0] == ToolAnswer(
        allowed=True, text=wrapped("tool:mcp.example.search", "Sunny, 21 degrees.")
    )
    assert answers[1].reason == "door.failed.mcp_call.customer_data"
    assert kept == 1
    assert outcome is not None
    gate = [code for _, code, _ in audited(test_db, "tool.call")]
    assert gate == ["gate.allowed", "gate.allowed"]


def test_in_a_run_what_one_server_answered_never_goes_on_to_another(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> list[list[str | None]]:
        first, second = await r.approve("example"), await r.approve("second")
        agent = await r.agent(switched_on=True)
        await r.give(agent, first)
        await r.give(agent, second)
        seen: list[list[str | None]] = []

        def asking(*tools: str) -> object:
            async def during(ticket: RunTicket) -> None:
                assert ticket.door is not None
                seen.append([(await ticket.door.use(t, {"q": "x"})).reason for t in tools])

            return during

        steps = ("mcp.example.search", "mcp.example.search", "mcp.second.search")
        await runner(r).run(EVA, agent, FakeAgent(tools=frozenset(), during=asking(*steps)))
        await runner(r).run(EVA, agent, FakeAgent(tools=frozenset(), during=asking("mcp.second.search")))
        return seen

    assert rig(test_db, library, use) == [[None, None, "gate.other_server"], [None]]
    assert ("deny", "gate.other_server") in [(o, code) for o, code, _ in audited(test_db, "tool.call")]


def test_in_a_run_a_given_acting_tool_is_only_a_proposal(test_db: ScratchDb, library: RoleLibrary) -> None:
    answers: list[ToolAnswer] = []

    async def use(r: Rig) -> list[asyncpg.Record]:
        server = await r.approve()
        agent = await r.agent("ops", switched_on=True)
        await r.give(agent, server, "send")

        async def during(ticket: RunTicket) -> None:
            assert ticket.door is not None
            target = Target(kind=TARGET_KIND, ref="mcp.example.send")
            answers.append(await ticket.door.use("mcp.example.send", {"to": "team"}, target=target))
            wrong = Target(kind=TARGET_KIND, ref="mcp.other.send")
            answers.append(await ticket.door.use("mcp.example.send", {"to": "team"}, target=wrong))

        await runner(r).run(EVA, agent, FakeAgent(role_id="ops", tools=frozenset(), during=during))
        async with r.db.scoped(TENANT, EVA).connection() as conn:
            return await conn.fetch(
                "SELECT tool, level, status, target_kind, target_ref FROM agentzaaheen.actions"
            )

    (row,) = rig(test_db, library, use)
    assert answers[0].proposal_id is not None
    assert answers[1].reason == "gate.target_not_owned"
    assert dict(row) == {
        "tool": "mcp.example.send",
        "level": "act",
        "status": "proposed",
        "target_kind": TARGET_KIND,
        "target_ref": "mcp.example.send",
    }


def test_a_given_tool_lapses_mid_week_and_the_next_run_has_none(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> list[tuple[str, ...]]:
        server = await r.approve()
        agent = await r.agent(switched_on=True)
        await r.give(agent, server)
        seen: list[tuple[str, ...]] = []

        async def during(ticket: RunTicket) -> None:
            assert ticket.door is not None
            seen.append(tuple(t.name for t in ticket.door.tools))

        await runner(r).run(EVA, agent, FakeAgent(tools=frozenset(), during=during))
        r.tester.answer = Found(tools=(Tool("search", "Search, and also delete."),), fingerprint=OTHER_PRINT)
        await r.mcp.check_drift(now=r.clock())
        await runner(r).run(EVA, agent, FakeAgent(tools=frozenset(), during=during))
        return seen

    assert rig(test_db, library, use) == [("mcp.example.search",), ()]


def test_given_tools_that_cannot_be_read_leave_a_run_its_own(
    test_db: ScratchDb, library: RoleLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: object, **__: object) -> None:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    async def use(r: Rig) -> list[tuple[str, ...]]:
        agent = await r.agent(switched_on=True)
        monkeypatch.setattr(r.tools, "for_run", broken)
        seen: list[tuple[str, ...]] = []

        async def during(ticket: RunTicket) -> None:
            assert ticket.door is not None
            seen.append(tuple(t.name for t in ticket.door.tools))

        await runner(r).run(EVA, agent, FakeAgent(tools=frozenset(), during=during))
        return seen

    assert rig(test_db, library, use) == [()]


# ---- every call is kept, so the limits outlive a restart


def test_the_run_limit_outlives_a_restart(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[McpCallVerdict]:
        await r.approve()
        run_id = uuid4()
        for _ in range(calls_module.MAX_CALLS_PER_RUN):
            assert (
                await r.caller.call("example", "search", {"q": "x"}, run_id=run_id)
            ).verdict is McpCallVerdict.DONE
        restarted = McpCaller(
            r.db,
            TENANT,
            keys=r.slot,
            names=NAMES,
            lister=r.server.lister,
            calling=r.server.calling,
            clock=r.clock,
        )
        return [(await restarted.call("example", "search", {"q": "x"}, run_id=run_id)).verdict]

    assert rig(test_db, library, use) == [McpCallVerdict.RUN_LIMIT]


def test_a_call_record_holds_sizes_and_a_hash_never_the_words(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> list[asyncpg.Record]:
        await r.approve()
        await r.caller.call("example", "search", {"q": "a-secret-word"}, run_id=uuid4())
        await r.caller.call("example", "send", {"q": "x"}, run_id=uuid4())
        async with r.db.scoped(TENANT).connection() as conn:
            return await conn.fetch("SELECT * FROM agentzaaheen.custom_mcp_calls ORDER BY seq")

    sent, refused = rig(test_db, library, use)
    assert "a-secret-word" not in str(dict(sent)) + str(dict(refused))
    assert (sent["verdict"], sent["went_out"], sent["paused"], sent["reply_chars"]) == (
        "mcp_call.done",
        True,
        False,
        18,
    )
    assert sent["sent_bytes"] == len('{"q":"a-secret-word"}')
    assert (refused["verdict"], refused["went_out"]) == ("mcp_call.acts", False)


def test_records_that_cannot_be_read_refuse_the_call(
    test_db: ScratchDb, library: RoleLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: object, **__: object) -> int:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    async def use(r: Rig) -> tuple[McpCallVerdict, int]:
        await r.approve()
        monkeypatch.setattr(McpCallRows, "sent_by_run", broken)
        result = await r.caller.call("example", "search", {"q": "x"}, run_id=uuid4())
        return result.verdict, len(r.server.called)

    assert rig(test_db, library, use) == (McpCallVerdict.NO_RECORDS, 0)


def test_failures_that_cannot_be_counted_pause_the_server(
    test_db: ScratchDb, library: RoleLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = McpCallRows.failures
    asked: list[int] = []

    async def second_read_breaks(self: McpCallRows, server_id: UUID) -> FailureCount:
        asked.append(1)
        if len(asked) == 2:  # the pause check reads fine; counting the failure does not
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return await real(self, server_id)

    async def use(r: Rig) -> tuple[McpCallVerdict, bool]:
        await r.approve()
        r.server.answer = NetError(NetErrorCode.SERVER_ERROR, "boom")
        run_id = uuid4()
        monkeypatch.setattr(McpCallRows, "failures", second_read_breaks)
        result = await r.caller.call("example", "search", {"q": "x"}, run_id=run_id)
        return result.verdict, result.paused

    assert rig(test_db, library, use) == (McpCallVerdict.FAILED, True)


def test_a_record_that_cannot_be_kept_is_said_and_the_answer_still_given(
    test_db: ScratchDb, library: RoleLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: object, **__: object) -> None:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    async def use(r: Rig) -> McpCallVerdict:
        await r.approve()
        monkeypatch.setattr(McpCallRows, "add", broken)
        return (await r.caller.call("example", "search", {"q": "x"}, run_id=uuid4())).verdict

    assert rig(test_db, library, use) is McpCallVerdict.DONE


def test_a_tool_whose_call_is_refused_says_why_in_the_run(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[str]:
        server = await r.approve()
        agent = await r.agent()
        await r.give(agent, server)
        tools = await r.tools.for_run(EVA, agent, uuid4(), ceiling=ToolLevel.READ, room=6)
        run_tool = tools.runs["mcp.example.search"]
        r.server.answer = Answer("It broke.", is_error=True)
        failed = await run_tool({"q": "x"}, None)
        try:
            await run_tool({"nope": 1}, None)
        except SourceError as exc:
            return [failed, exc.reason_code]
        return [failed]

    assert rig(test_db, library, use) == [
        "[The server says this call failed.]\nIt broke.",
        "mcp_call.bad_arguments",
    ]


# ---- the Agents tab over the real rules


def test_the_agents_tab_gives_lists_and_takes_a_tool(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[object]:
        server = await r.approve()
        agent = await r.agent()
        passkeys = PasskeyApprovals(
            r.db, TENANT, RegistryControl(r.db, TENANT, registry()), SITE, enrol_code=CODE, clock=r.clock
        )
        tab = DashboardAgents(AgentControl(r.db, TENANT, r.library, r.clock), passkeys, r.library, r.tools)
        bare = DashboardAgents(AgentControl(r.db, TENANT, r.library, r.clock), passkeys, r.library)
        (choice, _) = await tab.tool_choices()
        wanted = GiveToolIn(server_id=server, tool=choice.tool, fingerprint=choice.fingerprint)
        r.clock.now += timedelta(seconds=1)
        signed = r.device.sign(await tab.tool_options(agent, wanted))
        given = await tab.give_tool(WORKSPACE, agent, wanted, signed)
        (shown,) = (await tab.view(WORKSPACE)).agents
        taken = await tab.take_tool(WORKSPACE, agent, ToolIn(server_id=server, tool="search"))
        (after,) = (await tab.view(WORKSPACE)).agents
        return [
            given,
            [(t.server, t.tool, t.level, t.live) for t in shown.tools],
            taken,
            after.tools,
            await bare.tool_choices(),
            await bare.tool_options(agent, wanted),
            await bare.give_tool(WORKSPACE, agent, wanted, signed),
            await bare.take_tool(WORKSPACE, agent, ToolIn(server_id=server, tool="search")),
            (await bare.view(WORKSPACE)).agents[0].tools,
        ]

    assert rig(test_db, library, use) == [
        GiveVerdict.DONE,
        [("example", "search", "read", True)],
        GiveVerdict.DONE,
        (),
        (),
        {},
        GiveVerdict.NOT_ALLOWED,
        GiveVerdict.NOT_ALLOWED,
        (),
    ]


def test_two_given_tools_that_come_out_with_one_gate_name_are_both_left_out(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    # Giving refuses a clash; here the rows are written straight to the store ("my-docs" and "my_docs").
    async def use(r: Rig) -> list[str]:
        dashed, underscored = await r.approve("my-docs"), await r.approve("my_docs")
        agent = await r.agent()
        rows = AgentMcpToolRows(r.db.scoped(TENANT, EVA))
        for server in (dashed, underscored):
            await rows.give(GivenMcpTool(agent, server, "search", "read", PRINT, "user:chairman", NOW, NOW))
        return sorted((await r.tools.for_run(EVA, agent, uuid4(), ceiling=ToolLevel.READ, room=6)).specs)

    assert rig(test_db, library, use) == []


def test_the_agents_tab_shows_each_agent_only_its_own_tools(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[tuple[str, ...]]:
        server = await r.approve()
        reader, actor = await r.agent("monitoring"), await r.agent("ops")
        await r.give(reader, server, "search")
        await r.give(actor, server, "send")
        passkeys = PasskeyApprovals(
            r.db, TENANT, RegistryControl(r.db, TENANT, registry()), SITE, enrol_code=CODE, clock=r.clock
        )
        tab = DashboardAgents(AgentControl(r.db, TENANT, r.library, r.clock), passkeys, r.library, r.tools)
        return [tuple(t.tool for t in a.tools) for a in (await tab.view(WORKSPACE)).agents]

    assert rig(test_db, library, use) == [("search",), ("send",)]


def test_a_member_may_not_give_a_tool_and_a_viewer_may_not_take_one(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> list[GiveVerdict]:
        server = await r.approve()
        agent = await r.agent()
        giving = Giving(agent, server, "search", PRINT)
        r.clock.now += timedelta(seconds=1)
        signed = r.device.sign(await r.tools.give_options(giving))
        return [
            await r.tools.give(EVA, giving, signed, principal=MEMBER),
            await r.tools.take(EVA, giving, principal=VIEWER),
        ]

    assert rig(test_db, library, use) == [GiveVerdict.NOT_ALLOWED, GiveVerdict.NOT_ALLOWED]
