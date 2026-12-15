"""The amendment's kinds (ADR-SEC-021 amended): agent.switch, agent.caps and email.mark, asked.

Stand-in rows, ledger, passkeys, agents, projects and emails: no database. The
real changes are held by ``tests/integration/test_chat_manage.py``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from agentzaaheen.core.api.agents import MAX_CAP_MINOR as PAGE_MAX_CAP
from agentzaaheen.core.llm_gateway import ToolCall
from agentzaaheen.core.llm_gateway.tools import tools_prompt
from agentzaaheen.core.policy import (
    AgentControl,
    AgentVerdict,
    Channel,
    Operation,
    Principal,
    Role,
    WorkspaceAgents,
    WorkspaceControl,
)
from agentzaaheen.core.policy import chat_allow as module
from agentzaaheen.core.policy.agents import AgentView
from agentzaaheen.core.policy.chat_allow import AllowVerdict, Answer, ChatAllowControl
from agentzaaheen.core.policy.chat_manage import (
    AGENT_CAPS,
    AGENT_SWITCH,
    EMAIL_MARK,
    MAX_CAP_MINOR,
    ChatManage,
    WaitingEmail,
    cap_minor,
    split3,
)
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.store import AgentRow, Database, WorkspaceRow
from agentzaaheen.core.store.email_marks import EmailMark
from tests.fixtures.principals import ADMIN, MEMBER, OWNER
from tests.unit.test_policy_chat_allow import _Clock, _Db, _Ledger, _Passkeys, _Rows
from tests.unit.test_policy_chat_setup import BLOG, BOARD, NOW, SHOP, SHOP_ADMIN, SIGNED, TENANT, run
from tests.unit.test_registry_roles import pack

SALES = UUID("00000000-0000-4000-8000-0000000064d1")
WATCH = UUID("00000000-0000-4000-8000-0000000064d2")
MAIL = UUID("00000000-0000-4000-8000-0000000064d3")
SHOP_MEMBER = SHOP_ADMIN.model_copy(update={"workspace_roles": ((SHOP.workspace_id, Role.MEMBER),)})


def _row(agent_id: UUID, role_id: str, *, enabled: bool, cap: int | None) -> AgentRow:
    return AgentRow(
        agent_id=agent_id,
        role_id=role_id,
        version="1",
        enabled=enabled,
        model="local-gemma",
        cap_minor=cap,
        created_by="user:x",
        created_at=NOW,
        changed_by="user:x",
        changed_at=NOW,
        step_up_at=None,
    )


@dataclass
class _Agents:
    """Shop has Sales (off, cap USD 10) and Monitoring (on, no cap); Blog has none."""

    rows: dict[UUID, list[AgentRow]] = field(
        default_factory=lambda: {
            SHOP.workspace_id: [
                _row(SALES, "sales", enabled=False, cap=1000),
                _row(WATCH, "monitoring", enabled=True, cap=None),
            ]
        }
    )
    verdict: AgentVerdict = AgentVerdict.DONE
    calls: list[tuple[UUID, UUID, bool, int | None, Role, datetime | None]] = field(default_factory=list)

    async def view(self, workspace_id: UUID) -> WorkspaceAgents:
        agents = tuple(
            AgentView(agent=a, title=a.role_id.title(), spent_minor=120, newer_version=False)
            for a in self.rows.get(workspace_id, [])
        )
        return WorkspaceAgents(enabled=True, cap_minor=5000, spent_minor=120, agents=agents)

    async def set_agent(  # as AgentControl.set_agent
        self,
        workspace_id: UUID,
        agent_id: UUID,
        *,
        enabled: bool,
        cap_minor: int | None,
        principal: Principal,
        channel: Channel,
        step_up_at: datetime | None = None,
    ) -> AgentVerdict:
        assert channel is Channel.DASHBOARD
        self.calls.append((workspace_id, agent_id, enabled, cap_minor, principal.role, step_up_at))
        return self.verdict


@dataclass
class _Doors:
    lib: RoleLibrary
    agents: _Agents = field(default_factory=_Agents)
    rows: list[WorkspaceRow] = field(default_factory=lambda: [SHOP, BLOG])
    emails: list[WaitingEmail] = field(
        default_factory=lambda: [
            WaitingEmail(MAIL, "L4", NOW - timedelta(hours=2), 3, ("mentions a payment or money",))
        ]
    )
    marked: int | None = 3
    marks: list[tuple[UUID, UUID, EmailMark, Role]] = field(default_factory=list)

    def workspaces(self) -> Sequence[WorkspaceRow]:
        return self.rows

    def library(self) -> RoleLibrary:
        return self.lib

    def connectors(self, slug: str) -> Sequence[tuple[str, str]]:
        return ()

    async def agent_control(self) -> AgentControl:
        return cast(AgentControl, self.agents)

    async def workspace_control(self) -> WorkspaceControl:  # pragma: no cover  # not used by these kinds
        raise AssertionError

    async def refresh(self) -> None:  # pragma: no cover  # not used by these kinds
        raise AssertionError

    async def waiting_emails(self, workspace_id: UUID) -> Sequence[WaitingEmail]:
        return self.emails if workspace_id == SHOP.workspace_id else []

    async def mark_email(
        self, workspace_id: UUID, principal: Principal, message_id: UUID, mark: EmailMark
    ) -> int | None:
        self.marks.append((workspace_id, message_id, mark, principal.role))
        return self.marked


@pytest.fixture(autouse=True)
def stand_ins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "ChatAllowRows", _Rows)
    monkeypatch.setattr(module, "Ledger", _Ledger)
    _Rows.grants, _Rows.given, _Rows.revoked = {}, [], []
    _Ledger.drafts = []


@pytest.fixture
def doors(tmp_path: Path) -> _Doors:
    pack(tmp_path, "monitoring")
    pack(tmp_path, "sales", permission="Draft")
    return _Doors(load_roles(tmp_path))


def control(doors: _Doors, passkeys: _Passkeys | None = None) -> ChatAllowControl:
    return ChatAllowControl(
        cast(Database, _Db()),
        TENANT,
        BOARD,
        kinds=ChatManage(doors, lambda: NOW).kinds(),
        passkeys=passkeys or _Passkeys(),
        clock=_Clock(),
    )


def kinds_of(doors: _Doors) -> dict[str, Any]:
    return {k.kind: k for k in ChatManage(doors, lambda: NOW).kinds()}


def verdicts() -> list[str]:
    return [d.reason_code for d in _Ledger.drafts]


async def _ask(
    allow: ChatAllowControl, who: Principal, where: WorkspaceRow | None, tool: str, arg: str
) -> Any:
    found = await allow.wanted(who, where, [ToolCall(tool, arg)])
    return found[0] if found else None


# ---- the kinds and their locks ---------------------------------------------------------------------------


def test_the_kinds_follow_their_pages_locks(doors: _Doors) -> None:
    kinds = kinds_of(doors)
    switch, caps, mark = kinds[AGENT_SWITCH], kinds[AGENT_CAPS], kinds[EMAIL_MARK]
    # Switching on: the Agents tab's RESUME (an admin's passkey); off: its PAUSE_AGENT brake (none).
    assert switch.operations_for("shop/sales/on") == (Operation.RESUME,)
    assert switch.operations_for("shop/monitoring/off") == (Operation.PAUSE_AGENT,)
    assert switch.once_needs_passkey_for("shop/sales/on")
    assert not switch.once_needs_passkey_for("shop/monitoring/off")
    # A cap is money: the passkey every time, even to lower it.
    assert caps.once_needs_passkey_for("shop/sales/5")
    assert caps.operations_for("shop/sales/5") == (Operation.RESUME,)
    # Marking: the Email tab's MARK_EMAIL, an admin's, no passkey.
    assert mark.operations_for("shop/x/dealt_with") == (Operation.MARK_EMAIL,)
    assert not mark.once_needs_passkey_for("shop/x/dealt_with")
    # None of them is ever "Always allow".
    for kind, target in (
        (switch, "shop/monitoring/off"),
        (caps, "shop/sales/5"),
        (mark, "shop/x/dealt_with"),
    ):
        assert not kind.may_always_for(target)
        assert not kind.may_always
    assert MAX_CAP_MINOR == PAGE_MAX_CAP  # the page's own limit


def test_target_helpers() -> None:
    assert split3("shop/sales/on") == ("shop", "sales", "on")
    assert split3("shop/sales") == split3("shop//on") == split3("a/b/c/d") == ("", "", "")
    assert [cap_minor(a) for a in ("25", "25.50", "0", "none", "1000000")] == [
        2500,
        2550,
        0,
        None,
        MAX_CAP_MINOR,
    ]
    assert {cap_minor(a) for a in ("", "-5", "1.234", "1e5", ".", "1000000.01", "9" * 17, "NONE")} == {-1}


def test_choices_are_made_for_the_person_and_the_chat(doors: _Doors) -> None:
    kinds = kinds_of(doors)
    switch, caps, mark = kinds[AGENT_SWITCH], kinds[AGENT_CAPS], kinds[EMAIL_MARK]
    assert switch.offer is not None
    assert caps.offer is not None
    assert mark.offer is not None

    async def body() -> list[object]:
        return [
            await switch.offer(OWNER, None),  # only the direction that changes something
            await switch.offer(SHOP_MEMBER, None),  # a member may only brake
            await switch.offer(OWNER, "blog"),  # a project's chat: that project only (no agents there)
            await caps.offer(ADMIN, "shop"),
            await caps.offer(SHOP_MEMBER, None),  # a member never sets a cap here
            await mark.offer(SHOP_ADMIN, None),
            await mark.offer(MEMBER, None),  # the Email tab's list is an admin's
        ]

    assert run(body()) == [
        ("shop/sales/on", "shop/monitoring/off"),
        ("shop/monitoring/off",),
        None,
        ("shop/sales", "shop/monitoring"),
        None,
        (f"shop/{MAIL}/dealt_with", f"shop/{MAIL}/not_important"),
        None,
    ]


def test_the_models_words_are_matched_to_the_closed_list(doors: _Doors) -> None:
    kinds = kinds_of(doors)
    caps = kinds[AGENT_CAPS].tool_for_chat(lambda: OWNER)
    mark = kinds[EMAIL_MARK].tool_for_chat(lambda: OWNER)
    switch = kinds[AGENT_SWITCH].tool_for_chat(lambda: OWNER)
    assert caps.offer is not None
    assert mark.offer is not None
    assert switch.offer is not None

    async def body() -> tuple[Any, Any, Any, Any, Any]:
        return (
            await caps.offer("shop"),
            await mark.offer(None),
            await mark.offer("shop"),
            await switch.offer(None),
            await caps.offer("blog"),
        )

    caps_tool, mark_board, mark_shop, switch_tool, nothing = run(body())
    assert nothing is None  # no agents there: no tool
    for tool in (caps_tool, mark_board, switch_tool):
        assert tool.choices == ()  # described once: never every choice in the prompt
        assert tool.resolve is not None
    assert caps_tool.resolve("Sales / 25.50") == ("shop/sales/25.50", "")  # Shop's chat: the project left out
    assert caps_tool.resolve("shop/monitoring/None") == ("shop/monitoring/none", "")
    assert caps_tool.allows("shop/sales/25.50")
    assert not caps_tool.allows("shop/sales")  # a stem alone is not a target
    assert not caps_tool.allows("shop/ceo/25")  # not a listed agent
    assert caps_tool.resolve("shop/sales/lots")[0] is None
    assert caps_tool.resolve("sales")[0] is None
    found, why = caps_tool.resolve("shop/ceo/25")
    assert found is None
    assert why.startswith("I couldn't find 'shop/ceo/25'.")
    assert "Nothing was asked." in why
    assert mark_board.resolve("shop/1/Dealt with") == (f"shop/{MAIL}/dealt_with", "")  # its place on the list
    assert mark_shop.resolve("1/not_important") == (f"shop/{MAIL}/not_important", "")
    assert mark_board.resolve(f"shop/{MAIL}/not_important") == (f"shop/{MAIL}/not_important", "")
    for wrong in ("shop/2/dealt_with", "shop/1/deleted", "shop/0/dealt_with", "1/dealt_with", "shop"):
        found, why = mark_board.resolve(wrong)
        assert found is None
        assert "Needs you list" in why  # how to write it, never a list of emails
    assert switch_tool.resolve("Shop/Sales/On") == ("shop/sales/on", "")
    assert switch_tool.resolve("monitoring/off") == ("shop/monitoring/off", "")  # one project has it
    found, why = switch_tool.resolve("shop/sales/of")
    assert found is None
    assert why.startswith("I couldn't find 'shop/sales/of'. Did you mean: shop/sales/on")  # the nearest first
    assert why.endswith("? Nothing was asked.")


def test_the_prompt_does_not_grow_with_projects_or_agents(doors: _Doors) -> None:
    def prompt(projects: int) -> str:
        rows = [
            WorkspaceRow(workspace_id=UUID(int=1000 + i), slug=f"p{i}", name=f"P{i}") for i in range(projects)
        ]
        doors.rows = [SHOP, *rows]
        doors.agents.rows = {
            r.workspace_id: [
                _row(UUID(int=5000 + i * 10 + j), f"r{j}", enabled=j % 2 == 0, cap=None) for j in range(8)
            ]
            for i, r in enumerate([SHOP, *rows])
        }
        doors.emails = [WaitingEmail(UUID(int=9000 + n), "L3", NOW, 1, ()) for n in range(12)]

        async def body() -> list[Any]:
            return [await k.tool_for_chat(lambda: OWNER).offer(None) for k in kinds_of(doors).values()]

        tools = [t for t in run(body()) if t is not None]
        assert len(tools) == 3
        return tools_prompt(tools, "")

    assert len(prompt(2)) == len(prompt(30))


# ---- agent.switch -----------------------------------------------------------------------------------------


def test_switching_on_takes_the_passkey_and_keeps_the_cap(doors: _Doors) -> None:
    passkeys = _Passkeys()
    allow = control(doors, passkeys)

    async def body() -> tuple[Any, list[AllowVerdict], str | None]:
        outcome = await _ask(allow, OWNER, SHOP, "switch_agent", "shop/sales/on")
        assert outcome.ask is not None
        assert outcome.ask.kind.once_needs_passkey_for(outcome.ask.target)
        unsigned = await allow.answer(outcome.ask.ask_id, Answer.ONCE, None, principal=OWNER)
        signed = await allow.answer(outcome.ask.ask_id, Answer.ONCE, SIGNED, principal=OWNER)
        return outcome, [unsigned.verdict, signed.verdict], signed.result

    outcome, answered, result = run(body())
    assert outcome.says.startswith("Switch the Sales agent in Shop on.")
    assert "its own cap: USD 10.00" in outcome.says
    assert "Windows Hello" in outcome.says
    assert answered == [AllowVerdict.NEEDS_PASSKEY, AllowVerdict.ALLOWED_ONCE]
    assert doors.agents.calls == [
        (SHOP.workspace_id, SALES, True, 1000, Role.OWNER, NOW - timedelta(seconds=5))
    ]
    assert result == "Switched the Sales agent in Shop on. To undo, switch it off."
    (purpose,) = passkeys.signed
    assert ":agent.switch:" in purpose


def test_a_member_switches_off_without_a_passkey(doors: _Doors) -> None:
    passkeys = _Passkeys()
    allow = control(doors, passkeys)

    async def body() -> tuple[Any, AllowVerdict, AllowVerdict, str | None]:
        outcome = await _ask(allow, SHOP_MEMBER, None, "switch_agent", "shop/monitoring/off")
        assert outcome.ask is not None
        always = await allow.answer(outcome.ask.ask_id, Answer.ALWAYS, SIGNED, principal=SHOP_MEMBER)
        once = await allow.answer(outcome.ask.ask_id, Answer.ONCE, None, principal=SHOP_MEMBER)
        return outcome, always.verdict, once.verdict, once.result

    outcome, always, once, result = run(body())
    assert not outcome.ask.kind.once_needs_passkey_for(outcome.ask.target)
    assert outcome.says.startswith("Switch the Monitoring agent in Shop off.")
    assert (always, once) == (AllowVerdict.NEVER_ALWAYS, AllowVerdict.ALLOWED_ONCE)
    assert doors.agents.calls == [(SHOP.workspace_id, WATCH, False, None, Role.MEMBER, None)]
    assert passkeys.signed == []
    assert result == "Switched the Monitoring agent in Shop off. It takes no new runs."


def test_a_switch_off_the_closed_list_or_the_walls_is_never_asked(doors: _Doors) -> None:
    allow = control(doors)

    async def body() -> list[object]:
        return [
            await _ask(allow, OWNER, None, "switch_agent", "shop/sales/off"),  # already off
            await _ask(allow, OWNER, None, "switch_agent", "shop/monitoring/on"),  # already on
            await _ask(allow, SHOP_MEMBER, None, "switch_agent", "shop/sales/on"),  # a member may not
            await _ask(allow, OWNER, BLOG, "switch_agent", "shop/sales/on"),  # another project's chat
            await _ask(allow, OWNER, None, "switch_agent", "shop/ceo/on"),
        ]

    assert run(body()) == [None] * 5
    assert doors.agents.calls == []


def test_a_switch_refused_by_the_agents_rules_says_so(doors: _Doors) -> None:
    doors.agents.verdict = AgentVerdict.UNKNOWN_AGENT
    allow = control(doors)

    async def body() -> tuple[AllowVerdict, str | None]:
        outcome = await _ask(allow, OWNER, None, "switch_agent", "shop/monitoring/off")
        answered = await allow.answer(outcome.ask.ask_id, Answer.ONCE, None, principal=OWNER)
        return answered.verdict, answered.result

    assert run(body()) == (AllowVerdict.FAILED, "That agent is no longer in the project, so nothing changed.")


# ---- agent.caps -------------------------------------------------------------------------------------------


def test_a_cap_takes_the_passkey_every_time_even_lower(doors: _Doors) -> None:
    passkeys = _Passkeys()
    allow = control(doors, passkeys)

    async def body() -> tuple[Any, list[AllowVerdict], str | None]:
        outcome = await _ask(allow, ADMIN, SHOP, "set_agent_cap", "shop/sales/2.50")  # lower than USD 10
        unsigned = await allow.answer(outcome.ask.ask_id, Answer.ONCE, None, principal=ADMIN)
        signed = await allow.answer(outcome.ask.ask_id, Answer.ONCE, SIGNED, principal=ADMIN)
        return outcome, [unsigned.verdict, signed.verdict], signed.result

    outcome, answered, result = run(body())
    assert outcome.says.startswith("Change the Sales agent's monthly cap in Shop from USD 10.00 to USD 2.50")
    assert "A cap is money, so allowing needs Windows Hello." in outcome.says
    assert answered == [AllowVerdict.NEEDS_PASSKEY, AllowVerdict.ALLOWED_ONCE]
    assert doors.agents.calls == [
        (SHOP.workspace_id, SALES, False, 250, Role.ADMIN, NOW - timedelta(seconds=5))
    ]
    assert result == "The Sales agent's monthly cap in Shop is now USD 2.50."
    assert ":agent.caps:" in passkeys.signed[0]


def test_removing_a_cap_is_said_plainly(doors: _Doors) -> None:
    allow = control(doors)

    async def body() -> tuple[str, str | None]:
        outcome = await _ask(allow, OWNER, None, "set_agent_cap", "shop/sales/none")
        answered = await allow.answer(outcome.ask.ask_id, Answer.ONCE, SIGNED, principal=OWNER)
        return outcome.says, answered.result

    says, result = run(body())
    assert "to no cap (it spends nothing)" in says
    assert result == "The Sales agent's monthly cap in Shop is now no cap (it spends nothing)."
    assert doors.agents.calls[0][3] is None


def test_a_cap_off_the_list_or_out_of_range_is_never_asked(doors: _Doors) -> None:
    allow = control(doors)

    async def body() -> list[object]:
        return [
            await _ask(allow, OWNER, None, "set_agent_cap", "shop/sales/1000000.01"),
            await _ask(allow, OWNER, None, "set_agent_cap", "shop/sales/-1"),
            await _ask(allow, OWNER, None, "set_agent_cap", "shop/sales"),
            await _ask(allow, OWNER, None, "set_agent_cap", "blog/sales/5"),  # no such agent there
            await _ask(allow, SHOP_MEMBER, None, "set_agent_cap", "shop/sales/5"),  # a member may not
        ]

    assert run(body()) == [None] * 5


def test_a_cap_refused_by_the_agents_rules_says_so(doors: _Doors) -> None:
    doors.agents.verdict = AgentVerdict.NOT_ALLOWED
    allow = control(doors)

    async def body() -> tuple[AllowVerdict, str | None]:
        outcome = await _ask(allow, OWNER, None, "set_agent_cap", "shop/sales/5")
        answered = await allow.answer(outcome.ask.ask_id, Answer.ONCE, SIGNED, principal=OWNER)
        return answered.verdict, answered.result

    assert run(body()) == (
        AllowVerdict.FAILED,
        "Your role can't change that agent's cap, so nothing changed.",
    )


# ---- email.mark -------------------------------------------------------------------------------------------


def test_marking_an_email_asks_then_marks_it_through_the_email_tab(doors: _Doors) -> None:
    passkeys = _Passkeys()
    allow = control(doors, passkeys)

    async def body() -> tuple[Any, AllowVerdict, AllowVerdict, str | None]:
        outcome = await _ask(allow, ADMIN, None, "mark_email", f"shop/{MAIL}/not_important")
        always = await allow.answer(outcome.ask.ask_id, Answer.ALWAYS, SIGNED, principal=ADMIN)
        once = await allow.answer(outcome.ask.ask_id, Answer.ONCE, None, principal=ADMIN)
        return outcome, always.verdict, once.verdict, once.result

    outcome, always, once, result = run(body())
    assert outcome.says.startswith("Mark the severe (L4) email received 12 Dec 2026, 07:00 UTC")
    assert 'in Shop "Not important"' in outcome.says
    assert "Unmark on the Email tab" in outcome.says
    assert (always, once) == (AllowVerdict.NEVER_ALWAYS, AllowVerdict.ALLOWED_ONCE)
    assert doors.marks == [(SHOP.workspace_id, MAIL, EmailMark.NOT_IMPORTANT, Role.ADMIN)]
    assert passkeys.signed == []
    assert (
        result
        == 'Marked 3 emails in Shop "Not important". To undo, use Unmark on the Email tab\'s Marked list.'
    )
    assert verdicts()[-1] == "chat_allow.allowed_once"


def test_a_mark_that_finds_nothing_or_is_refused_says_so(doors: _Doors) -> None:
    allow = control(doors)

    async def answered(marked: int | None) -> str | None:
        doors.marked = marked
        outcome = await _ask(allow, OWNER, None, "mark_email", f"shop/{MAIL}/dealt_with")
        return (await allow.answer(outcome.ask.ask_id, Answer.ONCE, None, principal=OWNER)).result

    async def body() -> list[str | None]:
        return [await answered(0), await answered(None), await answered(1)]

    nothing, refused, one = run(body())
    assert nothing is not None
    assert nothing.startswith("That email no longer waits for a person")
    assert refused == "Your role can't mark emails there, so nothing changed."
    assert one is not None
    assert one.startswith('Marked 1 email in Shop "Dealt with".')


def test_an_email_off_the_list_is_never_asked(doors: _Doors) -> None:
    allow = control(doors)

    async def body() -> list[object]:
        return [
            await _ask(allow, OWNER, None, "mark_email", f"shop/{UUID(int=9)}/dealt_with"),
            await _ask(allow, OWNER, None, "mark_email", f"shop/{MAIL}/deleted"),
            await _ask(allow, MEMBER, None, "mark_email", f"shop/{MAIL}/dealt_with"),
            await _ask(allow, OWNER, BLOG, "mark_email", f"shop/{MAIL}/dealt_with"),
        ]

    assert run(body()) == [None] * 4
    assert doors.marks == []


# ---- each change checks again by itself ------------------------------------------------------------------


def test_the_kinds_refuse_by_themselves_what_the_asks_would_never_reach(doors: _Doors) -> None:
    kinds = kinds_of(doors)
    switch, caps, mark = kinds[AGENT_SWITCH], kinds[AGENT_CAPS], kinds[EMAIL_MARK]
    assert switch.act is not None
    assert caps.act is not None
    assert mark.act is not None
    assert switch.card is not None
    assert caps.card is not None
    assert mark.card is not None

    async def body() -> list[object]:
        found: list[object] = [
            await switch.card(None, "nowhere/sales/on"),
            await caps.card(None, "shop/sales/lots"),
            await mark.card(None, f"shop/{UUID(int=9)}/dealt_with"),
        ]
        for act, target, signed in (
            (switch.act, "nowhere/sales/on", True),
            (switch.act, "shop/ceo/on", True),
            (caps.act, "nowhere/sales/5", True),
            (caps.act, "shop/ceo/5", True),
            (caps.act, "shop/sales/lots", True),
            (caps.act, "shop/sales/5", False),
            (mark.act, f"nowhere/{MAIL}/dealt_with", False),
            (mark.act, f"shop/{MAIL}/deleted", False),
            (mark.act, "shop/not-an-id/dealt_with", False),
        ):
            with pytest.raises(module.ActFailed) as failed:
                await act(OWNER, None, target, NOW if signed else None)
            found.append(failed.value.says)
        return found

    assert run(body()) == [
        "Switch an agent of a project on or off.",
        "Change an agent's monthly cap.",
        "Mark a waiting email.",
        "Your role can't switch that agent, so nothing changed.",
        "That agent is no longer in the project, so nothing changed.",
        "Your role can't change that agent's cap, so nothing changed.",
        "That agent is no longer in the project, so nothing changed.",
        "That cap can't be used, so nothing changed.",
        "Changing a cap here needs Windows Hello, so nothing changed.",
        "Your role can't mark emails there, so nothing changed.",
        "That email no longer waits for a person (marked or answered meanwhile), so nothing changed.",
        "That email no longer waits for a person (marked or answered meanwhile), so nothing changed.",
    ]
    assert doors.agents.calls == []
    assert doors.marks == []


def test_an_email_with_no_rule_words_and_one_in_its_group(doors: _Doors) -> None:
    doors.emails = [WaitingEmail(MAIL, "L3", datetime(2026, 12, 12, 8, 0, tzinfo=UTC), 1, ())]
    card = kinds_of(doors)[EMAIL_MARK].card
    assert card is not None
    says = run(card(None, f"shop/{MAIL}/dealt_with"))
    assert says.startswith(
        'Mark the high priority (L3) email received 12 Dec 2026, 08:00 UTC in Shop "Dealt with".'
    )
