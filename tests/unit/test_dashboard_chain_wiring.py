"""How the dashboard wires agent chains and their schedules (ADR-049 slices b and c), over fakes."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from agentzaaheen.core.scheduler import Schedule
from tools import dashboard
from tools.dashboard_agent_schedules import AgentScheduleJob
from tools.dashboard_chain_schedules import ChainSchedules

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)


def done[T](pending: Awaitable[T]) -> T:
    async def wait() -> T:
        return await pending

    return asyncio.run(wait())


class Summaries:
    async def schedule(self) -> Schedule:
        return Schedule(zone=ZoneInfo("Europe/London"))


class Board:
    pass


class Runner:
    def work_board(self) -> Board:
        return Board()


class Switches:
    async def chain_control(self) -> Any:
        raise AssertionError("not needed")

    async def agent_control(self) -> Any:
        raise AssertionError("not needed")

    async def chain_results(self) -> Any:
        raise AssertionError("not needed")

    async def agent_chains(self, workspace_id: UUID) -> Any:
        raise AssertionError("not needed")

    async def agent_schedules(self, workspace_id: UUID) -> Any:
        raise AssertionError("not needed")

    async def runner(self, model: object) -> Runner:
        assert model is None  # code only: a refused start's note needs no model
        return Runner()


class Asking:
    chains = object()


class Directory:
    def all(self) -> list[object]:
        return []


def test_the_chains_and_their_schedules_use_the_settings_zone() -> None:
    switches, summaries = Switches(), Summaries()
    chains = dashboard._chains(switches, Asking(), summaries)  # type: ignore[arg-type]
    assert chains is not None
    assert done(chains._zone()).key == "Europe/London"
    job = dashboard._chain_schedules(
        switches,  # type: ignore[arg-type]
        Asking(),  # type: ignore[arg-type]
        summaries,  # type: ignore[arg-type]
        directory=Directory(),  # type: ignore[arg-type]
        clock=lambda: NOW,
    )
    assert isinstance(job, ChainSchedules)
    assert isinstance(done(job._board_source()), Board)
    assert done(job._zone()).key == "Europe/London"


def test_without_the_database_or_the_task_worker_there_is_no_schedule_job() -> None:
    switches: Any = Switches()
    summaries: Any = Summaries()
    asking: Any = Asking()
    directory: Any = Directory()
    assert dashboard._chains(None, None, None) is None
    for parts in ((None, asking, summaries), (switches, None, summaries), (switches, asking, None)):
        assert dashboard._chain_schedules(*parts, directory=directory, clock=lambda: NOW) is None

    class Idle:
        chains = None  # a task worker without a database for chains

    idle: Any = Idle()
    when = lambda: NOW  # noqa: E731
    assert dashboard._chain_schedules(switches, idle, summaries, directory=directory, clock=when) is None


def test_single_agents_schedules_use_the_same_zone_and_board() -> None:
    switches: Any = Switches()
    summaries: Any = Summaries()
    asking: Any = Asking()
    directory: Any = Directory()
    when = lambda: NOW  # noqa: E731
    job = dashboard._agent_schedules(switches, asking, summaries, directory=directory, clock=when)
    assert isinstance(job, AgentScheduleJob)
    assert isinstance(done(job._board_source()), Board)
    assert done(job._zone()).key == "Europe/London"
    for parts in ((None, asking, summaries), (switches, None, summaries), (switches, asking, None)):
        assert dashboard._agent_schedules(*parts, directory=directory, clock=when) is None
