"""The setup helper (ADR-SEC-021, ADR-048 step 3): project.create, agent.add and connect.open, asked.

Stand-in rows, ledger, passkeys, agents and projects: no database. The real
all-or-nothing add is held by ``tests/integration/test_agents_give_on.py``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from agentzaaheen.core.llm_gateway import ToolCall
from agentzaaheen.core.llm_gateway.tools import tools_prompt
from agentzaaheen.core.policy import (
    Added,
    AgentControl,
    AgentVerdict,
    Channel,
    LifecycleVerdict,
    Operation,
    Principal,
    Role,
    WorkspaceAgents,
    WorkspaceControl,
)
from agentzaaheen.core.policy import chat_allow as module
from agentzaaheen.core.policy.chat_allow import AllowVerdict, Answer, ChatAllowControl, Level
from agentzaaheen.core.policy.chat_setup import (
    AGENT_ADD,
    CONNECT_OPEN,
    PROJECT_CREATE,
    ChatSetup,
    project_name,
    split_target,
    usd,
)
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.store import Database, WorkspaceRow
from tests.fixtures.principals import ADMIN, MEMBER, OWNER
from tests.unit.test_policy_chat_allow import _Clock, _Db, _Ledger, _Passkeys, _Rows
from tests.unit.test_registry_roles import pack

NOW = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)  # the stand-in clock and passkeys of the chat_allow tests
TENANT = UUID("00000000-0000-4000-8000-0000000064b0")
BOARD = UUID("00000000-0000-4000-8000-0000000064b1")
SHOP = WorkspaceRow(workspace_id=UUID("00000000-0000-4000-8000-0000000064b2"), slug="shop", name="Shop")
BLOG = WorkspaceRow(workspace_id=UUID("00000000-0000-4000-8000-0000000064b3"), slug="blog", name="Blog")
SIGNED: dict[str, object] = {"id": "signed"}
# An admin of the Shop project only: no tenant-wide role, so Blog does not exist for them.
SHOP_ADMIN = Principal(
    role=Role.VIEWER,
    user_id=UUID("0f0f0f0f-0000-4000-8000-0000000064b4"),
    tenant_role=None,
    workspace_roles=((SHOP.workspace_id, Role.ADMIN),),
)


def run[T](awaited: Awaitable[T]) -> T:
    async def done() -> T:
        return await awaited

    return asyncio.run(done())


@dataclass
class _Agents:
    given_roles: dict[UUID, set[str]] = field(default_factory=lambda: {SHOP.workspace_id: {"monitoring"}})
    verdict: AgentVerdict = AgentVerdict.DONE
    calls: list[tuple[UUID, str, str, Role, datetime | None]] = field(default_factory=list)
    cap: int | None = 5000

    async def given(self, workspace_id: UUID) -> frozenset[str]:
        return frozenset(self.given_roles.get(workspace_id, set()))

    async def view(self, workspace_id: UUID) -> WorkspaceAgents:
        return WorkspaceAgents(enabled=True, cap_minor=self.cap, spent_minor=120, agents=())

    async def give_on(
        self,
        workspace_id: UUID,
        role_id: str,
        *,
        principal: Principal,
        channel: Channel,
        step_up_at: datetime | None,
    ) -> AgentVerdict:
        self.calls.append((workspace_id, role_id, principal.actor, principal.role, step_up_at))
        return self.verdict


@dataclass
class _Projects:
    verdict: LifecycleVerdict = LifecycleVerdict.DONE
    added: list[tuple[str, str | None, Role]] = field(default_factory=list)

    async def add(self, name: str, *, github: str | None, principal: Principal, channel: Channel) -> Added:
        self.added.append((name, github, principal.role))
        if self.verdict is not LifecycleVerdict.DONE:
            return Added(self.verdict)
        return Added(self.verdict, WorkspaceRow(workspace_id=UUID(int=7), slug="new-site", name=name))


@dataclass
class _Doors:
    lib: RoleLibrary
    agents: _Agents = field(default_factory=_Agents)
    projects: _Projects = field(default_factory=_Projects)
    rows: list[WorkspaceRow] = field(default_factory=lambda: [SHOP, BLOG])
    refreshed: int = 0

    def workspaces(self) -> Sequence[WorkspaceRow]:
        return self.rows

    def library(self) -> RoleLibrary:
        return self.lib

    def connectors(self, slug: str) -> Sequence[tuple[str, str]]:
        return [("github", "GitHub"), ("paddle", "Paddle")] if slug == "shop" else [("github", "GitHub")]

    async def agent_control(self) -> AgentControl:
        return cast(AgentControl, self.agents)

    async def workspace_control(self) -> WorkspaceControl:
        return cast(WorkspaceControl, self.projects)

    async def refresh(self) -> None:
        self.refreshed += 1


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
    pack(tmp_path, "board-reviewer")  # the system's own reviewer: never offered or added from the chat
    return _Doors(load_roles(tmp_path))


def control(doors: _Doors, passkeys: _Passkeys | None = None) -> ChatAllowControl:
    return ChatAllowControl(
        cast(Database, _Db()),
        TENANT,
        BOARD,
        kinds=ChatSetup(doors, lambda: NOW).kinds(),
        passkeys=passkeys or _Passkeys(),
        clock=_Clock(),
    )


def verdicts() -> list[str]:
    return [d.reason_code for d in _Ledger.drafts]


def kinds_of(doors: _Doors) -> dict[str, Any]:
    return {k.kind: k for k in ChatSetup(doors, lambda: NOW).kinds()}


# ---- the kinds and their closed choices -------------------------------------------------------------------


def test_the_kinds_follow_their_pages_locks(doors: _Doors) -> None:
    kinds = kinds_of(doors)
    create, add, link = kinds[PROJECT_CREATE], kinds[AGENT_ADD], kinds[CONNECT_OPEN]
    assert (create.may_always, create.once_needs_passkey) == (
        False,
        False,
    )  # an admin's, no passkey, asks each time
    assert (add.may_always, add.once_needs_passkey) == (False, True)  # switching on needs Windows Hello
    assert add.operations == (Operation.ASSIGN_AGENT, Operation.RESUME)
    assert (link.level, link.may_always) == (Level.LINK, False)


def test_choices_are_made_for_the_person_and_the_chat(doors: _Doors) -> None:
    kinds = kinds_of(doors)

    async def body() -> list[object]:
        return [
            await kinds[AGENT_ADD].offer(OWNER, None),  # the Board's: every project, minus roles given
            await kinds[AGENT_ADD].offer(OWNER, "blog"),  # a project's chat: that project only
            await kinds[AGENT_ADD].offer(SHOP_ADMIN, None),  # walls: only the project they have a role in
            await kinds[AGENT_ADD].offer(MEMBER, None),  # a member may not add agents: nothing offered
            await kinds[PROJECT_CREATE].offer(ADMIN, "shop"),  # free-form name: offered, no list
            await kinds[PROJECT_CREATE].offer(SHOP_ADMIN, None),  # no tenant role: may not add projects
            await kinds[CONNECT_OPEN].offer(OWNER, "shop"),
        ]

    assert run(body()) == [
        ("shop/sales", "blog/monitoring", "blog/sales"),
        ("blog/monitoring", "blog/sales"),
        ("shop/sales",),
        None,
        (),
        None,
        ("shop/github", "shop/paddle"),
    ]


def test_the_chats_tool_is_narrowed_for_whoever_asks(doors: _Doors) -> None:
    add = kinds_of(doors)[AGENT_ADD]
    asking: list[Principal | None] = [OWNER]
    tool = add.tool_for_chat(lambda: asking[0])
    assert tool.offer is not None
    assert tool.choices == ()
    narrowed = run(tool.offer("blog"))
    assert narrowed is not None
    assert narrowed.choices == ()  # never listed in the prompt: the model's words are matched instead
    assert narrowed.allowed_words() == add.hint
    assert narrowed.resolve is not None
    assert narrowed.resolve("Sales") == ("blog/sales", "")  # Blog's chat: the project left out
    assert narrowed.resolve("blog / Monitoring") == ("blog/monitoring", "")
    assert narrowed.allows("blog/sales")
    assert not narrowed.allows("shop/sales")  # another project's: not on this chat's list
    assert narrowed.acts
    asking[0] = None
    assert run(tool.offer("blog")) is None  # nobody signed in: no tool at all
    unknown = add.tool_for_chat().offer  # without a way to know who asks, it offers nothing
    assert unknown is not None
    assert run(unknown("blog")) is None


def test_target_helpers() -> None:
    assert split_target("shop/sales") == ("shop", "sales")
    assert split_target("shop") == split_target("/sales") == split_target("shop/") == ("", "")
    assert project_name("  New   site ") == "New site"
    assert (
        project_name("") is project_name("a/b") is project_name("x" * 81) is project_name("a\tb\x00") is None
    )
    assert usd(125000) == "USD 1,250.00"


# ---- project.create ------------------------------------------------------------------------------


def test_creating_a_project_asks_then_makes_it_once_allowed(doors: _Doors) -> None:
    allow = control(doors)

    async def body() -> tuple[str, AllowVerdict, str | None]:
        (outcome,) = await allow.wanted(ADMIN, SHOP, [ToolCall("create_project", "  New   site ")])
        assert outcome.ask is not None
        answered = await allow.answer(outcome.ask.ask_id, Answer.ONCE, None, principal=ADMIN)
        return outcome.says, answered.verdict, answered.result

    says, verdict, result = run(body())
    assert says.startswith('Create a new project named "New site".')
    assert "archive it" in says
    assert verdict is AllowVerdict.ALLOWED_ONCE
    assert result is not None
    assert "New site" in result
    assert "archive" in result
    assert doors.projects.added == [("New site", None, Role.ADMIN)]
    assert doors.refreshed == 1
    assert verdicts() == ["chat_allow.asked", "chat_allow.allowed_once", "chat_allow.allowed_once"]


def test_deny_makes_nothing_and_always_is_never_offered(doors: _Doors) -> None:
    allow = control(doors)

    async def body() -> list[AllowVerdict]:
        (one,) = await allow.wanted(OWNER, None, [ToolCall("create_project", "Site")])
        (two,) = await allow.wanted(OWNER, None, [ToolCall("create_project", "Other")])
        assert one.ask is not None
        assert two.ask is not None
        never = await allow.answer(two.ask.ask_id, Answer.ALWAYS, SIGNED, principal=OWNER)
        denied = await allow.answer(one.ask.ask_id, Answer.DENY, None, principal=OWNER)
        return [never.verdict, denied.verdict]

    assert run(body()) == [AllowVerdict.NEVER_ALWAYS, AllowVerdict.DENIED]
    assert doors.projects.added == []


def test_a_bad_name_or_a_role_that_may_not_is_never_asked(doors: _Doors) -> None:
    allow = control(doors)

    async def body() -> list[int]:
        return [
            len(await allow.wanted(OWNER, None, [ToolCall("create_project", "a/b")])),
            len(await allow.wanted(OWNER, None, [ToolCall("create_project", "x" * 81)])),
            len(await allow.wanted(MEMBER, None, [ToolCall("create_project", "Site")])),
            len(await allow.wanted(SHOP_ADMIN, SHOP, [ToolCall("create_project", "Site")])),
        ]

    assert run(body()) == [0, 0, 0, 0]
    assert verdicts() == []


def test_a_role_lowered_after_asking_is_refused_when_answering(doors: _Doors) -> None:
    allow = control(doors)
    lowered = ADMIN.model_copy(update={"role": Role.MEMBER, "tenant_role": Role.MEMBER})

    async def body() -> AllowVerdict:
        (outcome,) = await allow.wanted(ADMIN, None, [ToolCall("create_project", "Site")])
        assert outcome.ask is not None
        return (await allow.answer(outcome.ask.ask_id, Answer.ONCE, None, principal=lowered)).verdict

    assert run(body()) is AllowVerdict.NOT_ALLOWED
    assert doors.projects.added == []


def test_a_name_taken_meanwhile_says_so(doors: _Doors) -> None:
    doors.projects.verdict = LifecycleVerdict.NAME_TAKEN
    allow = control(doors)

    async def body() -> tuple[AllowVerdict, str | None]:
        (outcome,) = await allow.wanted(OWNER, None, [ToolCall("create_project", "Shop")])
        assert outcome.ask is not None
        answered = await allow.answer(outcome.ask.ask_id, Answer.ONCE, None, principal=OWNER)
        return answered.verdict, answered.result

    verdict, result = run(body())
    assert verdict is AllowVerdict.FAILED
    assert result is not None
    assert "already exists" in result
    assert doors.refreshed == 0


# ---- agent.add -----------------------------------------------------------------------------------


def test_adding_an_agent_takes_the_passkey_and_switches_it_on(doors: _Doors) -> None:
    passkeys = _Passkeys()
    allow = control(doors, passkeys)

    async def body() -> tuple[str, list[AllowVerdict], str | None]:
        (outcome,) = await allow.wanted(OWNER, None, [ToolCall("add_agent", "blog/sales")])
        assert outcome.ask is not None
        assert outcome.ask.kind.once_needs_passkey
        unsigned = await allow.answer(outcome.ask.ask_id, Answer.ONCE, None, principal=OWNER)
        signed = await allow.answer(outcome.ask.ask_id, Answer.ONCE, SIGNED, principal=OWNER)
        return outcome.says, [unsigned.verdict, signed.verdict], signed.result

    says, answered, result = run(body())
    assert "Add the Monitoring agent to Blog and switch it on" in says  # the test packs share one title
    assert "Blog's monthly cap is USD 50.00 (USD 1.20 spent this month)" in says
    assert "no cap of its own" in says
    assert "Windows Hello" in says
    assert answered == [AllowVerdict.NEEDS_PASSKEY, AllowVerdict.ALLOWED_ONCE]
    assert doors.agents.calls == [
        (BLOG.workspace_id, "sales", OWNER.actor, Role.OWNER, NOW - timedelta(seconds=5))
    ]
    assert result is not None
    assert "switched it on" in result
    (purpose,) = passkeys.signed  # one passkey, for exactly this ask, covers adding and switching on
    assert purpose.startswith("step:chat-ask:")
    assert ":agent.add:" in purpose


def test_the_card_says_when_the_project_has_no_cap(doors: _Doors) -> None:
    doors.agents.cap = None
    allow = control(doors)
    (outcome,) = run(allow.wanted(OWNER, SHOP, [ToolCall("add_agent", "shop/sales")]))
    assert "Shop has no monthly cap yet, so nothing in it can spend" in outcome.says


def test_targets_outside_the_closed_choices_or_the_walls_are_never_asked(doors: _Doors) -> None:
    allow = control(doors)

    async def body() -> list[int]:
        return [
            len(await allow.wanted(OWNER, None, [ToolCall("add_agent", "shop/monitoring")])),  # already there
            len(await allow.wanted(OWNER, None, [ToolCall("add_agent", "shop/ceo")])),  # not in the library
            len(await allow.wanted(OWNER, SHOP, [ToolCall("add_agent", "blog/sales")])),  # another project's
            len(await allow.wanted(SHOP_ADMIN, None, [ToolCall("add_agent", "blog/sales")])),  # foreign
            len(await allow.wanted(MEMBER, SHOP, [ToolCall("add_agent", "shop/sales")])),  # role may not
            len(await allow.wanted(OWNER, None, [ToolCall("add_agent", "nowhere/sales")])),
        ]

    assert run(body()) == [0, 0, 0, 0, 0, 0]
    assert doors.agents.calls == []


def test_walls_are_judged_again_when_answering(doors: _Doors) -> None:
    allow = control(doors)
    removed = SHOP_ADMIN.model_copy(update={"workspace_roles": ()})

    async def body() -> list[AllowVerdict]:
        (one,) = await allow.wanted(SHOP_ADMIN, None, [ToolCall("add_agent", "shop/sales")])
        assert one.ask is not None
        gone = await allow.answer(one.ask.ask_id, Answer.ONCE, SIGNED, principal=removed)
        (two,) = await allow.wanted(OWNER, None, [ToolCall("add_agent", "blog/sales")])
        assert two.ask is not None
        doors.rows = [SHOP]  # Blog was archived meanwhile: it is no longer a project to add to
        archived = await allow.answer(two.ask.ask_id, Answer.ONCE, SIGNED, principal=OWNER)
        return [gone.verdict, archived.verdict]

    assert run(body()) == [AllowVerdict.NOT_ALLOWED, AllowVerdict.NOT_ALLOWED]
    assert doors.agents.calls == []


def test_an_agent_added_meanwhile_fails_without_a_second_one(doors: _Doors) -> None:
    doors.agents.verdict = AgentVerdict.ALREADY_GIVEN
    allow = control(doors)

    async def body() -> tuple[AllowVerdict, str | None]:
        (outcome,) = await allow.wanted(OWNER, None, [ToolCall("add_agent", "blog/sales")])
        assert outcome.ask is not None
        answered = await allow.answer(outcome.ask.ask_id, Answer.ONCE, SIGNED, principal=OWNER)
        return answered.verdict, answered.result

    verdict, result = run(body())
    assert verdict is AllowVerdict.FAILED
    assert result == "That project already has this agent, so nothing changed."
    assert verdicts()[-1] == "chat_allow.failed"


# ---- connect.open --------------------------------------------------------------------------------


def test_the_connect_card_changes_nothing_and_asks_nothing(doors: _Doors) -> None:
    allow = control(doors)

    async def body() -> tuple[Any, AllowVerdict]:
        (outcome,) = await allow.wanted(OWNER, None, [ToolCall("open_connect_screen", "shop/paddle")])
        late = await allow.answer(UUID(int=1), Answer.ONCE, None, principal=OWNER)
        return outcome, late.verdict

    outcome, late = run(body())
    assert (outcome.ask, outcome.ran, outcome.link) == (None, None, "shop/paddle")
    assert outcome.says.startswith("Open the Connect screen for Paddle in Shop.")
    assert "the chat never sees it" in outcome.says
    assert late is AllowVerdict.UNKNOWN
    assert verdicts()[0] == "chat_allow.linked"
    assert doors.agents.calls == []
    assert doors.projects.added == []


def test_a_connect_card_only_for_a_service_the_screen_offers(doors: _Doors) -> None:
    allow = control(doors)
    found = run(allow.wanted(OWNER, BLOG, [ToolCall("open_connect_screen", "blog/paddle")]))
    assert found == []


# ---- each change checks again by itself (belt and braces behind the asks) ---------------------------------


def test_the_kinds_refuse_by_themselves_what_the_asks_would_never_reach(doors: _Doors) -> None:
    kinds = kinds_of(doors)
    create, add = kinds[PROJECT_CREATE], kinds[AGENT_ADD]

    async def body() -> list[object]:
        found: list[object] = [
            await create.scope(SHOP_ADMIN, None, "Site"),  # no tenant role
            await create.scope(OWNER, None, "a/b"),  # a name the form refuses
            await add.card(None, "nowhere/sales"),  # a card for a target gone meanwhile still says only ours
        ]
        for act, who, target in (
            (create.act, SHOP_ADMIN, "Site"),
            (add.act, OWNER, "nowhere/sales"),
            (add.act, OWNER, "shop/ceo"),
        ):
            with pytest.raises(module.ActFailed) as failed:
                await act(who, None, target, NOW)
            found.append(failed.value.says)
        return found

    assert run(body()) == [
        None,
        None,
        "Add an agent to a project and switch it on.",
        "Your role can't add projects, so nothing was made.",
        "Your role can't add and switch on agents there, so nothing changed.",
        "That role is no longer in the library, so nothing changed.",
    ]
    assert doors.agents.calls == []
    assert doors.projects.added == []


def test_a_scope_that_refuses_a_listed_target_is_never_asked() -> None:
    async def listed(_principal: Principal, _chat: str | None) -> tuple[str, ...] | None:
        return ("first",)

    async def nowhere(_principal: Principal, _chat: str | None, _target: str) -> WorkspaceRow | None:
        return None

    async def offered_nothing(_principal: Principal, _chat: str | None) -> tuple[str, ...] | None:
        return ()

    walled = replace(module.TEST_NOTE, offer=listed, scope=nowhere)
    allow = ChatAllowControl(
        cast(Database, _Db()), TENANT, BOARD, kinds=(walled,), passkeys=_Passkeys(), clock=_Clock()
    )
    assert run(allow.wanted(OWNER, None, [ToolCall("test_note", "first")])) == []
    empty = replace(module.TEST_NOTE, offer=offered_nothing).tool_for_chat(lambda: OWNER).offer
    assert empty is not None
    assert run(empty(None)) is None  # an empty closed list: no tool at all


def test_a_card_longer_than_the_page_takes_is_cut(doors: _Doors) -> None:
    doors.rows = [WorkspaceRow(workspace_id=SHOP.workspace_id, slug="shop", name="S" * 400)]
    (outcome,) = run(control(doors).wanted(OWNER, None, [ToolCall("add_agent", "shop/sales")]))
    assert len(outcome.says) == module.MAX_SAYS
    assert outcome.says.endswith("…")


def test_free_text_that_fits_none_or_many_is_a_plain_sentence_never_an_ask(doors: _Doors) -> None:
    kinds = kinds_of(doors)
    add, create = kinds[AGENT_ADD], kinds[PROJECT_CREATE]
    choices = ("shop/sales", "blog/monitoring", "blog/sales")
    assert add.resolve("sales", choices, None) == (
        None,
        "'sales' fits more than one choice: shop/sales | blog/sales. Say which. Nothing was asked.",
    )
    assert add.resolve("monitoring", choices, None) == ("blog/monitoring", "")  # only one project lacks it
    assert add.resolve("shop/sale", choices, None) == (
        None,
        "I couldn't find 'shop/sale'. Did you mean: shop/sales | blog/sales? Nothing was asked.",
    )
    found, why = add.resolve("zzz/qqq", choices, None)
    assert found is None
    assert why.startswith("I couldn't find 'zzz/qqq'. Write it as: <project>/<role>")
    assert create.resolve("New site", (), None) == ("New site", "")  # a typed name, checked as the form does
    assert create.resolve("a/b", (), None)[0] is None


def test_the_prompt_does_not_grow_with_projects_roles_or_services(doors: _Doors, tmp_path: Path) -> None:
    def prompt(projects: int, roles: int) -> int:
        library = tmp_path / f"lib-{projects}-{roles}"
        for r in range(roles):
            pack(library, f"role{r}")
        doors.lib = load_roles(library)
        doors.rows = [
            WorkspaceRow(workspace_id=UUID(int=1000 + i), slug=f"p{i}", name=f"P{i}") for i in range(projects)
        ]

        async def body() -> list[Any]:
            return [await k.tool_for_chat(lambda: OWNER).offer(None) for k in kinds_of(doors).values()]

        tools = [t for t in run(body()) if t is not None]
        assert len(tools) == 3
        return len(tools_prompt(tools, ""))

    assert prompt(2, 2) == prompt(30, 12)
