"""A run of a chain when something happens in between (ADR-049 slice b), over fakes of the store.

Another run that slipped in between the check and the queue, or a database that stops answering
during a hand-over: the run is refused or stopped with a code, and a hand-over never raises.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from agentzaaheen.core.policy import AuditDraft
from agentzaaheen.core.runner.chains import ChainCode, ChainRuns, StepEnd
from agentzaaheen.core.store import (
    AgentChain,
    AgentRun,
    AgentTask,
    ChainLink,
    ChainState,
    StoreError,
    StoreErrorCode,
    TaskState,
    WorkspaceRow,
)

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
A, B = UUID(int=1), UUID(int=2)
WHO = "user:0f0f0f0f-0000-4000-8000-000000000001"
CHAIN = AgentChain(UUID(int=9), "Morning news", "Find it.", (A, B), ChainState.ON, WHO, NOW, WHO, NOW, NOW)
EVA = WorkspaceRow(UUID(int=77), "eva", "Eva")


class Chains:
    def __init__(self, fail: bool) -> None:
        self.fail = fail

    async def get(self, chain_id: UUID) -> AgentChain | None:
        if self.fail:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return CHAIN


class Tasks:
    """Always finds the chain idle, and always loses the race to queue."""

    async def inside(self, task_id: UUID) -> bool:
        return False

    async def chain_busy(self, chain_id: UUID) -> bool:
        return False

    async def add_step(self, task: AgentTask) -> bool:
        return False


class Data:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.audit: list[AuditDraft] = []

    async def agent_chains(self, workspace_id: UUID) -> Any:
        return Chains(self.fail)

    async def chain_reviews(self, workspace_id: UUID) -> Any:
        raise AssertionError("not needed")

    async def agent_tasks(self, workspace_id: UUID) -> Any:
        return Tasks()

    async def runs_by_id(self, workspace_id: UUID, run_ids: Sequence[UUID]) -> list[AgentRun]:
        return []

    async def run_customer_side(self, workspace_id: UUID, run_id: UUID) -> bool:
        return True

    async def agent_control(self) -> Any:
        raise AssertionError("not needed")

    async def record(self, draft: AuditDraft) -> None:
        self.audit.append(draft)


class Asker:
    def __init__(self) -> None:
        self.woken: list[UUID] = []

    async def step_refusal(self, workspace: WorkspaceRow, agent_id: UUID) -> str | None:
        return None

    def wake(self, workspace: WorkspaceRow, agent_id: UUID) -> None:
        self.woken.append(agent_id)


def ended(step: int = 0) -> AgentTask:
    link = ChainLink(CHAIN.chain_id, UUID(int=10), step, None if step == 0 else UUID(int=11))
    return AgentTask(UUID(int=12), (A, B)[step], "x", WHO, NOW, TaskState.FINISHED, chain=link)


def test_another_run_that_slipped_in_between_makes_run_now_and_the_hand_over_busy() -> None:
    data, asker = Data(), Asker()
    runs = ChainRuns(data, asker, clock=lambda: NOW)

    async def body() -> str:
        started = await runs.start_run(EVA, CHAIN.chain_id, actor=WHO)
        await runs.after(EVA, StepEnd(ended(), finished=True))
        return started.code

    assert asyncio.run(body()) == ChainCode.BUSY
    assert [(d.action, d.reason_code) for d in data.audit] == [
        ("chain.run", "chain.busy"),
        ("chain.stopped", "chain.busy"),
    ]
    assert asker.woken == []


def test_a_hand_over_never_raises_when_the_database_stops_answering() -> None:
    data = Data(fail=True)
    runs = ChainRuns(data, Asker(), clock=lambda: NOW)

    async def body() -> None:
        await runs.after(EVA, StepEnd(ended(), finished=True))
        plain = AgentTask(UUID(int=5), A, "x", WHO, NOW, TaskState.FINISHED)  # no chain: nothing
        await runs.after(EVA, StepEnd(plain, finished=True))

    asyncio.run(body())
    assert data.audit == []
