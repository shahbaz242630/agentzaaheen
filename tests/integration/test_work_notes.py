"""Every task given to an agent leaves notes on its project's board (ADR-049 slice a).

Real database, runner, leak check and turn limit; the model is scripted. A task
posts "started" when its worker takes it, then "finished" (its first answer's
title) or "blocked" (why, in plain words) answering it, in the ``project``
channel, under the agent's own name. The run shares the task's id, so each note
names its task. A note that is held back, refused by the turn limit or not
saved never changes how the task ends.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.llm_gateway import ChatModel
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.runner import NoteVerdict, Runner, RunReport, WorkNote, WorkspaceTools, WorkStep
from agentzaaheen.core.store import (
    AgentRun,
    AgentTask,
    AgentTasks,
    AuditRows,
    Board,
    BoardChannel,
    BoardKind,
    BoardMessage,
    Records,
    RoleVersionRows,
    StoreError,
    StoreErrorCode,
    TaskState,
)
from tests.integration.conftest import ScratchDb, add_workspaces, run
from tests.integration.test_agent_mcp_tools import Rig, rig
from tests.integration.test_custom_mcp_calls import Answer
from tests.integration.test_dashboard_ask import ME, WORKSPACE, Switches, asker, card, research_agent
from tests.integration.test_runner import EVA, TENANT, ZAAHEEN
from tests.integration.test_tool_loop import PAGE, SEARCH, ScriptedModel, answer
from tests.unit.test_registry_roles import pack
from tools.dashboard_ask import LaptopAsk

KEY = "sk_live_" + "a" * 24  # looks like a secret key to the leak check (never a real one)


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, EVA, ZAAHEEN))


@pytest.fixture
def library(tmp_path: Path) -> RoleLibrary:
    pack(tmp_path, "monitoring")
    card(tmp_path, "research", "Local open-source model")
    card(tmp_path, "support", "Local open-source model (reads customers' emails)")
    return load_roles(tmp_path)


async def notes(r: Rig) -> list[BoardMessage]:
    """The board's messages, oldest first."""
    return list(reversed(await Board(r.db.scoped(TENANT, EVA)).newest(50)))


async def audit(r: Rig, action: str) -> list[tuple[str, str, dict[str, object]]]:
    rows = await AuditRows(r.db.scoped(TENANT)).all_rows()
    return [(str(a.outcome), a.reason_code, dict(a.details)) for a in rows if a.action == action]


async def working_agent(r: Rig, role: str = "research") -> UUID:
    if role == "research":
        agent = await research_agent(r)
    else:
        server = await r.approve()
        agent = await r.agent(role, switched_on=True)
        await r.give(agent, server, "search")
    r.server.answer = Answer(f"See {PAGE}.")
    return agent


def test_a_finished_task_posts_started_then_finished_answering_it(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([SEARCH, answer()])

    async def use(
        r: Rig,
    ) -> tuple[list[BoardMessage], object, object, list[tuple[str, str, dict[str, object]]]]:
        agent = await working_agent(r)
        asking = asker(r, model)
        await asking.ask(WORKSPACE, agent, "Find open-source status pages.\nSecond line.", actor=ME)
        await asking.wait()
        (task,) = await AgentTasks(r.db.scoped(TENANT, EVA)).of_agent(agent)
        record = await Records(r.db.scoped(TENANT, EVA)).get_run(task.task_id)
        return await notes(r), task, record, await audit(r, "board.message_posted")

    found, task, record, posted = rig(test_db, library, use)
    started, finished = found
    assert task.state is TaskState.FINISHED  # type: ignore[attr-defined]
    assert task.run_id == task.task_id  # type: ignore[attr-defined]  # the run shares the task's id
    assert record is not None
    assert started.body == "Research started: Find open-source status pages."
    assert finished.body == "Research finished: Status pages"
    for note in found:
        assert note.author.startswith("agent:")
        assert note.role == "research"
        assert note.channel is BoardChannel.PROJECT
        assert note.kind is BoardKind.DISCUSSION
        assert note.run_id == note.task_id == task.task_id  # type: ignore[attr-defined]
        assert note.customer_side is False
    assert started.thread == started.id
    assert finished.thread == started.id  # it answers the started note
    assert [(o, c, d["stage"]) for o, c, d in posted] == [
        ("allow", "run.ok", "started"),
        ("allow", "run.ok", "finished"),
    ]
    assert all(d["task_id"] == str(task.task_id) for _, _, d in posted)  # type: ignore[attr-defined]


def test_a_task_that_found_nothing_or_was_refused_says_so(test_db: ScratchDb, library: RoleLibrary) -> None:
    model = ScriptedModel(["no block"] * 3)

    async def use(r: Rig) -> tuple[list[str], TaskState]:
        agent = await working_agent(r)
        asking = asker(r, model)
        await asking.ask(WORKSPACE, agent, "Look.", actor=ME)
        await asking.wait()
        (task,) = await AgentTasks(r.db.scoped(TENANT, EVA)).of_agent(agent)
        return [n.body for n in await notes(r)], task.state

    bodies, state = rig(test_db, library, use)
    assert state is TaskState.FAILED
    assert bodies == [
        "Research started: Look.",
        "Research is blocked: It kept answering in the wrong shape, so it stopped. Its last answer was "
        "refused: it did not write exactly one tool block or one answer block. Give the task again in "
        "other words; report it to Claude with the code if it repeats.",
    ]


def test_a_task_the_runner_does_not_start_is_blocked_in_plain_words(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> tuple[list[str], TaskState, str | None]:
        agent = await r.agent("research")  # its project's agents are not switched on
        tasks = AgentTasks(r.db.scoped(TENANT, EVA))
        await tasks.add(AgentTask(uuid4(), agent, "Look.", ME, r.clock(), TaskState.QUEUED))
        asking = LaptopAsk(
            Switches(r), ScriptedModel([]), r.library, clock=r.clock, workspaces=lambda: [WORKSPACE]
        )
        await asking.start()  # picks up the queued task
        await asking.wait()
        (task,) = await tasks.of_agent(agent)
        return [n.body for n in await notes(r)], task.state, task.code

    bodies, state, code = rig(test_db, library, use)
    assert (state, code) == (TaskState.FAILED, "run.workspace_off")
    assert bodies == [
        "Research started: Look.",
        "Research is blocked: It did not run: this project's agents are switched off. "
        "Switch the project's agents on, then give the task again.",
    ]


def test_a_note_holding_a_secret_is_held_back_and_the_task_still_finishes(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([SEARCH, answer()])

    async def use(r: Rig) -> tuple[list[BoardMessage], TaskState, list[tuple[str, str, dict[str, object]]]]:
        agent = await working_agent(r)
        asking = asker(r, model)
        await asking.ask(WORKSPACE, agent, f"Check the key {KEY}.", actor=ME)
        await asking.wait()
        (task,) = await AgentTasks(r.db.scoped(TENANT, EVA)).of_agent(agent)
        return await notes(r), task.state, await audit(r, "board.message_held_back")

    found, state, held = rig(test_db, library, use)
    assert state is TaskState.FINISHED
    assert [n.body for n in found] == ["Research finished: Status pages"]  # its own conversation
    assert found[0].thread == found[0].id
    assert KEY not in " ".join(n.body for n in found)
    assert [(o, c, d["stage"]) for o, c, d in held] == [("deny", "run.message_held_back", "started")]
    assert KEY not in str(held)


def test_the_turn_limit_refuses_a_late_answer_and_says_so(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> tuple[list[NoteVerdict], list[str], list[tuple[str, str, dict[str, object]]]]:
        agent = await working_agent(r)
        board = (await Switches(r).runner(None)).work_board()
        task = uuid4()
        first = await board.post("eva", EVA, WorkNote(task, agent, WorkStep.STARTED, "Research started: x."))
        r.clock.now += timedelta(hours=25)  # the conversation closed to agents meanwhile
        late = WorkNote(task, agent, WorkStep.FINISHED, "Research finished: y.", answers=first.message_id)
        second = await board.post("eva", EVA, late)
        return (
            [first.verdict, second.verdict],
            [n.body for n in await notes(r)],
            await audit(r, "board.message_refused"),
        )

    verdicts, bodies, refused = rig(test_db, library, use)
    assert verdicts == [NoteVerdict.POSTED, NoteVerdict.THREAD_CLOSED]
    assert bodies == ["Research started: x."]
    assert [(o, c, d["why"], d["stage"]) for o, c, d in refused] == [
        ("deny", "run.message_refused", "board.thread_closed", "finished")
    ]


def test_a_refused_or_unsaved_note_never_changes_how_the_task_ends(
    test_db: ScratchDb, library: RoleLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = ScriptedModel([SEARCH, answer()])
    calls: list[str] = []

    async def closed_then_down(self: Board, message: BoardMessage) -> bool:
        calls.append(message.body)
        if len(calls) == 1:
            return False
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    monkeypatch.setattr(Board, "add_work_note", closed_then_down)

    async def use(r: Rig) -> tuple[TaskState, int]:
        agent = await working_agent(r)
        asking = asker(r, model)
        await asking.ask(WORKSPACE, agent, "Find status pages.", actor=ME)
        await asking.wait()
        (task,) = await AgentTasks(r.db.scoped(TENANT, EVA)).of_agent(agent)
        return task.state, len(await Records(r.db.scoped(TENANT, EVA)).agent_runs(str(agent)))

    assert rig(test_db, library, use) == (TaskState.FINISHED, 1)
    assert calls == ["Research started: Find status pages.", "Research finished: Status pages"]


def test_a_role_that_works_with_customers_posts_customer_side(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([SEARCH, answer()])

    async def use(r: Rig) -> list[bool]:
        agent = await working_agent(r, "support")
        asking = asker(r, model)
        await asking.ask(WORKSPACE, agent, "Look.", actor=ME)
        await asking.wait()
        return [n.customer_side for n in await notes(r)]

    assert rig(test_db, library, use) == [True, True]


def test_a_run_shown_customer_words_posts_its_finished_note_customer_side(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([SEARCH, answer()])

    async def use(r: Rig) -> list[tuple[str, bool]]:
        agent = await working_agent(r)
        said = BoardMessage(
            id=uuid4(),
            tenant_id=TENANT,
            project_id=EVA,
            author=f"user:{uuid4()}",
            kind=BoardKind.DISCUSSION,
            body="A note about a customer's ticket.",
            posted_at=r.clock(),
            customer_side=True,
        )
        await Board(r.db.scoped(TENANT, EVA)).add(said)
        asking = asker(r, model)
        await asking.ask(WORKSPACE, agent, "Look.", actor=ME)
        await asking.wait()
        return [(n.body, n.customer_side) for n in (await notes(r))[1:]]

    assert rig(test_db, library, use) == [
        ("Research started: Look.", False),  # the person's words, before the run read anything
        ("Research finished: Status pages", True),  # its answer may hold what it read
    ]


def test_a_task_interrupted_by_a_stop_is_blocked_at_the_next_start(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> tuple[list[tuple[str, bool]], str | None]:
        agent = await working_agent(r)
        tasks = AgentTasks(r.db.scoped(TENANT, EVA))
        await tasks.add(AgentTask(uuid4(), agent, "Look.", ME, r.clock(), TaskState.QUEUED))
        await tasks.claim(agent, r.clock())  # running when the dashboard stopped
        later = LaptopAsk(Switches(r), None, r.library, clock=r.clock, workspaces=lambda: [WORKSPACE])
        await later.start()
        await later.wait()
        (task,) = await tasks.of_agent(agent)
        return [(n.body, n.is_answer) for n in await notes(r)], task.code

    found, code = rig(test_db, library, use)
    assert code == "task.interrupted"
    assert found == [
        (
            "Research is blocked: The dashboard stopped while it worked. "
            "Give the task again if you still need it.",
            False,  # its own conversation: the started note may be long closed
        )
    ]


def test_a_note_for_a_missing_agent_or_without_its_card_is_handled(
    test_db: ScratchDb, library: RoleLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_pack(self: RoleVersionRows, role: str, version: str) -> None:
        return None

    async def use(r: Rig) -> tuple[NoteVerdict, NoteVerdict, list[bool]]:
        agent = await working_agent(r)
        board = (await Switches(r).runner(None)).work_board()
        gone = await board.post(
            "eva", EVA, WorkNote(uuid4(), uuid4(), WorkStep.STARTED, "Someone started: x.")
        )
        monkeypatch.setattr(RoleVersionRows, "get", no_pack)
        kept = await board.post(
            "eva", EVA, WorkNote(uuid4(), agent, WorkStep.STARTED, "Research started: y.")
        )
        return gone.verdict, kept.verdict, [n.customer_side for n in await notes(r)]

    gone, kept, sides = rig(test_db, library, use)
    assert (gone, kept) == (NoteVerdict.NOT_SAVED, NoteVerdict.POSTED)
    assert sides == [True]  # without its card the role's rule is unknown: kept from cloud-model heads


def test_a_note_names_no_task_when_the_run_worked_none(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> list[UUID | None]:
        agent = await working_agent(r)
        board = (await Switches(r).runner(None)).work_board()
        await board.post("eva", EVA, WorkNote(uuid4(), agent, WorkStep.STARTED, "Research started: z."))
        return [n.task_id for n in await notes(r)]

    assert rig(test_db, library, use) == [None]  # no such task: nothing to open


class _BreaksMidRun(Runner):
    async def run(self, *args: object, **kwargs: object) -> RunReport:
        raise RuntimeError("boom")


class _Unreadable(Switches):
    """The run breaks after its started note, or its answers cannot be read back."""

    def __init__(self, r: Rig, *, breaks: bool) -> None:
        super().__init__(r)
        self.breaks = breaks

    async def runner(
        self, model: ChatModel | None, *, workspace_tools: WorkspaceTools | None = None
    ) -> Runner:
        made = await super().runner(model, workspace_tools=workspace_tools)
        if self.breaks:
            made.__class__ = _BreaksMidRun
        return made

    async def runs_by_id(self, workspace_id: UUID, run_ids: Sequence[UUID]) -> list[AgentRun]:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")


@pytest.mark.parametrize(
    ("breaks", "last"),
    [
        (True, "Research is blocked: Its run broke in a way nothing else names. Report it to Claude"),
        (False, "Research finished: 1 answer."),  # its answer's title could not be read back
    ],
)
def test_a_run_that_breaks_or_whose_answer_cannot_be_read_still_leaves_its_notes(
    test_db: ScratchDb, library: RoleLibrary, breaks: bool, last: str
) -> None:
    model = ScriptedModel([SEARCH, answer()])

    async def use(r: Rig) -> list[BoardMessage]:
        agent = await working_agent(r)
        asking = LaptopAsk(_Unreadable(r, breaks=breaks), model, r.library, clock=r.clock)
        await asking.ask(WORKSPACE, agent, "Look.", actor=ME)
        await asking.wait()
        return await notes(r)

    started, ended = rig(test_db, library, use)
    assert started.body == "Research started: Look."
    assert ended.body.startswith(last)
    assert ended.thread == started.id


def test_a_note_the_database_refuses_for_another_rule_is_not_saved(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    async def use(r: Rig) -> tuple[NoteVerdict, int]:
        agent = await working_agent(r)
        elsewhere = BoardMessage(
            id=uuid4(),
            tenant_id=TENANT,
            project_id=EVA,
            author=f"user:{uuid4()}",
            kind=BoardKind.DISCUSSION,
            body="In help.",
            posted_at=r.clock(),
            channel=BoardChannel.HELP,
        )
        await Board(r.db.scoped(TENANT, EVA)).add(elsewhere)
        board = (await Switches(r).runner(None)).work_board()
        note = WorkNote(uuid4(), agent, WorkStep.FINISHED, "Research finished: x.", answers=elsewhere.id)
        posted = await board.post("eva", EVA, note)  # an answer stays in its thread's channel
        return posted.verdict, len(await notes(r))

    assert rig(test_db, library, use) == (NoteVerdict.NOT_SAVED, 1)
