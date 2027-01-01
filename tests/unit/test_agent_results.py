"""The Board loop for a single agent's scheduled result (0079), over fakes: no database, no Claude.

Good: well done. Needs changes: back to the agent, twice at most. Still not good: the Board writes it itself,
once. Everything else waits for a person, and nothing is ever asked or paid for twice.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any
from uuid import UUID

import pytest

from agentzaaheen.core.llm_gateway import PromptPart
from agentzaaheen.core.llm_gateway.board_review import ReviewRefused, ReviewReply, ReviewSkip
from agentzaaheen.core.runner.agent_results import CUT_OFF, AgentResults
from agentzaaheen.core.runner.board_decide import BoardDecider
from agentzaaheen.core.runner.chain_review import BoardReviewer, agent_schedule_actor
from agentzaaheen.core.runner.chains import FIX_STOPPED, StepEnd
from agentzaaheen.core.runner.today_facts import BOARD_HEADING, BoardFacts
from agentzaaheen.core.runner.work_posts import WorkStep
from agentzaaheen.core.sdk import DataClass, Finding, Severity
from agentzaaheen.core.store import (
    AgentRun,
    AgentTask,
    BoardFix,
    ChainReview,
    ResultDecision,
    SendBack,
    StoreError,
    StoreErrorCode,
    TaskState,
    WorkspaceRow,
)
from agentzaaheen.core.store.board_settings import BOARD_ACTOR, BoardSettings
from agentzaaheen.core.store.switches import EngagedSwitch, SwitchScope
from tests.fixtures.later_rounds import in_round
from tests.unit.test_board_decide import MODEL, NOW, BoardData
from tests.unit.test_board_fix import found, written
from tests.unit.test_board_send_back import NEEDS, NEVER, READY, STILL
from tests.unit.test_chain_review import PACK, SPACE, B, Board
from tests.unit.test_log_door_lines import lines

FIRST = UUID(int=50)
WORDS = "Write a post about water in the garden."
OK = written()


class Claude:
    """Answers reviews and the Board's own versions from two scripts; counts every (paid) call."""

    def __init__(self, *reviews: str | Exception, own: Sequence[str] = ()) -> None:
        self.reviews, self.own = list(reviews), list(own)
        self.asked: list[str] = []
        self.wrote: list[str] = []

    async def ask(self, system: str, parts: Sequence[PromptPart]) -> ReviewReply:
        self.asked.append("\n".join(p.text for p in parts))
        said = self.reviews.pop(0)
        if isinstance(said, Exception):
            raise said
        return ReviewReply(in_round(said, parts), MODEL, 2_000)

    async def write(self, system: str, parts: Sequence[PromptPart]) -> ReviewReply:
        self.wrote.append("\n".join(p.text for p in parts))
        return ReviewReply(self.own.pop(0), MODEL, 9_000)


class Store:
    """Tasks, reviews and the Board's own versions, with the database's own rules."""

    def __init__(self) -> None:
        self.tasks: dict[UUID, AgentTask] = {}
        self.kept: list[ChainReview] = []
        self.fixes: dict[UUID, BoardFix] = {}
        self.acted = False
        self.down = False

    async def get(self, task_id: UUID) -> AgentTask | None:
        return self.tasks.get(task_id)

    async def inside(self, task_id: UUID) -> bool:
        return False

    async def result_tasks(self, first: UUID) -> list[AgentTask]:
        mine = [
            t for t in self.tasks.values()
            if t.task_id == first or (t.again is not None and t.again.first_task == first)
        ]  # fmt: skip
        return sorted(mine, key=lambda t: 1 if t.again is None else t.again.round)

    async def result_untrusted(self, first: UUID) -> bool:
        return False

    async def proposed(self, run_ids: Sequence[UUID]) -> bool:
        return self.acted

    async def unreviewed(self) -> list[AgentTask]:
        done = {r.chain_run for r in self.kept}
        ended = [t for t in self.tasks.values() if t.state is TaskState.FINISHED and t.again is None]
        return [t for t in ended if t.task_id not in done]

    async def add(self, review: ChainReview) -> bool:
        if self.down:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        if any((r.chain_run, r.round) == (review.chain_run, review.round) for r in self.kept):
            return False
        self.kept.append(review)
        return True

    async def rounds(self, firsts: Sequence[UUID]) -> dict[UUID, list[ChainReview]]:
        return {f: [r for r in self.kept if r.chain_run == f] for f in firsts}

    async def stranded(self) -> list[ChainReview]:
        newest = max(self.kept, key=lambda r: r.round, default=None)
        return [newest] if newest is not None and newest.decision is ResultDecision.SENT_BACK else []

    async def decide(self, review_id: UUID, decision: ResultDecision, *, by: str, at: datetime) -> bool:
        for n, r in enumerate(self.kept):
            if r.review_id == review_id and r.decision is None:
                self.kept[n] = replace(r, decision=decision, decided_by=by, decided_at=at)
                return True
        return False

    async def send_back(self, review_id: UUID, again: AgentTask, *, by: str, at: datetime) -> SendBack:
        if not await self.decide(review_id, ResultDecision.SENT_BACK, by=by, at=at):
            return SendBack.DECIDED
        self.tasks[again.task_id] = again
        return SendBack.SENT

    async def start(self, review_id: UUID, *, read_outside: bool, at: datetime) -> bool:
        if review_id in self.fixes:
            return False
        self.fixes[review_id] = BoardFix(review_id, at, None, None, None, None, read_outside, None, 0)
        return True

    async def finish(self, fix: BoardFix) -> bool:
        self.fixes[fix.review_id] = fix
        return True

    async def of(self, review_ids: Sequence[UUID]) -> dict[UUID, BoardFix]:
        return {i: self.fixes[i] for i in review_ids if i in self.fixes}


class World(BoardData):
    """One project with one scheduled agent."""

    def __init__(self, claude: Claude | None = None, *found_: Finding, board: bool = True, **kw: Any) -> None:
        super().__init__(**kw)
        self.store, self.board, self.claude = Store(), Board(), claude
        self.found = found_ or (found(),)
        self.refusal: str | None = None
        self.customer = False
        self.woken: list[UUID] = []

        async def model() -> Claude | None:
            return claude

        decider = BoardDecider(self, clock=lambda: NOW) if board else None
        reviewer = BoardReviewer(self, model, rules=PACK, clock=lambda: NOW, board=decider)
        self.results = AgentResults(
            self, self, clock=lambda: NOW, reviewer=None if claude is None else reviewer
        )

    async def chain_reviews(self, workspace_id: UUID) -> Any:
        return self.store

    async def agent_tasks(self, workspace_id: UUID) -> Any:
        return self.store

    async def board_fixes(self, workspace_id: UUID) -> Any:
        return self.store

    async def agent_chains(self, workspace_id: UUID) -> Any:  # pragma: no cover  # no chain here
        raise NotImplementedError

    async def agent_control(self) -> Any:
        class Agent:
            agent_id = B

        class Titled:
            agent = Agent()
            title = "Writer"

        class View:
            agents = (Titled(),)

        class Control:
            async def view(self, workspace_id: UUID) -> View:
                return View()

        return Control()

    async def runs_by_id(self, workspace_id: UUID, run_ids: Sequence[UUID]) -> list[AgentRun]:
        return [AgentRun(i, NOW, "ok", None, tuple(self.found)) for i in run_ids]

    async def run_customer_side(self, workspace_id: UUID, run_id: UUID) -> bool:
        return self.customer

    async def step_refusal(self, workspace: WorkspaceRow, agent_id: UUID) -> str | None:
        return self.refusal

    def wake(self, workspace: WorkspaceRow, agent_id: UUID) -> None:
        self.woken.append(agent_id)

    # -- what a test does

    def first(self, words: str = WORDS) -> AgentTask:
        return AgentTask(FIRST, B, words, agent_schedule_actor(B), NOW, TaskState.QUEUED)

    def end(self, task: AgentTask, *, answers: int = 1, finished: bool = True, **how: Any) -> AgentTask:
        done = replace(
            task, state=TaskState.FINISHED if finished else TaskState.FAILED, finished_at=NOW,
            run_id=task.task_id if finished and answers else None,
        )  # fmt: skip
        self.store.tasks[task.task_id] = done
        end = StepEnd(done, finished, self.board, **how)  # type: ignore[arg-type]
        asyncio.run(self.results.after(SPACE, end, answers=answers))
        return done

    def again(self) -> AgentTask:
        (task,) = [t for t in self.store.tasks.values() if t.state is TaskState.QUEUED]
        return task

    def play(self) -> None:
        """The first task, then every fix the Board asks for."""
        self.end(self.first())
        while any(t.state is TaskState.QUEUED for t in self.store.tasks.values()):
            self.end(self.again())

    def decisions(self) -> list[str | None]:
        return [None if r.decision is None else r.decision.value for r in self.store.kept]

    def codes(self) -> list[str]:
        return [d.reason_code for d in self.audit if d.action.startswith("board.")]

    def notes(self) -> list[str]:
        return [n.body for n in self.board.notes]


# ---- the owner's story


def test_a_good_result_is_accepted_and_the_agent_is_told_well_done() -> None:
    world = World(Claude(READY))
    world.end(world.first())
    (kept,) = world.store.kept
    assert (kept.chain_id, kept.agent_id, kept.chain_run, kept.round) == (None, B, FIRST, 1)
    assert (kept.decision, kept.decided_by) == (ResultDecision.ACCEPTED, BOARD_ACTOR)
    assert world.board.notes[0].step is WorkStep.RESULT_REVIEWED
    assert world.board.notes[-1].step is WorkStep.BOARD_DECIDED
    assert world.notes()[-1] == (
        "Well done, Writer: the Board accepted your result. Every check passed. You are finished until your "
        "next scheduled time."
    )
    reviewed = next(d for d in world.audit if d.action == "agent.reviewed")
    assert (reviewed.actor, reviewed.target_ref) == (agent_schedule_actor(B), f"agent:{B}")
    assert world.woken == []


def test_two_fixes_then_the_board_finishes_it_itself(capsys: pytest.CaptureFixture[str]) -> None:
    claude = Claude(NEEDS, STILL, STILL, own=[OK])
    world = World(claude)
    world.play()
    assert world.decisions() == ["sent_back", "sent_back", "fixed"]
    assert world.woken == [B, B]  # two fixes by the agent, never a third
    assert len(claude.wrote) == 1
    assert "Add a date." in claude.wrote[0]
    (own,) = world.store.fixes.values()
    assert (own.refused, own.title, own.cost_micro) == (None, "Garden post", 9_000)
    assert world.codes() == ["board.sent_back", "board.sent_back", "board.rounds_used", "board.fixed"]
    actions = [d.action for d in world.audit if d.actor == BOARD_ACTOR]
    assert "board.fix_started" in actions
    assert world.notes()[-1].startswith("The Board finished Writer's result itself")
    assert "outside text" not in world.notes()[-1]
    (line,) = lines(capsys, "board_fixed")
    assert "Garden" not in str(line)


@pytest.mark.parametrize("refused", [False, True])
def test_the_boards_version_is_made_with_the_facts_only_when_its_review_was(refused: bool) -> None:
    class Gate(Claude):
        async def ask(self, system: str, parts: Sequence[PromptPart]) -> ReviewReply:
            if refused and any(p.text.startswith(BOARD_HEADING) for p in parts):
                raise ReviewRefused(ReviewSkip.CUSTOMER_DATA)
            return await super().ask(system, parts)

    async def facts(*_: object) -> BoardFacts:
        return BoardFacts(
            PromptPart(f"{BOARD_HEADING}\nSeeds sold: 41", DataClass.INTERNAL), "Seeds sold: 41"
        )

    claude = Gate(NEEDS, STILL, STILL, own=[OK])
    world = World(claude)
    world.results._reviewer._facts_of = facts  # type: ignore[union-attr]
    world.play()
    assert world.decisions()[-1] == "fixed"
    assert ("Seeds sold: 41" in claude.wrote[0]) is not refused


def test_a_version_made_from_outside_text_is_final_and_stays_marked_untrusted() -> None:
    world = World(Claude(NEEDS, NEEDS, NEEDS, own=[OK]), found(metrics=["tool:web.read"]))
    world.play()
    last = world.store.kept[-1]
    assert (last.decision, last.untrusted) == (ResultDecision.FIXED, True)
    (own,) = world.store.fixes.values()
    assert (own.refused, own.read_outside) == (None, True)
    assert world.notes()[-1].endswith("made from outside text, so treat it as untrusted when you reuse it.")


def test_a_fix_is_the_same_task_with_the_points_only_as_untrusted_notes() -> None:
    world = World(Claude(NEEDS))
    world.end(world.first())
    again = world.again()
    assert (again.agent_id, again.asked_by, again.chain) == (B, BOARD_ACTOR, None)
    assert again.again is not None
    assert (again.again.first_task, again.again.round) == (FIRST, 2)
    assert again.task.startswith(WORDS)
    assert "Cite page two" not in again.task
    handed = asyncio.run(world.results.handed(SPACE, again))
    assert handed is not None
    assert (handed.step, handed.text) == (False, "")
    assert handed.sent_back is not None
    assert handed.sent_back.points == ("Cite page two.",)
    assert "Water early" in handed.sent_back.result
    assert asyncio.run(world.results.handed(SPACE, world.first())) is None
    assert world.notes()[-1].startswith(
        "Sent back by the Board, round 1 of 2: Writer's result needs 1 change"
    )


def test_fixed_after_one_round_says_so() -> None:
    world = World(Claude(NEEDS, READY))
    world.play()
    assert world.decisions() == ["sent_back", "accepted"]
    assert "accepted your result after 1 fix." in world.notes()[-1]
    assert "treat it as untrusted" in world.notes()[-1]


# ---- everything else is a person's


@pytest.mark.parametrize(
    ("kw", "code"),
    [
        ({"settings": BoardSettings(on=False)}, "review.board_off"),
        ({"settings": None}, "review.board_off"),
        ({"settings": BoardSettings(on=True, kinds_off=("agent_result",))}, "review.kind_off"),
        ({"stops": [EngagedSwitch(SwitchScope.ALL, "")]}, "review.stopped"),
        ({"today": 25}, "review.daily_cap"),
        ({"board": False}, "review.board_off"),
    ],
)
def test_where_the_board_may_not_decide_nothing_is_sent_and_a_person_does(
    kw: dict[str, Any], code: str
) -> None:
    claude = Claude(READY)
    world = World(claude, **kw)
    world.end(world.first())
    assert claude.asked == []
    (kept,) = world.store.kept
    assert (kept.skipped, kept.decision) == (code, None)
    assert "Not reviewed" in world.notes()[-1]


def test_chain_results_taken_off_the_list_do_not_stop_an_agents() -> None:
    world = World(Claude(READY), settings=BoardSettings(on=True, kinds_off=("chain_result",)))
    world.end(world.first())
    assert world.decisions() == ["accepted"]


def test_customer_words_are_never_sent() -> None:
    claude = Claude(READY)
    world = World(claude)
    world.customer = True
    world.end(world.first())
    assert claude.asked == []
    assert world.decisions() == [None]


@pytest.mark.parametrize("words", ["Buy the ads for this week.", "Draft a customer email."])
def test_a_persons_matter_is_never_accepted_nor_finished_by_the_board(words: str) -> None:
    world = World(Claude(READY))
    world.end(world.first(words))
    assert (world.decisions(), world.codes()) == ([None], ["board.always_person"])
    claude = Claude(NEEDS, NEEDS, NEEDS, own=[OK])
    world = World(claude, found(severity=Severity.P1))
    world.play()
    assert world.decisions() == ["sent_back", "sent_back", None]
    assert (claude.wrote, world.codes()[-1]) == ([], "board.always_person")


def test_do_not_use_goes_to_a_person() -> None:
    world = World(Claude(NEVER))
    world.end(world.first())
    assert (world.decisions(), world.codes()) == ([None], ["board.not_ready"])


@pytest.mark.parametrize(
    ("answers", "own", "code"),
    [
        ((found(metrics=["tool:web.read"]),), written(body="Use 9 cans."), "board.fix_checks"),
        ((found(),), written(body="Use 9 cans."), "board.fix_checks"),
        ((found(),), written(person=True), "board.always_person"),
        ((found(),), "sorry", "board.fix_failed"),
        ((found("Fatima Example waters 3 cans."),), OK, "board.leak_check"),
        ((found(),), written(body="Ask Fatima Example for 3 cans."), "board.leak_check"),
    ],
    ids=["outside and checks", "checks", "doubt", "failed", "name before", "name in it"],
)
def test_a_version_that_is_refused_waits_for_a_person(
    answers: tuple[Finding, ...], own: str, code: str
) -> None:
    world = World(Claude(NEEDS, NEEDS, NEEDS, own=[own]), *answers)
    world.play()
    assert world.decisions()[-1] is None
    assert "fixed" not in world.decisions()
    assert world.codes()[-1] == code
    for fix in world.store.fixes.values():
        assert fix.refused == code
        assert "Fatima" not in (fix.body or "")  # what may not be shown is not kept
        assert "but a person decides" in world.notes()[-1]


@pytest.mark.parametrize("person", [True, False])
def test_a_name_in_a_version_refused_for_another_reason_is_never_kept(person: bool) -> None:
    own = written(body="Ask Fatima Example for 9 cans.", person=person)  # a new number too
    world = World(Claude(NEEDS, NEEDS, NEEDS, own=[own]), found(metrics=["tool:web.read"]))
    world.play()
    (fix,) = world.store.fixes.values()
    assert (fix.refused, fix.title, fix.body) == ("board.leak_check", None, None)


def test_a_name_list_that_goes_away_while_it_writes_keeps_no_words() -> None:
    claude = Claude(NEEDS, NEEDS, NEEDS, own=[OK])
    world = World(claude)
    write = claude.write

    async def slow(system: str, parts: Sequence[PromptPart]) -> ReviewReply:
        world.names = None
        return await write(system, parts)

    claude.write = slow  # type: ignore[method-assign]
    world.play()
    (fix,) = world.store.fixes.values()
    assert (fix.refused, fix.title) == ("board.no_name_list", None)


def test_a_person_who_decides_while_the_board_writes_wins() -> None:
    claude = Claude(NEEDS, NEEDS, NEEDS, own=[OK])
    world = World(claude)
    write = claude.write

    async def slow(system: str, parts: Sequence[PromptPart]) -> ReviewReply:
        await world.store.decide(
            world.store.kept[-1].review_id, ResultDecision.SET_ASIDE, by="user:x", at=NOW
        )
        return await write(system, parts)

    claude.write = slow  # type: ignore[method-assign]
    world.play()
    assert world.decisions()[-1] == "set_aside"
    assert world.codes()[-1] == "board.decided"


def test_the_switch_turned_off_while_it_writes_leaves_it_to_a_person() -> None:
    claude = Claude(NEEDS, NEEDS, NEEDS, own=[OK])
    world = World(claude)
    write = claude.write

    async def slow(system: str, parts: Sequence[PromptPart]) -> ReviewReply:
        world.rows.settings = BoardSettings(on=False)
        return await write(system, parts)

    claude.write = slow  # type: ignore[method-assign]
    world.play()
    (own,) = world.store.fixes.values()
    assert (world.decisions()[-1], own.refused) == (None, "board.off")


def test_the_board_never_pays_for_its_own_version_twice() -> None:
    claude = Claude(NEEDS, NEEDS, NEEDS, own=[OK, OK])
    world = World(claude)

    async def taken(review_id: UUID, *, read_outside: bool, at: datetime) -> bool:
        return False  # begun before a crash

    world.store.start = taken  # type: ignore[method-assign]
    world.play()
    assert (claude.wrote, world.codes()[-1], world.decisions()[-1]) == ([], "board.fix_used", None)


@pytest.mark.parametrize(("how", "answers"), [({"finished": False}, 0), ({"declined": True}, 1), ({}, 0)])
def test_a_fix_that_gives_nothing_goes_to_a_person_with_the_last_result(
    how: dict[str, Any], answers: int
) -> None:
    world = World(Claude(NEEDS))
    world.end(world.first())
    world.end(world.again(), answers=answers, **how)
    last = world.store.kept[-1]
    assert (last.skipped, last.round, last.decision) == (FIX_STOPPED, 2, None)
    if not how.get("declined"):
        assert last.last_task == FIRST


def test_the_agent_switched_off_is_not_sent_back() -> None:
    world = World(Claude(NEEDS))
    world.refusal = "ask.agent_off"
    world.end(world.first())
    assert (world.decisions(), world.woken) == ([None], [])


# ---- what is not reviewed, and what was cut off


def test_only_a_scheduled_result_is_reviewed() -> None:
    claude = Claude()
    world = World(claude)
    world.end(replace(world.first(), asked_by="user:x"))
    world.end(world.first(), answers=0)
    world.end(world.first(), finished=False)
    world.end(world.first(), declined=True)
    assert (world.store.kept, claude.asked, world.notes()) == ([], [], [])


def test_the_same_end_told_twice_makes_one_review() -> None:
    claude = Claude(READY, READY)
    world = World(claude)
    done = world.end(world.first())
    world.end(done)
    assert world.decisions() == ["accepted"]


def test_without_a_reviewer_or_with_a_broken_one_a_person_decides() -> None:
    world = World(None)
    world.end(world.first())
    assert world.store.kept[0].skipped == "review.no_model"

    world = World(Claude(READY))

    async def broken(first: UUID) -> list[AgentTask]:
        world.store.result_tasks = type(world.store).result_tasks.__get__(world.store)  # type: ignore[method-assign]
        raise RuntimeError("boom")

    world.store.result_tasks = broken  # type: ignore[method-assign]
    world.end(world.first())
    assert (world.store.kept[0].skipped, world.decisions()) == (CUT_OFF, [None])


def test_a_database_that_is_down_never_breaks_the_worker_and_a_start_picks_it_up() -> None:
    claude = Claude(READY)
    world = World(claude)
    world.store.down = True
    world.end(world.first())
    assert world.store.kept == []
    world.store.down = False
    assert asyncio.run(world.results.recover(SPACE)) == 1
    assert asyncio.run(world.results.recover(SPACE)) == 0
    assert (world.store.kept[0].skipped, len(claude.asked)) == (CUT_OFF, 1)


def test_a_fix_cut_off_by_a_stop_is_a_persons_and_is_not_asked_again() -> None:
    claude = Claude(NEEDS)
    world = World(claude)
    world.end(world.first())
    assert asyncio.run(world.results.recover(SPACE)) == 1
    last = world.store.kept[-1]
    assert (last.skipped, last.round, last.last_task) == (FIX_STOPPED, 2, FIRST)
    assert len(claude.asked) == 1


def test_no_board_to_write_on_is_fine() -> None:
    world = World(Claude(READY))
    world.board = None  # type: ignore[assignment]
    world.end(world.first())
    assert world.decisions() == ["accepted"]


def test_a_round_closed_already_is_neither_kept_nor_said_twice() -> None:
    world = World(Claude(NEEDS))
    world.end(world.first())
    fix = world.again()
    world.end(fix, finished=False)
    kept, notes = list(world.store.kept), world.notes()
    world.end(fix, finished=False)  # the same end told again, as after a restart
    assert (world.store.kept, world.notes()) == (kept, notes)


def test_a_chains_lost_round_is_not_an_agents_to_recover() -> None:
    world = World(Claude(NEEDS))
    world.end(world.first())
    (sent,) = world.store.kept
    assert sent.decision is ResultDecision.SENT_BACK
    world.store.kept = [replace(sent, chain_id=UUID(int=9), agent_id=None)]  # a chain's own recovery takes it
    assert asyncio.run(world.results.recover(SPACE)) == 0
    assert len(world.store.kept) == 1
