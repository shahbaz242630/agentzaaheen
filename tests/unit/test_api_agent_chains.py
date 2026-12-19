"""Agent chains on the Agents tab: behind the workspace door, only from our page; refusals are plain codes."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, time
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.agent_chains import (
    ChainIn,
    ChainOptionsIn,
    ChainOut,
    ChainsOut,
    DashboardChains,
    ScheduleIn,
    StepOut,
    permitted,
)
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.chains import ChainChange, ChainSchedule, ChainVerdict, ChainWords
from agentzaaheen.core.runner.chains import RunStarted
from agentzaaheen.core.store import AgentChain, ChainState, StoreError, StoreErrorCode, WorkspaceRow
from tests.fixtures.principals import ADMIN, MEMBER, OWNER, VIEWER, acting_as, as_owner

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
A, B = UUID(int=1), UUID(int=2)
CHAIN = UUID(int=9)
BASE = "/api/workspaces/eva/chains"
WORDS = {"name": "Morning news", "task": "Find the news.", "steps": [str(A), str(B)]}


class FakeChains:
    def __init__(self, verdict: ChainVerdict = ChainVerdict.DONE, run: str = "chain.started") -> None:
        self.verdict = verdict
        self.run_code = run
        self.calls: list[tuple[str, Any]] = []
        self.fail: Exception | None = None

    def _check(self) -> None:
        if self.fail is not None:
            raise self.fail

    async def view(self, workspace: WorkspaceRow) -> ChainsOut:
        self._check()
        steps = (StepOut(agent_id=A, title="Researcher"), StepOut(agent_id=B, title="Writer"))
        out = ChainOut(
            id=CHAIN, name="Morning news", task="Find the news.", steps=steps, state="on", last_run=None
        )
        return ChainsOut(connected=True, chains=(out,))

    async def options(self, workspace: WorkspaceRow, asked: ChainOptionsIn) -> dict[str, Any]:
        self.calls.append(("options", asked.change))
        return {"challenge": "x"}

    async def create(
        self, workspace: WorkspaceRow, chain: ChainIn, credential: dict[str, Any] | None
    ) -> ChainVerdict:
        self._check()
        self.calls.append(("create", (chain.name, credential)))
        return self.verdict

    async def edit(
        self, workspace: WorkspaceRow, chain_id: UUID, chain: ChainIn, credential: dict[str, Any] | None
    ) -> ChainVerdict:
        self.calls.append(("edit", (chain_id, credential)))
        return self.verdict

    async def pause(self, workspace: WorkspaceRow, chain_id: UUID) -> ChainVerdict:
        self.calls.append(("pause", chain_id))
        return self.verdict

    async def resume(
        self, workspace: WorkspaceRow, chain_id: UUID, credential: dict[str, Any] | None
    ) -> ChainVerdict:
        self.calls.append(("resume", credential))
        return self.verdict

    async def remove(
        self, workspace: WorkspaceRow, chain_id: UUID, credential: dict[str, Any] | None
    ) -> ChainVerdict:
        self.calls.append(("remove", credential))
        return self.verdict

    async def run(self, workspace: WorkspaceRow, chain_id: UUID, *, actor: str) -> RunStarted:
        self._check()
        self.calls.append(("run", actor))
        return RunStarted(self.run_code, UUID(int=20) if self.run_code == "chain.started" else None)

    async def set_schedule(
        self,
        workspace: WorkspaceRow,
        chain_id: UUID,
        schedule: ScheduleIn | None,
        credential: dict[str, Any] | None,
    ) -> ChainVerdict:
        self.calls.append(("schedule", (schedule, credential)))
        return self.verdict


def client(chains: FakeChains | None, who: Any = as_owner) -> TestClient:
    return TestClient(create_app(SamplePortfolio(NOW), chains=chains, owner=who), base_url="http://127.0.0.1")


def test_the_list_shows_each_chain_and_says_when_there_is_no_database() -> None:
    shown = client(FakeChains()).get(BASE).json()
    (one,) = shown["chains"]
    assert [s["title"] for s in one["steps"]] == ["Researcher", "Writer"]
    assert client(None).get(BASE).json() == {
        "connected": False,
        "chains": [],
        "zone": None,
        "may_run": False,
        "may_pause": False,
        "may_change": False,
    }


@pytest.mark.parametrize(
    ("who", "may"),
    [
        (OWNER, (True, True, True)),
        (ADMIN, (True, True, True)),
        (MEMBER, (True, True, False)),  # Run now and the brake; never a signed change
        (VIEWER, (False, False, False)),  # only reads: no chain button at all
    ],
)
def test_the_list_says_what_the_person_may_do_with_chains(who: Principal, may: tuple[bool, ...]) -> None:
    async def acting() -> Principal:
        return who

    listed = permitted(ChainsOut(connected=True, chains=()), who)
    assert (listed.may_run, listed.may_pause, listed.may_change) == may
    # A change's answer says so too (the app with sign-in off acts for the given person on a change).
    after = client(FakeChains(), acting).post(f"{BASE}/{CHAIN}/pause", json={}, headers=OURS).json()
    assert (after["may_run"], after["may_pause"], after["may_change"]) == may


def test_with_sign_in_off_a_read_shows_the_owners_buttons() -> None:
    """A read there does not look the person up: it is this computer's owner (every change checks again)."""
    shown = client(FakeChains()).get(BASE).json()
    assert (shown["may_run"], shown["may_pause"], shown["may_change"]) == (True, True, True)
    assert permitted(ChainsOut(connected=True, chains=()), None).may_change


def test_each_change_goes_through_and_answers_the_list() -> None:
    fake = FakeChains()
    c = client(fake)
    signed = {**WORDS, "credential": {"id": "x"}}
    assert c.post(BASE, json=signed, headers=OURS).status_code == 200
    assert c.patch(f"{BASE}/{CHAIN}", json=WORDS, headers=OURS).status_code == 200
    assert c.post(f"{BASE}/{CHAIN}/pause", json={}, headers=OURS).status_code == 200
    assert c.post(f"{BASE}/{CHAIN}/resume", json={}, headers=OURS).status_code == 200
    assert c.post(f"{BASE}/{CHAIN}/remove", json={"credential": {"id": "y"}}, headers=OURS).status_code == 200
    opts = c.post(f"{BASE}/options", json={"change": "resume", "chain_id": str(CHAIN)}, headers=OURS)
    assert opts.json() == {"options": {"challenge": "x"}}
    assert [k for k, _ in fake.calls] == ["create", "edit", "pause", "resume", "remove", "options"]
    assert fake.calls[0][1] == ("Morning news", {"id": "x"})


def test_a_refusal_is_its_plain_code_and_bad_words_are_refused_at_the_door() -> None:
    c = client(FakeChains(ChainVerdict.NEEDS_PASSKEY))
    refused = c.post(BASE, json=WORDS, headers=OURS)
    assert (refused.status_code, refused.json()["detail"]) == (409, "chain.needs_passkey")
    assert c.post(BASE, json={**WORDS, "steps": [str(A)]}, headers=OURS).status_code == 422
    assert c.post(BASE, json={**WORDS, "name": "x" * 81}, headers=OURS).status_code == 422
    assert c.post(BASE, json=WORDS).status_code == 403  # only our page
    assert client(None).post(BASE, json=WORDS, headers=OURS).json()["detail"] == "chain.not_connected"


def test_without_the_store_or_with_a_bad_passkey_it_says_why() -> None:
    fake = FakeChains()
    fake.fail = StoreError(StoreErrorCode.UNAVAILABLE, "down")
    down = client(fake).get(BASE)
    assert (down.status_code, down.json()["detail"]) == (503, "chain.store_unavailable")
    fake.fail = PasskeyError("passkey.no_passkey")
    bad = client(fake).post(BASE, json=WORDS, headers=OURS)
    assert (bad.status_code, bad.json()["detail"]) == (409, "passkey.no_passkey")


def test_run_now_is_a_members_and_not_a_viewers_and_refusals_are_codes() -> None:
    async def as_member() -> Principal:
        return MEMBER

    async def as_viewer() -> Principal:
        return VIEWER

    fake = FakeChains()
    started = client(fake, as_member).post(f"{BASE}/{CHAIN}/run", json={}, headers=OURS)
    assert (started.status_code, started.json()) == (
        202,
        {"verdict": "chain.started", "task_id": str(UUID(int=20))},
    )
    assert fake.calls == [("run", MEMBER.actor)]
    viewer = client(fake, as_viewer).post(f"{BASE}/{CHAIN}/run", json={}, headers=OURS)
    assert (viewer.status_code, viewer.json()["detail"]) == (403, "chain.not_allowed")
    busy = client(FakeChains(run="chain.busy")).post(f"{BASE}/{CHAIN}/run", json={}, headers=OURS)
    assert (busy.status_code, busy.json()["detail"]) == (409, "chain.busy")


# ---- the dashboard's own part, over fakes of the rules


class FakeControl:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    async def listed(self, workspace_id: UUID) -> list[object]:
        return []

    async def last_steps(self, workspace_id: UUID) -> dict[UUID, object]:
        return {}

    async def options(self, change: ChainChange, target: UUID, words: ChainWords | None) -> dict[str, object]:
        self.calls.append(("options", (change, target, words)))
        return {"ok": True}

    async def create(
        self, workspace_id: UUID, words: ChainWords, credential: object, *, principal: Principal
    ) -> tuple[ChainVerdict, UUID]:
        self.calls.append(("create", principal.actor))
        return ChainVerdict.DONE, CHAIN

    async def edit(
        self,
        workspace_id: UUID,
        chain_id: UUID,
        words: ChainWords,
        credential: object,
        *,
        principal: Principal,
    ) -> ChainVerdict:
        self.calls.append(("edit", principal.actor))
        return ChainVerdict.DONE

    async def pause(self, workspace_id: UUID, chain_id: UUID, *, principal: Principal) -> ChainVerdict:
        self.calls.append(("pause", principal.actor))
        return ChainVerdict.DONE

    async def resume(
        self, workspace_id: UUID, chain_id: UUID, credential: object, *, principal: Principal
    ) -> ChainVerdict:
        self.calls.append(("resume", principal.actor))
        return ChainVerdict.DONE

    async def remove(
        self, workspace_id: UUID, chain_id: UUID, credential: object, *, principal: Principal
    ) -> ChainVerdict:
        self.calls.append(("remove", principal.actor))
        return ChainVerdict.DONE


async def dubai() -> ZoneInfo:
    return ZoneInfo("Asia/Dubai")


class FakeAgents:
    async def view(self, workspace_id: UUID) -> Any:
        class Seen:
            agents: tuple[object, ...] = ()

        return Seen()


def test_the_dashboards_part_acts_for_the_person_and_names_a_new_chain_by_its_workspace() -> None:
    control = FakeControl()

    async def get_control() -> Any:
        return control

    async def get_agents() -> Any:
        return FakeAgents()

    part = DashboardChains(get_control, get_agents, None, zone=dubai)
    eva = WorkspaceRow(UUID(int=77), "eva", "Eva")
    words = ChainIn(name="N", task="T", steps=(A, B))

    async def body() -> list[object]:
        view = await part.view(eva)
        said: list[object] = [view.chains]
        said.append(await acting_as(OWNER, part.create(eva, words, None)))
        said.append(await acting_as(OWNER, part.edit(eva, CHAIN, words, None)))
        said.append(await acting_as(OWNER, part.pause(eva, CHAIN)))
        said.append(await acting_as(OWNER, part.resume(eva, CHAIN, None)))
        said.append(await acting_as(OWNER, part.remove(eva, CHAIN, None)))
        said.append((await part.run(eva, CHAIN, actor=OWNER.actor)).code)  # no task worker: no model
        said.append(await part.options(eva, ChainOptionsIn(change="create", chain=words)))
        for bad in (
            ChainOptionsIn(change="create"),
            ChainOptionsIn(change="resume", chain_id=CHAIN, chain=words),
        ):
            with pytest.raises(HTTPException):
                await part.options(eva, bad)
        return said

    said = asyncio.run(body())
    assert said == [(), *([ChainVerdict.DONE] * 5), "ask.no_model", {"ok": True}]
    assert control.calls[-1] == (
        "options",
        (ChainChange.CREATE, eva.workspace_id, ChainWords("N", "T", (A, B))),
    )


# ---- schedules (ADR-049 slice c)


def test_a_schedule_is_set_and_cleared_with_its_exact_time_and_days() -> None:
    fake = FakeChains()
    c = client(fake)
    wanted = {"schedule": {"time": "06:00", "days": ["monday", "friday"]}, "credential": {"id": "x"}}
    assert c.put(f"{BASE}/{CHAIN}/schedule", json=wanted, headers=OURS).status_code == 200
    assert c.put(f"{BASE}/{CHAIN}/schedule", json={"schedule": None}, headers=OURS).status_code == 200
    (set_to, credential), (cleared, _) = [call for kind, call in fake.calls if kind == "schedule"]
    assert (set_to.time, set_to.days, credential) == ("06:00", ("monday", "friday"), {"id": "x"})
    assert cleared is None
    opts = {"change": "schedule", "chain_id": str(CHAIN), "schedule": wanted["schedule"]}
    assert c.post(f"{BASE}/options", json=opts, headers=OURS).status_code == 200


@pytest.mark.parametrize(
    "schedule",
    [
        {"time": "6:00", "days": ["monday"]},
        {"time": "24:00", "days": ["monday"]},
        {"time": "06:60", "days": ["monday"]},
        {"time": "06:00", "days": []},
        {"time": "06:00", "days": ["mon"]},
        {"time": "06:00"},
    ],
)
def test_a_schedule_that_is_not_a_time_and_weekdays_is_refused_at_the_door(schedule: object) -> None:
    fake = FakeChains()
    put = client(fake).put(f"{BASE}/{CHAIN}/schedule", json={"schedule": schedule}, headers=OURS)
    assert put.status_code == 422
    assert fake.calls == []


def test_a_schedule_refusal_is_its_code_and_only_our_page_may_set_one() -> None:
    c = client(FakeChains(ChainVerdict.NEEDS_PASSKEY))
    path = f"{BASE}/{CHAIN}/schedule"
    refused = c.put(path, json={"schedule": None}, headers=OURS)
    assert (refused.status_code, refused.json()["detail"]) == (409, "chain.needs_passkey")
    assert c.put(path, json={"schedule": None}).status_code == 403


class ScheduleControl(FakeControl):
    async def listed(self, workspace_id: UUID) -> list[object]:
        who = OWNER.actor
        plain = AgentChain(CHAIN, "N", "T", (A, B), ChainState.PAUSED, who, NOW, who, NOW, NOW)
        timed = AgentChain(
            UUID(int=10), "M", "T", (A, B), ChainState.ON, who, NOW, who, NOW, NOW, time(6, 0), 31, None
        )
        return [plain, timed]

    async def schedule_options(self, chain_id: UUID, schedule: object) -> dict[str, object]:
        self.calls.append(("schedule_options", (chain_id, schedule)))
        return {"ok": "schedule"}

    async def set_schedule(  # as the rules take it
        self,
        workspace_id: UUID,
        chain_id: UUID,
        schedule: object,
        credential: object,
        *,
        principal: Principal,
        zone: ZoneInfo,
    ) -> ChainVerdict:
        self.calls.append(("set_schedule", (schedule, principal.actor, zone.key)))
        return ChainVerdict.DONE


def test_the_dashboards_part_shows_schedules_in_the_zone_and_sets_them_for_the_person() -> None:
    control = ScheduleControl()

    async def get_control() -> Any:
        return control

    async def get_agents() -> Any:
        return FakeAgents()

    part = DashboardChains(get_control, get_agents, None, zone=dubai)
    eva = WorkspaceRow(UUID(int=77), "eva", "Eva")
    at_six = ScheduleIn(time="06:00", days=("monday", "tuesday", "wednesday", "thursday", "friday"))

    async def body() -> list[object]:
        view = await part.view(eva)
        said: list[object] = [
            view.zone,
            [None if c.schedule is None else c.schedule.days for c in view.chains],
        ]
        said.append(await acting_as(OWNER, part.set_schedule(eva, CHAIN, at_six, None)))
        said.append(await acting_as(OWNER, part.set_schedule(eva, CHAIN, None, None)))
        said.append(
            await part.options(eva, ChainOptionsIn(change="schedule", chain_id=CHAIN, schedule=at_six))
        )
        said.append(await part.options(eva, ChainOptionsIn(change="schedule", chain_id=CHAIN)))
        for bad in (
            ChainOptionsIn(change="schedule"),
            ChainOptionsIn(
                change="schedule", chain_id=CHAIN, chain=ChainIn(name="N", task="T", steps=(A, B))
            ),
            ChainOptionsIn(change="resume", chain_id=CHAIN, schedule=at_six),
        ):
            with pytest.raises(HTTPException):
                await part.options(eva, bad)
        return said

    said = asyncio.run(body())
    assert said[:2] == ["Asia/Dubai", [None, ("monday", "tuesday", "wednesday", "thursday", "friday")]]
    assert said[2:] == [ChainVerdict.DONE, ChainVerdict.DONE, {"ok": "schedule"}, {"ok": "schedule"}]
    six = ChainSchedule(time(6, 0), 31)
    assert control.calls == [
        ("set_schedule", (six, OWNER.actor, "Asia/Dubai")),
        ("set_schedule", (None, OWNER.actor, "Asia/Dubai")),
        ("schedule_options", (CHAIN, six)),
        ("schedule_options", (CHAIN, None)),
    ]
