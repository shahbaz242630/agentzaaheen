"""Agent chains started on their own schedule (ADR-049 slice c), over fakes of the store and the board.

The job claims the day before it starts a run (whoever loses the claim starts nothing), starts the run
as ``system:schedule-<id>``, and a refused start is audited, logged and noted on the board in plain
words. One workspace the database cannot read never stops the others, and nothing ends the job.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, time
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from agentzaaheen.core.policy import AuditDraft
from agentzaaheen.core.runner import WorkNote, WorkStep
from agentzaaheen.core.runner.chains import ChainCode, ChainRuns, RunStarted, schedule_actor, skipped_note
from agentzaaheen.core.store import (
    AgentChain,
    AgentTask,
    ChainState,
    StoreError,
    StoreErrorCode,
    WorkspaceRow,
)
from tools.dashboard_chain_schedules import ChainSchedules

DUBAI = ZoneInfo("Asia/Dubai")
NOW = datetime(2026, 12, 18, 3, 0, tzinfo=UTC)  # Friday 07:00 in Dubai
TODAY = date(2026, 12, 18)
A, B = UUID(int=1), UUID(int=2)
WHO = "user:0f0f0f0f-0000-4000-8000-000000000001"
EVA = WorkspaceRow(UUID(int=77), "eva", "Eva")
CAFE = WorkspaceRow(UUID(int=78), "cafe", "Cafe")


def chain(n: int, at: time = time(6, 0), days: int = 31, last: date | None = None) -> AgentChain:
    return AgentChain(
        UUID(int=100 + n),
        "Morning news",
        "Find it.",
        (A, B),
        ChainState.ON,
        WHO,
        NOW,
        WHO,
        NOW,
        NOW,
        at,
        days,
        last,
    )


# ---- ChainRuns.start_scheduled


class Chains:
    def __init__(self, found: AgentChain) -> None:
        self.found = found

    async def get(self, chain_id: UUID) -> AgentChain | None:
        return self.found


class Tasks:
    def __init__(self, *, busy: bool) -> None:
        self.busy = busy
        self.added: list[AgentTask] = []

    async def chain_busy(self, chain_id: UUID) -> bool:
        return self.busy

    async def add_step(self, task: AgentTask) -> bool:
        self.added.append(task)
        return True


class Data:
    def __init__(self, found: AgentChain, *, busy: bool) -> None:
        self.found = found
        self.tasks = Tasks(busy=busy)
        self.audit: list[AuditDraft] = []

    async def agent_chains(self, workspace_id: UUID) -> Any:
        return Chains(self.found)

    async def chain_reviews(self, workspace_id: UUID) -> Any:
        raise AssertionError("not needed")

    async def agent_tasks(self, workspace_id: UUID) -> Any:
        return self.tasks

    async def runs_by_id(self, workspace_id: UUID, run_ids: Any) -> list[Any]:
        raise AssertionError("not needed")

    async def run_customer_side(self, workspace_id: UUID, run_id: UUID) -> bool:
        raise AssertionError("not needed")

    async def agent_control(self) -> Any:
        raise AssertionError("not needed")

    async def record(self, draft: AuditDraft) -> None:
        self.audit.append(draft)


class Asker:
    def __init__(self, refusal: str | None = None) -> None:
        self.refusal = refusal
        self.woken: list[UUID] = []

    async def step_refusal(self, workspace: WorkspaceRow, agent_id: UUID) -> str | None:
        return self.refusal

    def wake(self, workspace: WorkspaceRow, agent_id: UUID) -> None:
        self.woken.append(agent_id)


class Board:
    def __init__(self) -> None:
        self.notes: list[tuple[str, UUID, WorkNote]] = []

    async def post(self, workspace: str, workspace_id: UUID, note: WorkNote) -> None:
        self.notes.append((workspace, workspace_id, note))


def test_a_scheduled_start_queues_step_one_as_the_schedule() -> None:
    one = chain(1)
    data, asker, board = Data(one, busy=False), Asker(), Board()
    runs = ChainRuns(data, asker, clock=lambda: NOW)
    started = asyncio.run(runs.start_scheduled(EVA, one, board))  # type: ignore[arg-type]
    assert started.code == ChainCode.STARTED
    (task,) = data.tasks.added
    assert (task.asked_by, task.agent_id) == (schedule_actor(one.chain_id), A)
    assert schedule_actor(one.chain_id) == f"system:schedule-{one.chain_id}"
    assert [(d.action, d.actor, d.reason_code) for d in data.audit] == [
        ("chain.run", schedule_actor(one.chain_id), "chain.started")
    ]
    assert board.notes == []
    assert asker.woken == [A]


@pytest.mark.parametrize(
    ("busy", "refusal", "code"), [(True, None, "chain.busy"), (False, "run.agent_off", "run.agent_off")]
)
def test_a_refused_scheduled_start_is_audited_and_noted_in_plain_words(
    busy: bool, refusal: str | None, code: str
) -> None:
    one = chain(1)
    data, board = Data(one, busy=busy), Board()
    runs = ChainRuns(data, Asker(refusal), clock=lambda: NOW)
    started = asyncio.run(runs.start_scheduled(EVA, one, board))  # type: ignore[arg-type]
    assert started.code == code
    assert data.tasks.added == []
    assert [(d.action, d.reason_code, d.outcome.value) for d in data.audit] == [
        ("chain.run", code, "deny"),
        ("chain.schedule_skipped", code, "deny"),
    ]
    assert data.audit[1].target_ref == f"chain:{one.chain_id}"
    ((slug, workspace_id, note),) = board.notes
    assert (slug, workspace_id, note.agent_id, note.step) == (
        "eva",
        EVA.workspace_id,
        A,
        WorkStep.CHAIN_SKIPPED,
    )
    assert note.body == skipped_note(one, code)
    assert note.body.startswith("The chain 'Morning news' did not start on its schedule: ")


def test_a_refused_scheduled_start_without_a_board_is_still_audited() -> None:
    one = chain(1)
    data = Data(one, busy=True)
    runs = ChainRuns(data, Asker(), clock=lambda: NOW)
    asyncio.run(runs.start_scheduled(EVA, one, None))
    assert [d.action for d in data.audit] == ["chain.run", "chain.schedule_skipped"]


# ---- the job


class Scheduled:
    def __init__(self, chains: list[AgentChain], *, fail: bool = False, win: bool = True) -> None:
        self.chains = chains
        self.fail = fail
        self.win = win
        self.claims: list[tuple[UUID, date]] = []

    async def scheduled(self) -> list[AgentChain]:
        if self.fail:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return self.chains

    async def claim_day(self, chain_id: UUID, today: date) -> bool:
        self.claims.append((chain_id, today))
        return self.win


class Starter:
    def __init__(self, code: str = ChainCode.STARTED) -> None:
        self.code = code
        self.started: list[tuple[str, UUID, object]] = []

    async def start_scheduled(self, workspace: WorkspaceRow, chain: AgentChain, board: Any) -> RunStarted:
        self.started.append((workspace.slug, chain.chain_id, board))
        return RunStarted(self.code)


class Directory:
    def __init__(self, *rows: WorkspaceRow) -> None:
        self.rows = rows

    def all(self) -> tuple[WorkspaceRow, ...]:
        return self.rows


async def dubai() -> ZoneInfo:
    return DUBAI


def job(
    by_workspace: dict[UUID, Scheduled],
    starter: Starter,
    *,
    board: Any = None,
    directory: Directory | None = None,
    zone: Any = dubai,
    check_every_s: float = 60.0,
) -> ChainSchedules:
    async def chains(workspace_id: UUID) -> Scheduled:
        return by_workspace[workspace_id]

    made = Board() if board is None else board

    async def board_source() -> Any:
        if isinstance(made, Exception):
            raise made
        return made

    return ChainSchedules(
        chains=chains,
        starter=starter,
        board=board_source,
        directory=directory or Directory(EVA),
        clock=lambda: NOW,
        zone=zone,
        check_every_s=check_every_s,
    )


def test_a_due_chain_is_claimed_then_started_and_one_not_due_is_left() -> None:
    due, later, done, weekend = chain(1), chain(2, at=time(9, 0)), chain(3, last=TODAY), chain(4, days=96)
    store, starter = Scheduled([due, later, done, weekend]), Starter()
    the_job = job({EVA.workspace_id: store}, starter)
    assert asyncio.run(the_job.tick()) == 1
    assert store.claims == [(due.chain_id, TODAY)]
    assert [(slug, cid) for slug, cid, _ in starter.started] == [("eva", due.chain_id)]
    assert isinstance(starter.started[0][2], Board)  # where a refusal's note would go


def test_whoever_loses_the_claim_starts_nothing() -> None:
    store, starter = Scheduled([chain(1)], win=False), Starter()
    assert asyncio.run(job({EVA.workspace_id: store}, starter).tick()) == 0
    assert len(store.claims) == 1
    assert starter.started == []


def test_a_refused_start_counts_as_not_started() -> None:
    store, starter = Scheduled([chain(1)]), Starter(ChainCode.BUSY)
    assert asyncio.run(job({EVA.workspace_id: store}, starter).tick()) == 0
    assert len(starter.started) == 1


def test_a_workspace_the_database_cannot_read_never_stops_the_others(
    capsys: pytest.CaptureFixture[str],
) -> None:
    down, up, starter = Scheduled([chain(1)], fail=True), Scheduled([chain(2)]), Starter()
    the_job = job({EVA.workspace_id: down, CAFE.workspace_id: up}, starter, directory=Directory(EVA, CAFE))
    assert asyncio.run(the_job.tick()) == 1
    assert [slug for slug, _, _ in starter.started] == ["cafe"]
    said = capsys.readouterr().err
    assert '"event": "chain_schedules_unread"' in said
    assert "Morning news" not in said  # never a chain's words in a log


def test_without_a_board_the_start_goes_on_and_the_board_is_asked_again_later() -> None:
    store, starter = Scheduled([chain(1)]), Starter()
    the_job = job({EVA.workspace_id: store}, starter, board=StoreError(StoreErrorCode.UNAVAILABLE, "down"))
    assert asyncio.run(the_job.tick()) == 1
    assert starter.started[0][2] is None


def test_the_job_checks_until_closed_and_an_unexpected_error_never_ends_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    asked = 0

    async def flaky() -> ZoneInfo:
        nonlocal asked
        asked += 1
        if asked == 1:
            raise RuntimeError("boom")
        return DUBAI

    store, starter = Scheduled([chain(1)]), Starter()
    the_job = job({EVA.workspace_id: store}, starter, zone=flaky, check_every_s=0.001)

    async def body() -> None:
        await the_job.start()
        for _ in range(200):
            if starter.started:
                break
            await asyncio.sleep(0.005)
        await the_job.close()
        await the_job.close()  # closing twice is harmless

    asyncio.run(body())
    assert asked >= 2
    assert starter.started
    assert '"event": "chain_schedule_job_failed"' in capsys.readouterr().err
