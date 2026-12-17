"""The chat works the same for any workspace, not just ours (Chairman, 17 Dec: global, not per project).

A made-up workspace, "acme-bakery", with made-up agents (oven monitor, order taker), its own skill
("late-orders", with its own trigger phrases), an approved plugin skill, and a made-up connector
("oven-sensors", read through a per-workspace reading tool) goes through the same chat code as ours:
skill routing (#231), several actions in one reply (#231), our own closing sentence (#229) and the
documents skip (#230). A second made-up workspace, "corner-florist", checks the walls both ways: a
chat in one is never offered, routed to, or asked about the other's choices.

Stand-in model, agents, rows and ledger: no network, no database. Every name here is made up.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from agentzaaheen.core.api.knowledge import ASKS_DASHBOARD_STATE, ASKS_TO_ACT, no_documents_needed
from agentzaaheen.core.llm_gateway import ChatReply, FactChat, Tool, ToolCall
from agentzaaheen.core.llm_gateway.chat import ACTED, ACTED_MANY, LAST_STEP
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy import chat_allow as allow_module
from agentzaaheen.core.policy.chat_allow import ChatAllowControl, Outcome
from agentzaaheen.core.policy.chat_manage import AGENT_SWITCH, ChatManage
from agentzaaheen.core.policy.custom_plugins import PluginSkill
from agentzaaheen.core.registry import Invocation, load_registry
from agentzaaheen.core.registry.roles import load_roles
from agentzaaheen.core.store import Database, WorkspaceRow
from tests.fixtures.principals import OWNER
from tests.unit.test_llm_tools import Ran, Script, block
from tests.unit.test_policy_chat_allow import _Clock, _Db, _Ledger, _Passkeys, _Rows
from tests.unit.test_policy_chat_manage import _Agents, _Doors, _row
from tests.unit.test_policy_chat_setup import NOW
from tests.unit.test_registry_roles import pack
from tools import chat_tools

BAKERY = WorkspaceRow(UUID("00000000-0000-4000-8000-00000000ba01"), "acme-bakery", "Acme Bakery")
FLORIST = WorkspaceRow(UUID("00000000-0000-4000-8000-00000000f101"), "corner-florist", "Corner Florist")
TENANT = UUID("00000000-0000-4000-8000-00000000ba00")
BOARD = UUID("00000000-0000-4000-8000-00000000ba02")
OVEN = UUID("00000000-0000-4000-8000-00000000ba11")
ORDERS = UUID("00000000-0000-4000-8000-00000000ba12")
FLORIST_ORDERS = UUID("00000000-0000-4000-8000-00000000f111")
DELIVERY = UUID("00000000-0000-4000-8000-00000000f112")
FACTS = "Project: Acme Bakery; agents: oven-monitor on, order-taker on"
LATE_ORDERS = "# Late orders\n\nList each order past its promised time, oldest first."
PROOFING = PluginSkill(
    "bakery-pack",
    "proofing-times",
    "Say how long each dough has proofed.",
    Invocation.AUTO,
    "# Proofing\n\nRead the proofing timers.",
    ("proofing time", "dough proofed"),
)


def ask(chat: FactChat, question: str, workspace: str | None) -> ChatReply:
    return asyncio.run(chat.ask(question, FACTS, workspace))


def write_skill(root: Path, name: str, triggers: str) -> None:
    folder = root / "skills" / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: List the orders that are late.\n"
        f"metadata:\n  triggers: {triggers}\n---\n{LATE_ORDERS}\n",
        encoding="utf-8",
    )


@pytest.fixture
def bakery_skills(tmp_path: Path) -> Tool:
    """A brand-new install whose only skill is the bakery's own: none of our five built-in skills."""
    root = tmp_path / "plugins"
    write_skill(root, "late-orders", "late orders, orders late, overdue orders")
    tool, catalogue = chat_tools.skill_tool(load_registry(root), root)
    assert tool is not None
    assert tool.choices == ("late-orders",)
    assert catalogue == "- late-orders: List the orders that are late"
    return tool


def oven_readings(run: Ran, **changes: Any) -> Tool:
    """A reading tool through the made-up "oven-sensors" connector: one choice per workspace, as ours."""
    return Tool(
        name="oven_readings",
        description="Read one project's oven temperatures (through the oven-sensors connector).",
        choices=(BAKERY.slug, FLORIST.slug),
        run=run,
        trusted=False,
        label="Oven readings",
        workspace_of=lambda project: project,
        **changes,
    )


# ---------------------------------------------------------------- (a) its own skill routes in its own chat


def test_the_bakerys_own_skill_opens_by_its_own_trigger_in_its_own_chat(bakery_skills: Tool) -> None:
    model = Script("Two orders are late.")
    reply = ask(FactChat(model, "m", tools=[bakery_skills]), "Which late orders do we have?", "acme-bakery")
    assert reply == ChatReply(answer="Two orders are late.", used=("Skill: late-orders",))
    [sent] = model.sent  # the skill was opened before the model was asked, in one call
    assert sent[-2]["content"] == block("load_skill", "late-orders")
    assert LATE_ORDERS in sent[-1]["content"]


@pytest.mark.parametrize(
    "question",
    ["How is the analytics agent doing?", "Why did the build fail?", "Is the SLO burning?", "Is it down?"],
)
def test_our_own_skills_phrases_route_nothing_in_a_workspace_without_them(
    bakery_skills: Tool, question: str
) -> None:
    assert bakery_skills.route is not None
    assert bakery_skills.route(question) is None


def test_an_approved_plugin_skill_routes_in_the_bakerys_chat_too(bakery_skills: Tool) -> None:
    plugin, listed = chat_tools.plugin_skill_tool([PROOFING])
    assert plugin is not None
    assert "bakery-pack/proofing-times" in listed
    model = Script("About an hour.")
    chat = FactChat(model, "m", tools=[bakery_skills, plugin])
    reply = ask(chat, "What is the proofing time so far?", "acme-bakery")
    assert reply.used == ("Plugin skill: bakery-pack/proofing-times",)
    assert "Read the proofing timers." in model.sent[0][-1]["content"]
    # Its own skill and the plugin's both match: neither is routed, so the model decides.
    model = Script("Both.")
    reply = ask(FactChat(model, "m", tools=[bakery_skills, plugin]), "late orders and dough proofed?", None)
    assert reply.used == ()


# ---------------------------------------------------------------- (b) several actions, in its own chat


def two_switches() -> str:
    return (
        "Doing both.\n"
        + block("switch_agent", "oven monitor/off")
        + "\n"
        + block("switch_agent", "Order Taker/off")
    )


@pytest.fixture
def doors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Doors:
    """The bakery: an oven monitor and an order taker. The florist: an order taker, a delivery planner."""
    monkeypatch.setattr(allow_module, "ChatAllowRows", _Rows)
    monkeypatch.setattr(allow_module, "Ledger", _Ledger)
    _Rows.grants, _Rows.given, _Rows.revoked = {}, [], []
    _Ledger.drafts = []
    for role in ("oven-monitor", "order-taker", "delivery-planner"):
        pack(tmp_path, role)
    agents = _Agents(
        rows={
            BAKERY.workspace_id: [
                _row(OVEN, "oven-monitor", enabled=True, cap=None),
                _row(ORDERS, "order-taker", enabled=True, cap=None),
            ],
            FLORIST.workspace_id: [
                _row(FLORIST_ORDERS, "order-taker", enabled=True, cap=None),
                _row(DELIVERY, "delivery-planner", enabled=True, cap=None),
            ],
        }
    )
    return _Doors(load_roles(tmp_path), agents=agents, rows=[BAKERY, FLORIST], emails=[])


def switch_tool(doors: _Doors, who: Principal = OWNER) -> Tool:
    (kind,) = (k for k in ChatManage(doors, lambda: NOW).kinds() if k.kind == AGENT_SWITCH)
    return kind.tool_for_chat(lambda: who)


def control(doors: _Doors) -> ChatAllowControl:
    return ChatAllowControl(
        cast(Database, _Db()),
        TENANT,
        BOARD,
        kinds=ChatManage(doors, lambda: NOW).kinds(),
        passkeys=_Passkeys(),
        clock=_Clock(),
    )


def wanted(doors: _Doors, where: WorkspaceRow | None, wants: Sequence[ToolCall]) -> list[Outcome]:
    async def body() -> list[Outcome]:
        return await control(doors).wanted(OWNER, where, wants)

    return asyncio.run(body())


def test_switch_off_two_bakery_agents_gives_two_cards_from_one_model_call(doors: _Doors) -> None:
    model = Script(two_switches())
    chat = FactChat(model, "m", tools=[switch_tool(doors)])
    reply = ask(chat, "switch off the oven monitor and the order taker", "acme-bakery")
    assert reply.answer == ACTED_MANY
    assert reply.wants == (
        ToolCall("switch_agent", "acme-bakery/oven-monitor/off"),
        ToolCall("switch_agent", "acme-bakery/order-taker/off"),
    )
    assert len(model.sent) == 1
    # The door turns each into a card in the bakery's chat, in our own words; nothing ran.
    outcomes = wanted(doors, BAKERY, reply.wants)
    assert [o.ask.target for o in outcomes if o.ask is not None] == [
        "acme-bakery/oven-monitor/off",
        "acme-bakery/order-taker/off",
    ]
    assert all("Acme Bakery" in o.says for o in outcomes)
    assert doors.agents.calls == []


def test_one_bakery_switch_ends_with_our_own_sentence(doors: _Doors) -> None:
    model = Script("Done, it is off now!\n" + block("switch_agent", "oven monitor/off"))
    reply = ask(
        FactChat(model, "m", tools=[switch_tool(doors)]), "switch off the oven monitor", "acme-bakery"
    )
    assert reply == ChatReply(answer=ACTED, wants=(ToolCall("switch_agent", "acme-bakery/oven-monitor/off"),))


# ---------------------------------------------------------------- (c) the walls, both ways


def test_a_bakery_chat_never_switches_a_florist_agent_and_vice_versa(doors: _Doors) -> None:
    florist_target = block("switch_agent", "corner-florist/delivery-planner/off")
    model = Script(florist_target, "I can only switch this project's agents.")
    reply = ask(
        FactChat(model, "m", tools=[switch_tool(doors)]), "switch off delivery planner", "acme-bakery"
    )
    assert reply.wants == ()
    refused = model.sent[1][-1]["content"]
    assert "Nothing was asked." in refused
    assert refused.count("corner-florist") == 1  # only the model's own words echoed; no florist suggestion
    model = Script(block("switch_agent", "oven monitor/off"), "There is no oven monitor here.")
    reply = ask(FactChat(model, "m", tools=[switch_tool(doors)]), "switch off oven monitor", "corner-florist")
    assert reply.wants == ()
    # The same role in both: each chat gets only its own.
    model = Script(block("switch_agent", "order taker/off"))
    in_florist = ask(
        FactChat(model, "m", tools=[switch_tool(doors)]), "switch off order taker", "corner-florist"
    )
    assert in_florist.wants == (ToolCall("switch_agent", "corner-florist/order-taker/off"),)
    # A bakery want brought to the florist's chat (or a florist want to the bakery's) is never asked.
    bakery_want = ToolCall("switch_agent", "acme-bakery/oven-monitor/off")
    assert wanted(doors, FLORIST, [bakery_want]) == []
    assert wanted(doors, BAKERY, list(in_florist.wants)) == []
    assert doors.agents.calls == []


def test_a_reading_tool_offers_each_chat_only_its_own_workspace() -> None:
    run = Ran("oven at 200")
    model = Script(block("oven_readings", "corner-florist"), "I can only read this bakery's ovens.")
    reply = ask(FactChat(model, "m", tools=[oven_readings(run)]), "oven temperatures?", "acme-bakery")
    assert run.args == []
    assert reply.used == ()
    system = model.sent[0][0]["content"]
    assert "Allowed arg: acme-bakery" in system
    assert "corner-florist" not in system
    model = Script(block("oven_readings", "acme-bakery"), "Not here.")
    ask(FactChat(model, "m", tools=[oven_readings(run)]), "oven temperatures?", "corner-florist")
    assert run.args == []
    assert "acme-bakery" not in model.sent[0][0]["content"]


def test_a_route_to_another_workspaces_choice_is_refused_and_never_run() -> None:
    run = Ran("oven at 200")
    routes_to_bakery = oven_readings(run, route=lambda _question: BAKERY.slug)
    model = Script("I don't have that information yet.")
    reply = ask(FactChat(model, "m", tools=[routes_to_bakery]), "bakery ovens?", "corner-florist")
    assert run.args == []
    assert reply.used == ()
    [sent] = model.sent  # the model was asked from the start, with no routed call in its messages
    assert "oven_readings" not in sent[-2]["content"]
    # In the bakery's own chat the same route runs.
    model = Script("Ovens are fine.")
    reply = ask(FactChat(model, "m", tools=[routes_to_bakery]), "bakery ovens?", "acme-bakery")
    assert (run.args, reply.used) == (["acme-bakery"], ("Oven readings: acme-bakery",))


def test_the_boards_chat_gets_no_workspace_choices_without_an_inspection() -> None:
    run = Ran()
    model = Script(block("oven_readings", "acme-bakery"), "Summaries only.")
    reply = ask(FactChat(model, "m", tools=[oven_readings(run)]), "oven temperatures?", None)
    assert run.args == []
    assert reply.used == ()
    assert model.sent[-1][-1]["content"] == LAST_STEP


def test_a_tool_offered_to_one_workspace_only_is_hidden_from_another() -> None:
    run = Ran()

    async def only_bakery(chat: str | None) -> Tool | None:
        return oven_readings(run) if chat == BAKERY.slug else None

    tool = oven_readings(run, offer=only_bakery)
    model = Script("No tools here.")
    ask(FactChat(model, "m", tools=[tool]), "oven temperatures?", "corner-florist")
    assert "oven_readings" not in model.sent[0][0]["content"]
    model = Script("Ovens are fine.")
    ask(FactChat(model, "m", tools=[tool]), "oven temperatures?", "acme-bakery")
    assert "oven_readings" in model.sent[0][0]["content"]


# ---------------------------------------------------------------- (d) documents, in the bakery's own words


@pytest.mark.parametrize(
    ("question", "why"),
    [
        ("switch off the oven monitor and the order taker", ASKS_TO_ACT),
        ("Please pause the order taker", ASKS_TO_ACT),
        ("can you connect the oven sensors for Acme Bakery?", ASKS_TO_ACT),
        ("add a delivery planner agent to the bakery", ASKS_TO_ACT),
        ("is the oven monitor agent running?", ASKS_DASHBOARD_STATE),
        ("How many alerts are open for the bakery?", ASKS_DASHBOARD_STATE),
        ("which connectors are failing?", ASKS_DASHBOARD_STATE),
        ("How do we proof sourdough?", None),
        ("Why are orders late on weekends?", None),
        ("What does our late orders policy say?", None),
        ("which flour supplier do we use?", None),
    ],
)
def test_the_documents_skip_reads_any_workspaces_wording_the_same(question: str, why: str | None) -> None:
    assert no_documents_needed(question) == why
