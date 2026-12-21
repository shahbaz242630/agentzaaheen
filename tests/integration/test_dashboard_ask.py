"""Giving an agent a task on the laptop: kept, then worked in the background through the runner.

Real database, runner, door and gate; the model is scripted. The ask checks
first what the run's own door would say (switched on, caps), that the role may
use a model, and that the agent does not already have too many tasks waiting;
then the task is kept as queued (0058), the agent's worker runs it, its answer
is a finding, and the task ends finished or failed and waits for the bell.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Sequence
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import pytest

from agentzaaheen.core.llm_gateway import ChatModel, FixedNames
from agentzaaheen.core.policy import AgentControl, AuditDraft, Ledger
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.runner import Runner, WorkspaceTools
from agentzaaheen.core.store import (
    AgentRun,
    AgentTask,
    AgentTasks,
    AuditRows,
    Records,
    StoreError,
    StoreErrorCode,
    TaskState,
    WorkspaceRow,
)
from tests.fixtures.principals import OWNER
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run
from tests.integration.test_agent_mcp_tools import NAMES, Rig, rig
from tests.integration.test_custom_mcp_calls import Answer
from tests.integration.test_runner import EVA, TENANT, ZAAHEEN
from tests.integration.test_tool_loop import PAGE, SEARCH, ScriptedModel, answer, findings
from tests.unit.test_registry_roles import pack
from tools.dashboard_ask import MAX_WAITING, AskVerdict, LaptopAsk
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

    async def runs_by_id(self, workspace_id: UUID, run_ids: Sequence[UUID]) -> list[AgentRun]:
        return await Records(self._r.db.scoped(TENANT, workspace_id)).runs_by_id(run_ids)

    async def agent_tasks(self, workspace_id: UUID) -> AgentTasks:
        return AgentTasks(self._r.db.scoped(TENANT, workspace_id))

    async def record(self, draft: AuditDraft) -> None:
        await Ledger(self._r.db, TENANT).record(draft)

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


ME = OWNER.actor


def asker(r: Rig, model: ChatModel | None, *, briefs: Callable[[str], str] | None = None) -> LaptopAsk:
    return LaptopAsk(Switches(r), model, r.library, clock=r.clock, briefs=briefs)


async def research_agent(r: Rig) -> UUID:
    server = await r.approve()
    agent = await r.agent("research", switched_on=True)
    await r.give(agent, server, "search")
    return agent


def test_a_task_is_kept_and_worked_in_the_background_and_leaves_a_finding(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([SEARCH, answer(), "no block", "no block", "no block"])

    async def use(r: Rig) -> tuple[list[str], list[tuple[TaskState, str | None, str]], list[object], object]:
        agent = await research_agent(r)
        r.server.answer = Answer(f"See {PAGE}.")
        asking = asker(r, model)
        first = await asking.ask(WORKSPACE, agent, "  Find open-source status pages.  ", actor=ME)
        r.clock.now += timedelta(seconds=1)
        second = await asking.ask(WORKSPACE, agent, "And another.", actor=ME)  # waits for the first
        await asking.wait()
        views = await asking.tasks(WORKSPACE, agent)
        shown = [(v.task.state, v.task.code, v.task.task) for v in views]
        audit = await AuditRows(r.db.scoped(TENANT)).all_rows()
        given = [(a.action, a.reason_code, a.details) for a in audit if a.action == "agents.task_given"]
        return [first.verdict, second.verdict], shown, [f["title"] for f in await findings(r)], given

    verdicts, shown, titles, given = rig(test_db, library, use)
    assert verdicts == ["ask.started", "ask.started"]
    assert shown == [  # newest first: the second ran after the first, and its answer was refused
        (TaskState.FAILED, "run.needs_a_look.loop.one_block", "And another."),
        (TaskState.FINISHED, None, "Find open-source status pages."),  # trimmed
    ]
    assert titles == ["Status pages"]
    assert model.seen[0][1]["content"] == "Find open-source status pages."
    assert "Cite what you read." in model.seen[0][0]["content"]  # its own frozen pack
    assert given == [  # audited with the task's length, never its words
        ("agents.task_given", "ask.started", {"verdict": "ask.started", "chars": 30}),
        ("agents.task_given", "ask.started", {"verdict": "ask.started", "chars": 12}),
    ]


def test_a_finished_task_shows_its_answers_and_waits_for_the_bell(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([SEARCH, answer()])
    told: list[tuple[str, str]] = []

    async def phone(title: str, message: str) -> None:
        told.append((title, message))

    async def use(r: Rig) -> tuple[list[str], list[str], int, int, object]:
        agent = await research_agent(r)
        r.server.answer = Answer(f"See {PAGE}.")
        asking = LaptopAsk(Switches(r), model, r.library, clock=r.clock, phone=phone)
        await asking.ask(WORKSPACE, agent, "Find a secret plan.", actor=ME)
        await asking.wait()
        (view,) = await asking.tasks(WORKSPACE, agent)
        answers = [f.title for f in view.run.findings] if view.run else []
        bell = await asking.unseen([WORKSPACE])
        lines = [f"{u.agent_title}: {u.task.task}" for u in bell]
        marked = await asking.seen(WORKSPACE, None)
        again = await asking.seen(WORKSPACE, None)
        latest = (await asking.latest(WORKSPACE))[agent]
        return answers, lines, marked, again + len(await asking.unseen([WORKSPACE])), latest.seen_at

    answers, lines, marked, after, seen_at = rig(test_db, library, use)
    assert answers == ["Status pages"]
    assert lines == ["Research: Find a secret plan."]
    assert (marked, after) == (1, 0)
    assert seen_at is not None
    assert told == [("Research finished a task", "In Eva. Open Agent Zaaheen to read it.")]
    assert "secret plan" not in " ".join(t + m for t, m in told)  # never the task's words


def test_an_agent_takes_at_most_a_few_tasks_waiting(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[str]:
        agent = await research_agent(r)
        tasks = AgentTasks(r.db.scoped(TENANT, EVA))
        asking = asker(r, ScriptedModel([]))
        for n in range(MAX_WAITING):  # kept straight in the table: no worker takes them in this test
            await tasks.add(
                AgentTask(UUID(int=100 + n), agent, f"Task {n}.", ME, r.clock(), TaskState.QUEUED)
            )
        return [(await asking.ask(WORKSPACE, agent, "One more.", actor=ME)).verdict]

    assert rig(test_db, library, use) == [AskVerdict.BUSY]


def test_at_start_a_running_task_is_interrupted_and_queued_ones_are_worked(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([SEARCH, answer()])

    async def use(r: Rig) -> list[tuple[str, TaskState, str | None]]:
        agent = await research_agent(r)
        r.server.answer = Answer(f"See {PAGE}.")
        tasks = AgentTasks(r.db.scoped(TENANT, EVA))
        await tasks.add(AgentTask(UUID(int=200), agent, "Cut off.", ME, r.clock(), TaskState.QUEUED))
        assert await tasks.claim(agent, r.clock()) is not None  # it was running when the dashboard stopped
        r.clock.now += timedelta(seconds=1)
        await tasks.add(AgentTask(UUID(int=201), agent, "Never started.", ME, r.clock(), TaskState.QUEUED))
        asking = LaptopAsk(Switches(r), model, r.library, clock=r.clock, workspaces=lambda: [WORKSPACE])
        await asking.start()
        await asking.wait()
        return [(t.task, t.state, t.code) for t in await tasks.of_agent(agent)]

    assert rig(test_db, library, use) == [
        ("Never started.", TaskState.FINISHED, None),
        ("Cut off.", TaskState.FAILED, "task.interrupted"),
    ]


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
        asking = asker(r, model, briefs=recorded)
        started = await asking.ask(WORKSPACE, agent, "Find competitors.", actor=ME)
        await asking.wait()
        return started.verdict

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
        empty = asker(r, with_none, briefs=ProjectBriefs(tmp_path))
        await empty.ask(WORKSPACE, agent, "Find competitors.", actor=ME)
        await empty.wait()
        await asyncio.sleep(0)
        plain = asker(r, without)
        await plain.ask(WORKSPACE, agent, "Find competitors.", actor=ME)
        await plain.wait()

    rig(test_db, library, use)
    # The board differs: the second run also reads the first task's notes (ADR-049), and its own first
    # finding (agent quality, 21 Dec); nothing else does.
    assert [_without_board(m) for m in with_none.seen[0]] == [_without_board(m) for m in without.seen[0]]
    assert "earlier_findings" in without.seen[0][0]["content"]
    assert "project_brief" not in with_none.seen[0][0]["content"]


def _without_board(message: dict[str, str]) -> dict[str, str]:
    board = re.compile(
        r"<board_messages.*?</board_messages>|Your earlier findings.*?</earlier_findings>\n", re.DOTALL
    )
    return {**message, "content": board.sub("", message["content"])}


def test_the_runs_own_door_answers_first(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[str]:
        off = await r.agent("ops")  # given, never switched on
        asking = asker(r, ScriptedModel([]))
        return [
            (await asking.ask(WORKSPACE, off, "Look.", actor=ME)).verdict,
            (await asking.ask(WORKSPACE, UUID(int=1), "Look.", actor=ME)).verdict,
        ]

    assert rig(test_db, library, use) == ["run.workspace_off", "run.no_agent"]


def test_a_role_without_a_model_or_no_model_at_all_is_refused(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> list[str]:
        code_only = await r.agent("monitoring", switched_on=True)
        research = await r.agent("research", switched_on=True)
        with_model = asker(r, ScriptedModel([]))
        without = asker(r, None)
        return [
            (await with_model.ask(WORKSPACE, code_only, "Look.", actor=ME)).verdict,
            (await without.ask(WORKSPACE, research, "Look.", actor=ME)).verdict,
            (await with_model.ask(WORKSPACE, research, "   ", actor=ME)).verdict,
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
        asking = LaptopAsk(Switches(r), ScriptedModel([]), smaller, clock=r.clock)
        return (await asking.ask(WORKSPACE, agent, "Look.", actor=ME)).verdict

    assert rig(test_db, library, use) == AskVerdict.UNKNOWN_ROLE


def test_the_run_ending_badly_still_frees_the_agent(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> tuple[str, str]:
        agent = await research_agent(r)
        asking = asker(r, ScriptedModel(["no block"] * 3))
        first = await asking.ask(WORKSPACE, agent, "Look.", actor=ME)
        await asking.wait()
        await asyncio.sleep(0)
        return first.verdict, (await asking.ask(WORKSPACE, agent, "Again.", actor=ME)).verdict

    assert rig(test_db, library, use) == ("ask.started", "ask.started")


def test_the_agents_answers_are_its_own_runs_newest_first(test_db: ScratchDb, library: RoleLibrary) -> None:
    model = ScriptedModel([SEARCH, answer(), "no block", "no block", "no block"])

    async def use(r: Rig) -> tuple[bool, list[tuple[str, str | None, list[str], list[str]]], bool, int]:
        agent = await research_agent(r)
        r.server.answer = Answer(f"See {PAGE}.")
        asking = asker(r, model)
        await asking.ask(WORKSPACE, agent, "Find status pages.", actor=ME)
        await asking.wait()
        r.clock.now += timedelta(minutes=1)  # a later run: "newest first" must not depend on chance
        await asking.ask(WORKSPACE, agent, "Again.", actor=ME)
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


class BrokenRunner(Switches):
    """The runner cannot be had: the database, then anything else."""

    def __init__(self, r: Rig, error: Exception) -> None:
        super().__init__(r)
        self.error = error

    async def runner(
        self, model: ChatModel | None, *, workspace_tools: WorkspaceTools | None = None
    ) -> Runner:
        raise self.error


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (StoreError(StoreErrorCode.UNAVAILABLE, "down"), "store.unavailable"),
        (RuntimeError("boom"), "task.error"),
    ],
)
def test_a_task_whose_run_breaks_ends_failed_and_says_so(
    test_db: ScratchDb, library: RoleLibrary, error: Exception, code: str | None
) -> None:
    told: list[str] = []

    async def phone(title: str, message: str) -> None:
        told.append(title)

    async def use(r: Rig) -> tuple[TaskState, str | None]:
        agent = await research_agent(r)
        asking = LaptopAsk(BrokenRunner(r, error), ScriptedModel([]), r.library, clock=r.clock, phone=phone)
        await asking.ask(WORKSPACE, agent, "Look.", actor=ME)
        await asking.wait()
        (task,) = await AgentTasks(r.db.scoped(TENANT, EVA)).of_agent(agent)
        return task.state, task.code

    assert rig(test_db, library, use) == (TaskState.FAILED, code)
    assert told == ["Research could not finish a task"]


class NoTasks(Switches):
    """The tasks table cannot be read at start."""

    async def agent_tasks(self, workspace_id: UUID) -> AgentTasks:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")


def test_a_workspace_whose_tasks_cannot_be_read_at_start_is_skipped(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> int:
        asking = LaptopAsk(NoTasks(r), None, r.library, clock=r.clock, workspaces=lambda: [WORKSPACE])
        await asking.start()  # logged, never raised
        await asking.wait()
        return 0

    assert rig(test_db, library, use) == 0


class SlowModel:
    """A model that never answers until cancelled."""

    model_id = "slow"

    async def chat(self, messages: object, *, max_tokens: int, temperature: float) -> str:
        await asyncio.Event().wait()
        return ""


def test_closing_stops_a_working_agent_and_the_next_start_marks_it_interrupted(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> tuple[TaskState, str | None]:
        agent = await research_agent(r)
        asking = LaptopAsk(Switches(r), SlowModel(), r.library, clock=r.clock)
        await asking.ask(WORKSPACE, agent, "Look.", actor=ME)
        for _ in range(50):  # let the worker take the task and start its run
            await asyncio.sleep(0.01)
        await asking.close()
        later = LaptopAsk(Switches(r), None, r.library, clock=r.clock, workspaces=lambda: [WORKSPACE])
        await later.start()
        (task,) = await AgentTasks(r.db.scoped(TENANT, EVA)).of_agent(agent)
        return task.state, task.code

    assert rig(test_db, library, use) == (TaskState.FAILED, "task.interrupted")


def test_the_bell_list_has_bounds(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            tasks = AgentTasks(db.scoped(TENANT, EVA))
            for wrong in (0, 10_000):
                with pytest.raises(ValueError, match="list 1 to"):
                    await tasks.unseen(limit=wrong)

    run(body())
