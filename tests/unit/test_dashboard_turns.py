"""Work that starts by itself takes turns across projects; a person's question never waits for it (S9)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.store import AgentTask, StoreError, StoreErrorCode, TaskState, Waiting, WorkspaceRow
from tools.dashboard_ask import LaptopAsk
from tools.dashboard_turns import Turns

NOW = datetime(2026, 12, 18, 16, 0, tzinfo=UTC)
SHOP, CAFE = WorkspaceRow(UUID(int=1), "shop", "Shop"), WorkspaceRow(UUID(int=2), "cafe", "Cafe")
A, B, C = UUID(int=11), UUID(int=12), UUID(int=13)
D = UUID(int=14)
SCHEDULE, PERSON, BOARD = "system:agent-schedule-x", "user:me", "system:board"


def why(task: AgentTask) -> Waiting:
    if not task.asked_by.startswith("system:"):
        return Waiting.PERSON
    return Waiting.SENT_BACK if task.asked_by == BOARD else Waiting.SCHEDULE


class Tasks:
    """The store's queue as the worker uses it: in ``Waiting``'s order, then the oldest."""

    def __init__(self) -> None:
        self.waiting: list[AgentTask] = []
        self.fail = False
        self.meanwhile: Callable[[], None] | None = None

    def _mine(self, agent_id: UUID) -> list[AgentTask]:
        return sorted((t for t in self.waiting if t.agent_id == agent_id), key=why)

    async def queued(self, agent_id: UUID) -> list[Waiting]:
        if self.fail:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        read = [why(t) for t in self._mine(agent_id)]
        if self.meanwhile is not None:  # something is kept after the queue was read and before a claim
            kept, self.meanwhile = self.meanwhile, None
            kept()
        return read

    async def claim(self, agent_id: UUID, now: datetime, *, persons: bool = False) -> AgentTask | None:
        mine = [t for t in self._mine(agent_id) if not persons or why(t) is Waiting.PERSON]
        if not mine:
            return None
        self.waiting.remove(mine[0])
        return mine[0]


class Desk(LaptopAsk):
    """The real worker and turns; each task runs until the test ends it."""

    def __init__(self, *, turns: Turns | None = None, readers: tuple[UUID, ...] = ()) -> None:
        self.kept, self.readers = Tasks(), readers
        self.going: dict[str, asyncio.Event] = {}
        self.order: list[str] = []
        nothing: Any = None
        switches: Any = self
        super().__init__(switches, None, nothing, clock=lambda: NOW, turns=turns)

    async def agent_tasks(self, workspace_id: UUID) -> Any:
        return self.kept

    async def _reads_others(self, workspace: WorkspaceRow, agent_id: UUID) -> bool:
        return agent_id in self.readers

    async def agent_runs(self, workspace_id: UUID, agent_id: UUID) -> list[Any]:
        return []

    async def _work(self, workspace: WorkspaceRow, tasks: Any, task: AgentTask) -> None:
        self.order.append(task.task)
        self.going[task.task] = asyncio.Event()
        await self.going[task.task].wait()
        del self.going[task.task]

    def keep(self, agent: UUID, words: str, by: str = SCHEDULE) -> None:
        self.kept.waiting.append(AgentTask(uuid4(), agent, words, by, NOW, TaskState.QUEUED))

    async def give(self, workspace: WorkspaceRow, agent: UUID, words: str, by: str = SCHEDULE) -> None:
        self.keep(agent, words, by)
        self.wake(workspace, agent, person=by == PERSON)
        await settle()

    async def finish(self, words: str) -> None:
        self.going[words].set()
        await settle()


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


def desk(body: Callable[[Desk], Awaitable[None]], *, readers: tuple[UUID, ...] = (), at_once: int = 1,
         reader_waits_s: float = 3600.0) -> None:  # fmt: skip
    async def go() -> None:
        one = Desk(turns=Turns(at_once, reader_waits_s=reader_waits_s), readers=readers)
        try:
            await body(one)
        finally:
            await one.close()

    asyncio.run(go())


def test_scheduled_work_of_two_projects_runs_one_after_another_in_order() -> None:
    async def body(d: Desk) -> None:
        await d.give(SHOP, A, "shop")
        await d.give(CAFE, B, "cafe")
        await d.give(CAFE, C, "cafe two")
        assert list(d.going) == ["shop"]
        assert len(d.kept.waiting) == 2  # still queued, not taken: waiting uses none of a run's time
        assert [(await d.answers(CAFE, B))[0], (await d.answers(SHOP, A))[0]] == [False, True]
        await d.finish("shop")
        assert list(d.going) == ["cafe"]
        await d.finish("cafe")
        await d.finish("cafe two")
        await d.wait()
        assert d.order == ["shop", "cafe", "cafe two"]

    desk(body)


def test_a_persons_question_starts_at_once_also_for_an_agent_waiting_in_line() -> None:
    async def body(d: Desk) -> None:
        await d.give(SHOP, A, "shop")
        await d.give(CAFE, B, "cafe")
        await d.give(SHOP, C, "other")
        await d.give(CAFE, B, "question", PERSON)
        assert list(d.going) == ["shop", "question"]
        await d.finish("question")
        assert list(d.going) == ["shop"]  # back in line, at its old place
        await d.finish("shop")
        assert list(d.going) == ["cafe"]
        await d.finish("cafe")
        assert list(d.going) == ["other"]

    desk(body)


def test_a_free_turn_is_not_kept_for_an_agent_working_at_a_question() -> None:
    async def body(d: Desk) -> None:
        await d.give(SHOP, A, "shop")
        await d.give(CAFE, B, "cafe")
        await d.give(CAFE, B, "question", PERSON)
        await d.finish("shop")
        await d.give(SHOP, C, "other")
        assert list(d.going) == ["question", "other"]
        await d.finish("question")
        await d.finish("other")
        assert list(d.going) == ["cafe"]

    desk(body)


def test_a_failure_gives_the_turn_back() -> None:
    async def body(d: Desk) -> None:
        await d.give(SHOP, A, "shop")
        await d.give(CAFE, B, "cafe")
        d.kept.fail = True
        await d.finish("shop")  # its next look at the queue fails, and so does the next agent's
        await d.finish("cafe")
        await d.wait()
        d.kept.fail = False
        await d.give(SHOP, A, "again")
        assert list(d.going) == ["again"]

    desk(body)


def test_stopping_an_agent_in_line_loses_no_turn() -> None:
    async def body() -> None:
        turns, shop = Turns(), SHOP.workspace_id
        assert await turns.take(A, shop)
        waiting = asyncio.create_task(turns.take(B, shop))
        await settle()
        assert turns.waits(B)
        turns.give_back(A)  # B has the turn, but is stopped before it can use it
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert await asyncio.wait_for(turns.take(C, shop), 1)
        stopped = asyncio.create_task(turns.take(B, shop))
        await settle()
        stopped.cancel()
        turns.give_back(C)
        await asyncio.gather(stopped, return_exceptions=True)
        assert await asyncio.wait_for(turns.take(C, shop), 1)
        assert not turns.waits(B)

    asyncio.run(body())


def test_there_is_always_at_least_one_turn() -> None:
    with pytest.raises(ValueError, match="at least one"):
        Turns(0)


def test_a_result_sent_back_is_done_again_in_the_same_turn() -> None:
    async def body(d: Desk) -> None:
        await d.give(SHOP, A, "shop")
        await d.give(CAFE, B, "cafe")
        await d.give(SHOP, A, "shop again", BOARD)  # as the Board does, before the first run's turn is over
        await d.finish("shop")
        assert list(d.going) == ["shop again"]
        await d.finish("shop again")
        assert list(d.going) == ["cafe"]

    desk(body)


def test_one_sent_back_before_a_stop_goes_to_the_front_of_the_line() -> None:
    async def body(d: Desk) -> None:
        await d.give(SHOP, A, "going")
        await d.give(CAFE, B, "cafe")
        await d.give(SHOP, C, "again", BOARD)
        await d.finish("going")
        assert list(d.going) == ["again"]

    desk(body)


def test_who_reads_the_others_work_starts_after_all_of_it_in_its_own_project_only() -> None:
    async def body(d: Desk) -> None:
        await d.give(SHOP, A, "one")
        await d.give(SHOP, D, "summary")
        await d.give(SHOP, B, "two")
        await d.give(CAFE, C, "cafe")
        await d.finish("one")
        assert list(d.going) == ["two"]
        await d.finish("two")
        assert list(d.going) == ["summary"]  # its place in line is before the cafe's
        await d.finish("summary")
        assert list(d.going) == ["cafe"]

    desk(body, readers=(D,))


def test_it_also_waits_for_a_run_that_is_going_and_for_one_behind_a_persons_question() -> None:
    async def body(d: Desk) -> None:
        await d.give(SHOP, A, "question", PERSON)
        await d.give(SHOP, A, "one")
        await d.give(SHOP, D, "summary")
        assert list(d.going) == ["question"]
        await d.finish("question")
        assert list(d.going) == ["one"]  # going, with a second turn free
        await d.finish("one")
        assert list(d.going) == ["summary"]

    desk(body, readers=(D,), at_once=2)


def test_two_that_read_the_others_do_not_wait_for_each_other() -> None:
    async def body(d: Desk) -> None:
        await d.give(SHOP, C, "one")
        await d.give(SHOP, D, "summary")
        await d.give(SHOP, B, "report")
        await d.finish("one")
        assert list(d.going) == ["summary"]
        await d.finish("summary")
        assert list(d.going) == ["report"]

    desk(body, readers=(B, D))


def test_it_never_waits_longer_than_its_limit() -> None:
    async def body(d: Desk) -> None:
        await d.give(SHOP, A, "endless")
        await d.give(SHOP, D, "summary")
        assert list(d.going) == ["endless"]
        await asyncio.sleep(0.1)
        await settle()
        assert list(d.going) == ["endless", "summary"]

    desk(body, readers=(D,), at_once=2, reader_waits_s=0.05)


def test_after_a_stop_the_longest_waiting_goes_first_across_projects() -> None:
    class Stopped(Tasks):
        def __init__(self, since: dict[UUID, datetime]) -> None:
            super().__init__()
            self.since = since

        async def interrupt(self, now: datetime) -> list[AgentTask]:
            return []

        async def queued_agents(self) -> dict[UUID, datetime]:
            return self.since

    async def body() -> None:
        d = Desk()
        shop = Stopped({A: NOW + timedelta(minutes=2)})
        cafe = Stopped({B: NOW, C: NOW + timedelta(minutes=5)})
        woken: list[UUID] = []

        async def tasks(workspace_id: UUID) -> Any:
            return shop if workspace_id == SHOP.workspace_id else cafe

        d.agent_tasks = tasks  # type: ignore[method-assign]
        d.wake = lambda _w, agent, **_: woken.append(agent)  # type: ignore[method-assign]
        d._workspaces = lambda: [SHOP, CAFE]
        await d.start()
        assert woken == [B, A, C]

    asyncio.run(body())


def test_work_kept_while_the_queue_is_read_still_waits_for_its_turn() -> None:
    """Its worker's last look found nothing, or a person's question, just as its schedule fired."""

    async def body(d: Desk) -> None:
        def fires() -> None:
            d.keep(B, "scheduled")
            d.wake(CAFE, B, person=False)

        await d.give(SHOP, A, "shop")
        await d.give(CAFE, B, "question", PERSON)
        d.kept.meanwhile = fires
        await d.finish("question")
        assert list(d.going) == ["shop"]
        d.kept.meanwhile = lambda: d.keep(C, "also scheduled")
        await d.give(CAFE, C, "question two", PERSON)
        await d.finish("question two")
        assert list(d.going) == ["shop"]
        await d.finish("shop")
        await d.finish("scheduled")
        await d.finish("also scheduled")
        await d.wait()
        assert d.order[-2:] == ["scheduled", "also scheduled"]

    desk(body)


def test_a_question_asked_during_a_turn_does_not_hold_the_turn_for_what_was_sent_back() -> None:
    async def body(d: Desk) -> None:
        await d.give(SHOP, A, "shop")
        await d.give(CAFE, B, "cafe")
        await d.give(SHOP, A, "sent back", BOARD)
        await d.give(SHOP, A, "question", PERSON)
        await d.finish("shop")
        assert sorted(d.going) == ["cafe", "question"]  # the question needs no turn, so the next one has it
        await d.finish("question")
        await d.finish("cafe")
        assert list(d.going) == ["sent back"]
        await d.finish("sent back")
        await d.wait()

    desk(body)


def test_a_question_that_is_gone_before_it_is_taken_leaves_the_others_to_their_turn() -> None:
    async def body(d: Desk) -> None:
        await d.give(SHOP, A, "shop")
        d.keep(B, "scheduled")
        d.keep(B, "question", PERSON)
        gone = d.kept.waiting[-1]
        d.kept.meanwhile = lambda: d.kept.waiting.remove(gone)
        d.wake(CAFE, B, person=True)
        await settle()
        assert list(d.going) == ["shop"]
        await d.finish("shop")
        assert list(d.going) == ["scheduled"]
        await d.finish("scheduled")
        await d.wait()

    desk(body)
