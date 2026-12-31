"""A run uses only the tools its role's frozen job card names (F15 slice 1, hr/tools/INVENTORY.md).

Against the real database and the real runner: a code agent asking for a tool
its card does not name is refused before it starts; a model agent is given
exactly the card's tools that exist and fit its permission, nothing more; and
it is the **frozen** card that counts, so a pack edited after the role was
given widens nothing until the role is given again.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from uuid import UUID

import pytest

from agentzaaheen.core.policy import AgentControl, Budget, Target
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.runner import RunCode, Runner, RunTicket
from agentzaaheen.core.runner.agent import AgentResult
from agentzaaheen.core.runner.door import ToolRun
from agentzaaheen.core.store import Database
from tests.integration.conftest import ScratchDb, open_db, run
from tests.integration.test_runner import EVA, TENANT, TOOLS, Clock, FakeAgent, _ready, runner
from tests.integration.test_runner import _workspaces as _workspaces  # noqa: PLC0414  # the same projects
from tests.unit.test_log_door_lines import lines
from tests.unit.test_registry_roles import pack

BUDGET = Budget(steps=2, tokens=100, seconds=30)


@dataclass(frozen=True)
class TakesTools:
    """A model agent as the runner sees it: it takes the tools its card names (``with_tools``)."""

    role_id: str = "monitoring"
    tools: frozenset[str] = frozenset()
    budget: Budget = BUDGET
    seen: list[frozenset[str]] = field(default_factory=list, compare=False)

    def with_tools(self, tools: frozenset[str]) -> TakesTools:
        return replace(self, tools=tools)

    async def run(self, ticket: RunTicket) -> AgentResult:
        self.seen.append(frozenset(t.name for t in ticket.door.tools) if ticket.door else frozenset())
        return AgentResult()


async def _answer(_args: Mapping[str, object], _target: Target | None) -> str:
    return "an answer"


# Each read has a function behind it, so the run is offered it (a read with none is left out).
RUNS = {"uptime.read": _answer, "read.t1": _answer}


def answering(db: Database, library: RoleLibrary, runs: Mapping[str, ToolRun] = RUNS) -> Runner:
    tick = Clock()
    return Runner(db, TENANT, AgentControl(db, TENANT, library, tick), TOOLS, tick, tool_runs=runs)


def _library(root: Path, tools: str, permission: str = "Read") -> RoleLibrary:
    pack(root, "monitoring", permission=permission, tools=tools)
    return load_roles(root)


async def _given(db: Database, library: RoleLibrary) -> UUID:
    return await _ready(db, library)


def test_a_tool_the_card_does_not_name_is_refused_before_the_run(test_db: ScratchDb, tmp_path: Path) -> None:
    library = _library(tmp_path, "uptime.read")

    async def body() -> tuple[str | None, str | None]:
        async with open_db(test_db.app_url) as db:
            agent = await _given(db, library)
            named = await runner(db, library).run(EVA, agent, FakeAgent(tools=frozenset({"uptime.read"})))
            other = await runner(db, library).run(EVA, agent, FakeAgent(tools=frozenset({"read.t1"})))
            return named.code, other.code

    named, other = run(body())
    assert named is None
    assert other == RunCode.TOOL_NOT_IN_ROLE.value


@pytest.mark.parametrize(
    ("row", "permission", "offered"),
    [
        ("uptime.read, read.t1, web.search", "Read", {"uptime.read", "read.t1"}),  # web.search not built
        ("uptime.read, notes.draft", "Read", {"uptime.read"}),  # a draft tool is above Read
        ("uptime.read, notes.draft", "Draft", {"uptime.read", "notes.draft"}),
        ("None", "Draft", set()),
    ],
)
def test_a_model_agent_gets_exactly_its_cards_tools_that_exist_and_fit(
    test_db: ScratchDb, tmp_path: Path, row: str, permission: str, offered: set[str]
) -> None:
    library = _library(tmp_path, row, permission)
    agent_work = TakesTools()

    async def body() -> str | None:
        async with open_db(test_db.app_url) as db:
            agent = await _given(db, library)
            return (await answering(db, library).run(EVA, agent, agent_work)).code

    assert run(body()) is None
    assert agent_work.seen == [frozenset(offered)]


def test_a_read_with_no_function_is_not_offered_to_a_model_and_the_log_says_so(
    test_db: ScratchDb, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    library = _library(tmp_path, "uptime.read, read.t1, notes.draft", "Draft")
    model, code = TakesTools(), FakeAgent(tools=frozenset({"uptime.read"}))

    async def body() -> list[str | None]:
        async with open_db(test_db.app_url) as db:
            agent = await _given(db, library)
            some = answering(db, library, {"read.t1": _answer})
            return [(await some.run(EVA, agent, work)).code for work in (model, code)]

    assert run(body()) == [None, None]  # the code agent, given its data, runs as before
    assert model.seen == [frozenset({"read.t1", "notes.draft"})]  # a draft becomes a proposal: kept
    (said,) = lines(capsys, "agent_tools_cannot_run")
    assert said["tools"] == "uptime.read"


def test_the_frozen_card_counts_not_a_pack_edited_since(test_db: ScratchDb, tmp_path: Path) -> None:
    library = _library(tmp_path / "v1", "uptime.read")
    widened = _library(tmp_path / "v2", "uptime.read, read.t1")  # the same role, edited after it was given
    agent_work = TakesTools()

    async def body() -> tuple[str | None, str | None]:
        async with open_db(test_db.app_url) as db:
            agent = await _given(db, library)
            asked = await runner(db, widened).run(EVA, agent, FakeAgent(tools=frozenset({"read.t1"})))
            model = await answering(db, widened).run(EVA, agent, agent_work)
            return asked.code, model.code

    asked, model = run(body())
    assert asked == RunCode.TOOL_NOT_IN_ROLE.value
    assert model is None
    assert agent_work.seen == [frozenset({"uptime.read"})]
