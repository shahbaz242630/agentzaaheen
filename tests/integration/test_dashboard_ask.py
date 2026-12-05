"""Asking an agent on the laptop: one background run of the model agent, through the runner (F20 3b-2b).

Real database, runner, door and gate; the model is scripted. The ask checks
first what the run's own door would say (switched on, caps), that the role may
use a model, and that the agent is not already busy; then the run happens in
the background and its answer is a finding.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import pytest

from agentzaaheen.core.llm_gateway import ChatModel, FixedNames
from agentzaaheen.core.policy import AgentControl
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.runner import Runner, WorkspaceTools
from agentzaaheen.core.store import AgentRun, Records, WorkspaceRow
from tests.integration.conftest import ScratchDb, add_workspaces, run
from tests.integration.test_agent_mcp_tools import NAMES, Rig, rig
from tests.integration.test_custom_mcp_calls import Answer
from tests.integration.test_runner import EVA, TENANT, ZAAHEEN
from tests.integration.test_tool_loop import PAGE, SEARCH, ScriptedModel, answer, findings
from tests.unit.test_registry_roles import pack
from tools.dashboard_ask import AskVerdict, LaptopAsk
from tools.dashboard_briefs import ProjectBriefs

WORKSPACE = WorkspaceRow(EVA, "eva", "Eva")
CARD = """# Research

| | |
|---|---|
| **Held by** | AI agent |
| **Model** | {model} |
| **Highest permission** | {permission} |
| **Tools** | web.read, web.search |

## Mission
Find real problems with real evidence.
"""


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, EVA, ZAAHEEN))


def card(root: Path, name: str, model: str, permission: str = "Read") -> None:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "ROLE.md").write_text(CARD.format(model=model, permission=permission), encoding="utf-8")
    (folder / "instructions.md").write_text("Cite what you read.\n", encoding="utf-8")
    (folder / "authority.md").write_text("# Authority\n\nRead only.\n", encoding="utf-8")


@pytest.fixture
def library(tmp_path: Path) -> RoleLibrary:
    pack(tmp_path, "monitoring")  # plain code: no model
    card(tmp_path, "research", "Local open-source model")
    card(tmp_path, "ops", "Local open-source model", permission="Act")
    return load_roles(tmp_path)


class Switches:
    """The laptop switches as asking sees them, over the rig's database."""

    def __init__(self, r: Rig) -> None:
        self._r = r
        self.control = AgentControl(r.db, TENANT, r.library, r.clock)

    async def agent_control(self) -> AgentControl:
        return self.control

    async def agent_runs(self, workspace_id: UUID, agent_id: UUID) -> list[AgentRun]:
        return await Records(self._r.db.scoped(TENANT, workspace_id)).agent_runs(str(agent_id))

    async def runner(
        self, model: ChatModel | None, *, workspace_tools: WorkspaceTools | None = None
    ) -> Runner:
        r = self._r
        return Runner(
            r.db,
            TENANT,
            self.control,
            {},
            r.clock,
            model=model,
            names=FixedNames(NAMES),
            mcp_tools=r.tools,
            workspace_tools=workspace_tools,
        )


async def research_agent(r: Rig) -> UUID:
    server = await r.approve()
    agent = await r.agent("research", switched_on=True)
    await r.give(agent, server, "search")
    return agent


def test_an_asked_agent_works_in_the_background_and_leaves_a_finding(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([SEARCH, answer()])

    async def use(r: Rig) -> tuple[str, str, list[object]]:
        agent = await research_agent(r)
        r.server.answer = Answer(f"See {PAGE}.")
        asking = LaptopAsk(Switches(r), model, r.library)
        started = await asking.ask(WORKSPACE, agent, "  Find open-source status pages.  ")
        busy = await asking.ask(WORKSPACE, agent, "And another.")  # one task at a time
        await asking.wait()
        return started, busy, [f["title"] for f in await findings(r)]

    assert rig(test_db, library, use) == ("ask.started", "ask.busy", ["Status pages"])
    assert model.seen[0][1]["content"] == "Find open-source status pages."  # trimmed
    assert "Cite what you read." in model.seen[0][0]["content"]  # its own frozen pack


def test_an_asked_agent_reads_its_own_projects_brief_and_never_another(
    test_db: ScratchDb, library: RoleLibrary, tmp_path: Path
) -> None:
    briefs_folder = tmp_path / "briefs"
    briefs_folder.mkdir()
    (briefs_folder / "eva.md").write_text("Eva is a test project for real failures.\n", encoding="utf-8")
    (briefs_folder / "zaaheen.md").write_text("Zaaheen is a private memory.\n", encoding="utf-8")
    model = ScriptedModel([SEARCH, answer()])
    asked: list[str] = []
    briefs = ProjectBriefs(briefs_folder)

    def recorded(slug: str) -> str:
        asked.append(slug)
        return briefs(slug)

    async def use(r: Rig) -> str:
        agent = await research_agent(r)
        r.server.answer = Answer(f"See {PAGE}.")
        asking = LaptopAsk(Switches(r), model, r.library, briefs=recorded)
        started = await asking.ask(WORKSPACE, agent, "Find competitors.")
        await asking.wait()
        return started

    assert rig(test_db, library, use) == "ask.started"
    assert asked == ["eva"]  # looked up by the workspace asked in, only
    for step in model.seen:  # every step of the run: its own brief, never the other project's
        system = step[0]["content"]
        assert "<project_brief>\nEva is a test project for real failures.\n</project_brief>" in system
        assert "Zaaheen is a private memory" not in " ".join(m["content"] for m in step)


def test_without_a_brief_the_agent_works_as_before(
    test_db: ScratchDb, library: RoleLibrary, tmp_path: Path
) -> None:
    with_none, without = ScriptedModel([SEARCH, answer()]), ScriptedModel([SEARCH, answer()])

    async def use(r: Rig) -> None:
        agent = await research_agent(r)
        r.server.answer = Answer(f"See {PAGE}.")
        empty = LaptopAsk(Switches(r), with_none, r.library, briefs=ProjectBriefs(tmp_path))
        await empty.ask(WORKSPACE, agent, "Find competitors.")
        await empty.wait()
        await asyncio.sleep(0)
        plain = LaptopAsk(Switches(r), without, r.library)
        await plain.ask(WORKSPACE, agent, "Find competitors.")
        await plain.wait()

    rig(test_db, library, use)
    assert with_none.seen[0] == without.seen[0]
    assert "project_brief" not in with_none.seen[0][0]["content"]


def test_the_runs_own_door_answers_first(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[str]:
        off = await r.agent("ops")  # given, never switched on
        asking = LaptopAsk(Switches(r), ScriptedModel([]), r.library)
        return [await asking.ask(WORKSPACE, off, "Look."), await asking.ask(WORKSPACE, UUID(int=1), "Look.")]

    assert rig(test_db, library, use) == ["run.workspace_off", "run.no_agent"]


def test_a_role_without_a_model_or_no_model_at_all_is_refused(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> list[str]:
        code_only = await r.agent("monitoring", switched_on=True)
        research = await r.agent("research", switched_on=True)
        with_model = LaptopAsk(Switches(r), ScriptedModel([]), r.library)
        without = LaptopAsk(Switches(r), None, r.library)
        return [
            await with_model.ask(WORKSPACE, code_only, "Look."),
            await without.ask(WORKSPACE, research, "Look."),
            await with_model.ask(WORKSPACE, research, "   "),
        ]

    assert rig(test_db, library, use) == [AskVerdict.NO_MODEL, AskVerdict.NO_MODEL, AskVerdict.EMPTY]


def test_a_role_no_longer_in_the_library_is_refused(
    test_db: ScratchDb, library: RoleLibrary, tmp_path: Path
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    smaller = load_roles(empty)

    async def use(r: Rig) -> str:
        agent = await research_agent(r)
        return await LaptopAsk(Switches(r), ScriptedModel([]), smaller).ask(WORKSPACE, agent, "Look.")

    assert rig(test_db, library, use) == AskVerdict.UNKNOWN_ROLE


def test_the_run_ending_badly_still_frees_the_agent(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> tuple[str, str]:
        agent = await research_agent(r)
        asking = LaptopAsk(Switches(r), ScriptedModel(["no block"] * 3), r.library)
        first = await asking.ask(WORKSPACE, agent, "Look.")
        await asking.wait()
        await asyncio.sleep(0)
        return first, await asking.ask(WORKSPACE, agent, "Again.")

    assert rig(test_db, library, use) == ("ask.started", "ask.started")


def test_the_agents_answers_are_its_own_runs_newest_first(test_db: ScratchDb, library: RoleLibrary) -> None:
    model = ScriptedModel([SEARCH, answer(), "no block", "no block", "no block"])

    async def use(r: Rig) -> tuple[bool, list[tuple[str, str | None, list[str], list[str]]], bool, int]:
        agent = await research_agent(r)
        r.server.answer = Answer(f"See {PAGE}.")
        asking = LaptopAsk(Switches(r), model, r.library)
        await asking.ask(WORKSPACE, agent, "Find status pages.")
        await asking.wait()
        r.clock.now += timedelta(minutes=1)  # a later run: "newest first" must not depend on chance
        await asking.ask(WORKSPACE, agent, "Again.")
        working_now = (await asking.answers(WORKSPACE, agent))[0]
        await asking.wait()
        working, runs = await asking.answers(WORKSPACE, agent)
        other = await r.agent("ops")
        shown = [
            (
                run.outcome,
                run.error_code,
                [f.title for f in run.findings],
                [str(e.url) for f in run.findings for e in f.evidence if e.url],
            )
            for run in runs
        ]
        return working_now, shown, working, len((await asking.answers(WORKSPACE, other))[1])

    working_now, shown, working, others = rig(test_db, library, use)
    assert working_now is True  # while the second task runs
    assert working is False
    assert shown == [
        ("could_not_run", "run.needs_a_look", [], []),  # the newest first: the second ask failed
        ("ok", None, ["Status pages"], [PAGE]),
    ]
    assert others == 0  # another agent's runs are not this one's


def test_listing_an_agents_runs_has_bounds(test_db: ScratchDb) -> None:
    async def body() -> None:
        from tests.integration.conftest import open_db  # noqa: PLC0415  # only here

        async with open_db(test_db.app_url) as db:
            await Records(db.scoped(TENANT, EVA)).agent_runs("x", limit=21)

    with pytest.raises(ValueError, match="list 1 to"):
        run(body())
