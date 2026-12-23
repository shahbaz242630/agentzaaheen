"""When a single agent starts by itself, on the Agents tab: behind the door, only from our page."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, time
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.agent_schedules import (
    AgentScheduleIn,
    AgentSchedulesOut,
    DashboardAgentSchedules,
    permitted,
    schedule_out,
)
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.agent_schedules import ScheduleVerdict, WantedSchedule
from agentzaaheen.core.policy.chains import ChainSchedule
from agentzaaheen.core.store import AgentSchedule, StoreError, StoreErrorCode, WorkspaceRow
from tests.fixtures.principals import ADMIN, MEMBER, OWNER, VIEWER, acting_as, as_owner

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
AGENT = UUID(int=1)
LIST = "/api/workspaces/eva/agent-schedules"
ONE = f"/api/workspaces/eva/agents/{AGENT}/schedule"
WANTED = {"time": "20:00", "days": ["monday", "sunday"], "task": "Write today's post.", "on": True}
KEPT = AgentSchedule(AGENT, "Write today's post.", time(20, 0), 65, True, "user:x", NOW, NOW)


class Fake:
    def __init__(self, verdict: ScheduleVerdict = ScheduleVerdict.DONE) -> None:
        self.verdict = verdict
        self.saved: list[tuple[UUID, AgentScheduleIn, Any]] = []
        self.fail: Exception | None = None

    async def view(self, workspace: WorkspaceRow) -> AgentSchedulesOut:
        if self.fail is not None:
            raise self.fail
        return AgentSchedulesOut(connected=True, schedules=(schedule_out(KEPT),), zone="Asia/Dubai")

    async def options(self, agent_id: UUID, schedule: AgentScheduleIn) -> dict[str, Any]:
        return {"challenge": f"{agent_id}"}

    async def save(
        self, workspace: WorkspaceRow, agent_id: UUID, schedule: AgentScheduleIn, credential: Any
    ) -> ScheduleVerdict:
        if self.fail is not None:
            raise self.fail
        self.saved.append((agent_id, schedule, credential))
        return self.verdict


def client(schedules: Fake | None) -> TestClient:
    app = create_app(SamplePortfolio(NOW), agent_schedules=schedules, owner=as_owner)
    return TestClient(app, base_url="http://127.0.0.1")


def test_the_list_shows_each_schedule_and_says_when_there_is_no_database() -> None:
    assert client(Fake()).get(LIST).json() == {
        "connected": True,
        "schedules": [{**WANTED, "agent_id": str(AGENT)}],
        "zone": "Asia/Dubai",
        "may_change": True,
    }
    assert client(None).get(LIST).json() == {
        "connected": False, "schedules": [], "zone": None, "may_change": False,
    }  # fmt: skip


@pytest.mark.parametrize(("who", "may"), [(OWNER, True), (ADMIN, True), (MEMBER, False), (VIEWER, False)])
def test_only_an_admin_or_the_owner_may_change_one(who: Principal, may: bool) -> None:
    assert permitted(AgentSchedulesOut(connected=True), who).may_change is may


def test_a_change_goes_through_and_answers_the_list() -> None:
    fake = Fake()
    c = client(fake)
    done = c.put(ONE, json={"schedule": WANTED, "credential": {"id": "x"}}, headers=OURS)
    assert (done.status_code, len(done.json()["schedules"])) == (200, 1)
    ((agent, wanted, credential),) = fake.saved
    assert (agent, credential) == (AGENT, {"id": "x"})
    assert wanted.wanted() == WantedSchedule(ChainSchedule(time(20, 0), 65), "Write today's post.", True)
    options = c.post(f"{ONE}/options", json={"schedule": WANTED}, headers=OURS)
    assert options.json() == {"options": {"challenge": str(AGENT)}}


def test_refusals_are_plain_codes_and_bad_schedules_stop_at_the_door() -> None:
    c = client(Fake(ScheduleVerdict.NEEDS_PASSKEY))
    refused = c.put(ONE, json={"schedule": WANTED}, headers=OURS)
    assert (refused.status_code, refused.json()["detail"]) == (409, "agent_schedule.needs_passkey")
    bad: list[dict[str, Any]] = [
        {"time": "24:00"}, {"days": []}, {"days": ["someday"]}, {"task": ""}, {"task": "x" * 2001},
    ]  # fmt: skip
    for wrong in bad:
        assert c.put(ONE, json={"schedule": {**WANTED, **wrong}}, headers=OURS).status_code == 422
    assert c.put(ONE, json={"schedule": WANTED}).status_code == 403  # only our page
    none = client(None).put(ONE, json={"schedule": WANTED}, headers=OURS)
    assert (none.status_code, none.json()["detail"]) == (503, "agent_schedule.not_connected")


def test_without_the_store_or_with_a_bad_passkey_it_says_why() -> None:
    fake = Fake()
    fake.fail = StoreError(StoreErrorCode.UNAVAILABLE, "down")
    down = client(fake).get(LIST)
    assert (down.status_code, down.json()["detail"]) == (503, "agent_schedule.store_unavailable")
    fake.fail = PasskeyError("passkey.no_passkey")
    bad = client(fake).put(ONE, json={"schedule": WANTED}, headers=OURS)
    assert (bad.status_code, bad.json()["detail"]) == (409, "passkey.no_passkey")


def test_the_dashboard_saves_as_the_person_asking_in_the_tenants_zone() -> None:
    calls: list[Any] = []

    class Control:
        async def listed(self, workspace_id: UUID) -> list[AgentSchedule]:
            return [KEPT]

        async def options(self, agent_id: UUID, wanted: WantedSchedule) -> dict[str, object]:
            return {"for": wanted.task}

        async def save(self, *args: Any, **who: Any) -> ScheduleVerdict:
            calls.append((args, who))
            return ScheduleVerdict.DONE

    async def control() -> Any:
        return Control()

    async def zone() -> ZoneInfo:
        return ZoneInfo("Asia/Dubai")

    eva = WorkspaceRow(UUID(int=77), "eva", "Eva")
    desk, wanted = DashboardAgentSchedules(control, zone), AgentScheduleIn.model_validate(WANTED)

    async def body() -> None:
        shown = await desk.view(eva)
        assert (shown.zone, shown.schedules) == ("Asia/Dubai", (schedule_out(KEPT),))
        assert await desk.options(AGENT, wanted) == {"for": "Write today's post."}
        assert await acting_as(ADMIN, desk.save(eva, AGENT, wanted, None)) is ScheduleVerdict.DONE

    asyncio.run(body())
    ((args, who),) = calls
    assert args == (eva.workspace_id, AGENT, wanted.wanted(), None)
    assert who == {"principal": ADMIN, "zone": ZoneInfo("Asia/Dubai")}
