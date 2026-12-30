"""Work that starts by itself takes turns across projects; a person's question never waits for it (S9)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.store import AgentTask, StoreError, StoreErrorCode, TaskState, WorkspaceRow
from tools.dashboard_ask import LaptopAsk
from tools.dashboard_turns import Turns

NOW = datetime(2026, 12, 18, 16, 0, tzinfo=UTC)
SHOP, CAFE = WorkspaceRow(UUID(int=1), "shop", "Shop"), WorkspaceRow(UUID(int=2), "cafe", "Cafe")
A, B, C = UUID(int=11), UUID(int=12), UUID(int=13)
SCHEDULE, PERSON = "system:agent-schedule-x", "user:me"


class Tasks:
    """The store's queue as the worker uses it: a person's task first, then the oldest."""

    def __init__(self) -> None:
        self.queued: list[AgentTask] = []
        self.fail = False

    async def queued_by(self, agent_id: UUID) -> list[str]:
        if self.fail:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return [t.asked_by for t in self.queued if t.agent_id == agent_id]

    async def claim(self, agent_id: UUID, now: datetime) -> AgentTask | None:
        mine = [t for t in self.queued if t.agent_id == agent_id]
        mine.sort(key=lambda t: t.asked_by.startswith("system:"))
        if not mine:
            return None
        self.queued.remove(mine[0])
        return mine[0]


class Desk(LaptopAsk):
    """The real worker and turns; each task runs until the test ends it."""

    def __init__(self) -> None:
        self.kept = Tasks()
        self.going: dict[str, asyncio.Event] = {}
        self.order: list[str] = []
        nothing: Any = None
        switches: Any = self
        super().__init__(switches, None, nothing, clock=lambda: NOW)

    async def agent_tasks(self, workspace_id: UUID) -> Any:
        return self.kept

    async def agent_runs(self, workspace_id: UUID, agent_id: UUID) -> list[Any]:
        return []

    async def _work(self, workspace: WorkspaceRow, tasks: Any, task: AgentTask) -> None:
        self.order.append(task.task)
        self.going[task.task] = asyncio.Event()
        await self.going[task.task].wait()
        del self.going[task.task]

    async def give(self, workspace: WorkspaceRow, agent: UUID, words: str, by: str = SCHEDULE) -> None:
        self.kept.queued.append(AgentTask(uuid4(), agent, words, by, NOW, TaskState.QUEUED))
        self.wake(workspace, agent)
        await settle()

    async def finish(self, words: str) -> None:
        self.going[words].set()
        await settle()


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


def desk(body: Callable[[Desk], Awaitable[None]]) -> None:
    async def go() -> None:
        one = Desk()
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
        assert len(d.kept.queued) == 2  # still queued, not taken: waiting uses none of a run's time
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
        turns = Turns()
        assert await turns.take(A)
        waiting = asyncio.create_task(turns.take(B))
        await settle()
        assert turns.waits(B)
        turns.give_back()  # B has the turn, but is stopped before it can use it
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert not turns.full
        assert await turns.take(C)
        stopped = asyncio.create_task(turns.take(B))
        await settle()
        stopped.cancel()
        turns.give_back()
        await asyncio.gather(stopped, return_exceptions=True)
        assert not turns.full
        assert not turns.in_line(B)

    asyncio.run(body())


def test_there_is_always_at_least_one_turn() -> None:
    with pytest.raises(ValueError, match="at least one"):
        Turns(0)
