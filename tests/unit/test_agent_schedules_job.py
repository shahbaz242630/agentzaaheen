"""The job that gives single agents their scheduled task, over fakes of the store and the task worker."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, time
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from agentzaaheen.core.api.agent_ask import STARTED, Asked
from agentzaaheen.core.policy import AuditDraft
from agentzaaheen.core.store import AgentSchedule, StoreError, StoreErrorCode, WorkspaceRow
from tools.dashboard_agent_schedules import AgentScheduleJob
from tools.dashboard_ask import LaptopAsk

NOW = datetime(2026, 12, 18, 16, 0, tzinfo=UTC)  # Friday 20:00 in Dubai
TODAY = date(2026, 12, 18)
EVA = WorkspaceRow(UUID(int=77), "eva", "Eva")
CAFE = WorkspaceRow(UUID(int=78), "cafe", "Cafe")
DOWN = StoreError(StoreErrorCode.UNAVAILABLE, "down")


def schedule(n: int, at: time = time(20, 0), days: int = 127, last: date | None = None) -> AgentSchedule:
    return AgentSchedule(UUID(int=n), "Secret words.", at, days, True, "user:x", NOW, NOW, last)


class Store:
    def __init__(self, *found: AgentSchedule, fail: bool = False, win: bool = True) -> None:
        self.found, self.fail, self.win = list(found), fail, win
        self.claims: list[tuple[UUID, date]] = []

    async def scheduled(self) -> list[AgentSchedule]:
        if self.fail:
            raise DOWN
        return self.found

    async def claim_day(self, agent_id: UUID, today: date) -> AgentSchedule | None:
        self.claims.append((agent_id, today))
        return next(s for s in self.found if s.agent_id == agent_id) if self.win else None


class Starter:
    def __init__(self, *answers: str | Exception) -> None:
        self.answers = list(answers)
        self.started: list[tuple[str, UUID]] = []

    async def start_scheduled(self, workspace: WorkspaceRow, one: AgentSchedule, board: Any) -> Asked:
        self.started.append((workspace.slug, one.agent_id))
        said = self.answers.pop(0) if self.answers else STARTED
        if isinstance(said, Exception):
            raise said
        return Asked(said)


class Directory:
    def __init__(self, *rows: WorkspaceRow) -> None:
        self.rows = rows

    def all(self) -> tuple[WorkspaceRow, ...]:
        return self.rows


def job(stores: dict[UUID, Store], starter: Starter, *, broken: bool = False) -> AgentScheduleJob:
    async def of(workspace_id: UUID) -> Store:
        return stores[workspace_id]

    async def board() -> Any:
        return object()

    async def zone() -> ZoneInfo:
        if broken:
            raise RuntimeError("boom")
        return ZoneInfo("Asia/Dubai")

    rows = [w for w in (EVA, CAFE) if w.workspace_id in stores]
    return AgentScheduleJob(
        schedules=of,
        starter=starter,
        board=board,
        directory=Directory(*rows),
        clock=lambda: NOW,
        zone=zone,
        check_every_s=0.001,
    )


def test_only_a_due_agent_is_claimed_and_started() -> None:
    due, later, done, weekend = (
        schedule(1), schedule(2, at=time(20, 1)), schedule(3, last=TODAY), schedule(4, days=96),
    )  # fmt: skip
    store, starter = Store(due, later, done, weekend), Starter()
    assert asyncio.run(job({EVA.workspace_id: store}, starter).tick()) == 1
    assert store.claims == [(due.agent_id, TODAY)]
    assert starter.started == [("eva", due.agent_id)]


def test_after_a_stop_the_evening_goes_on_in_its_own_order_across_projects() -> None:
    eva = Store(schedule(1, at=time(19, 40)), schedule(2, at=time(18, 0)))
    cafe, starter = Store(schedule(3, at=time(19, 0))), Starter()
    assert asyncio.run(job({EVA.workspace_id: eva, CAFE.workspace_id: cafe}, starter).tick()) == 3
    assert [agent.int for _, agent in starter.started] == [2, 3, 1]


def test_whoever_loses_the_claim_starts_nothing_and_a_refusal_is_not_a_start() -> None:
    starter = Starter()
    assert asyncio.run(job({EVA.workspace_id: Store(schedule(1), win=False)}, starter).tick()) == 0
    assert starter.started == []
    refused = Starter("run.agent_off")
    assert asyncio.run(job({EVA.workspace_id: Store(schedule(1))}, refused).tick()) == 0


def test_one_failed_start_or_workspace_never_stops_the_others(capsys: pytest.CaptureFixture[str]) -> None:
    starter = Starter(DOWN)
    assert asyncio.run(job({EVA.workspace_id: Store(schedule(1), schedule(2))}, starter).tick()) == 1
    assert '"event": "agent_schedule_failed"' in capsys.readouterr().err
    stores = {EVA.workspace_id: Store(fail=True), CAFE.workspace_id: Store(schedule(3))}
    assert asyncio.run(job(stores, Starter()).tick()) == 1
    said = capsys.readouterr().err
    assert '"event": "agent_schedules_unread"' in said
    assert "Secret words" not in said


def test_an_unexpected_error_is_logged_and_the_job_goes_on(capsys: pytest.CaptureFixture[str]) -> None:
    async def body() -> None:
        the_job = job({EVA.workspace_id: Store()}, Starter(), broken=True)
        await the_job.start()
        await asyncio.sleep(0.05)
        await the_job.close()

    asyncio.run(body())
    assert capsys.readouterr().err.count('"event": "agent_schedule_job_failed"') >= 2


def test_a_refusal_without_a_board_is_still_audited() -> None:
    class View:
        agents = ()

    class Control:
        async def view(self, workspace_id: UUID) -> View:
            return View()

    class Switches:
        audit: list[AuditDraft] = []  # noqa: RUF012  # one test's own

        async def agent_control(self) -> Control:
            return Control()

        async def record(self, draft: AuditDraft) -> None:
            self.audit.append(draft)

    class Library:
        def get(self, role_id: str) -> None:
            return None

    switches: Any = Switches()
    library: Any = Library()
    asking = LaptopAsk(switches, None, library, clock=lambda: NOW)
    asked = asyncio.run(asking.start_scheduled(EVA, schedule(1), None))
    assert asked.verdict == "ask.no_model"
    assert [(d.action, d.reason_code) for d in switches.audit] == [
        ("agents.task_given", "ask.no_model"),
        ("agent.schedule_skipped", "ask.no_model"),
    ]
