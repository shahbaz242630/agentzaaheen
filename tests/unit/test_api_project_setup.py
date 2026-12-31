"""Setting a project up with one approval: behind the door, only from our page (0078)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, time
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.api.project_setup import Around, DashboardSetup, SetupIn, SetupOut, need_of
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Role
from agentzaaheen.core.policy.agent_schedules import WantedSchedule
from agentzaaheen.core.policy.chains import ChainSchedule
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.policy.project_setup import SetupVerdict, WantedAgent, WantedSetup
from agentzaaheen.core.scheduler.start_times import Start
from agentzaaheen.core.store import ProjectSetup, StoreError, StoreErrorCode, WorkspaceRow
from tests.fixtures.principals import ADMIN, MEMBER, VIEWER, acting_as, as_owner

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
URL = "/api/workspaces/eva/setup"
SETUP: dict[str, Any] = {
    "brief": "A shop.",
    "documents": ["README.md"],
    "agents": [
        {
            "role_id": "writer",
            "schedule": {"time": "20:00", "days": ["monday"], "task": "Write.", "on": True},
        },
        {"role_id": "research", "schedule": None},
    ],
    "cap_minor": 2000,
    "board": True,
}
WANTED = WantedSetup(
    "A shop.",
    ("README.md",),
    (
        WantedAgent("writer", WantedSchedule(ChainSchedule(time(20, 0), 1), "Write.", True)),
        WantedAgent("research", None),
    ),
    2000,
    True,
)


class Control:
    """The rules, saying what they were asked."""

    def __init__(self, verdict: SetupVerdict = SetupVerdict.DONE) -> None:
        self.verdict = verdict
        self.kept: ProjectSetup | None = None
        self.calls: list[Any] = []
        self.fail: Exception | None = None

    async def approved(self, workspace_id: UUID) -> ProjectSetup | None:
        if self.fail is not None:
            raise self.fail
        return self.kept

    def may(self, role: Role, *, board: bool) -> bool:
        return not board or role is Role.OWNER

    async def claude_key(self) -> bool:
        return True

    async def options(self, workspace_id: UUID, wanted: WantedSetup) -> dict[str, object]:
        return {"for": wanted.brief}

    async def approve(self, *args: Any, **who: Any) -> SetupVerdict:
        self.calls.append((args, who))
        self.kept = ProjectSetup("A shop.", ("README.md",), "user:x", NOW, NOW, ("Maps",))
        return self.verdict


EVA = WorkspaceRow(UUID(int=77), "eva", "Eva")
OTHER = UUID(int=78)
AROUND = Around(
    {
        EVA.workspace_id: (Start(time(20, 0), 127), Start(time(20, 30), 2)),
        OTHER: (Start(time(20, 30), 1), Start(time(21, 0), 1)),
    },
    {"support": "mailbox"},
)


def desk(control: Control, woken: list[str] | None = None, around: Around | None = None) -> DashboardSetup:
    async def opened() -> Any:
        return control

    async def zone() -> ZoneInfo:
        return ZoneInfo("Asia/Dubai")

    async def beside(workspace: WorkspaceRow) -> Around:
        return around or Around()

    woke = None if woken is None else (lambda: woken.append("docs"))
    return DashboardSetup(opened, zone, woke, None if around is None else beside)


def client(control: Control | None, woken: list[str] | None = None) -> TestClient:
    setups = None if control is None else desk(control, woken)
    app = create_app(SamplePortfolio(NOW), setups=setups, owner=as_owner)
    return TestClient(app, base_url="http://127.0.0.1")


def test_approving_goes_through_whole_and_the_documents_are_read_at_once() -> None:
    control, woken = Control(), list[str]()
    c = client(control, woken)
    assert c.get(URL).json()["approved"] is None
    options = c.post(f"{URL}/options", json={"setup": SETUP}, headers=OURS)
    assert options.json() == {"options": {"for": "A shop."}}
    done = c.put(URL, json={"setup": SETUP, "credential": {"id": "x"}}, headers=OURS)
    assert done.status_code == 200
    shown = done.json()
    free = shown.pop("free")
    assert (free[:3], len(free)) == (["20:00", "20:20", "20:40"], 40)  # nothing else starts on this install
    assert shown == {
        "connected": True,
        "approved": {
            "brief": "A shop.",
            "documents": ["README.md"],
            "planned": ["Maps"],
            "unclear": [],
            "set_at": "2026-12-18T09:00:00Z",
        },
        "may_approve": True,
        "may_board": True,
        "claude_key": True,
        "zone": "Asia/Dubai",
        "taken": [],
        "latest_here": None,
        "unserved": [],
    }
    ((args, who),) = control.calls
    assert args[1:] == (WANTED, {"id": "x"})
    assert who["zone"] == ZoneInfo("Asia/Dubai")
    assert woken == ["docs"]


@pytest.mark.parametrize(
    ("verdict", "wakes"),
    [(SetupVerdict.NEEDS_PASSKEY, []), (SetupVerdict.PART_DONE, ["docs"])],
)
def test_refusals_are_plain_codes(verdict: SetupVerdict, wakes: list[str]) -> None:
    woken: list[str] = []
    refused = client(Control(verdict), woken).put(URL, json={"setup": SETUP}, headers=OURS)
    assert (refused.status_code, refused.json()["detail"], woken) == (409, verdict.value, wakes)


def test_bad_setups_other_pages_and_no_database_stop_at_the_door() -> None:
    c = client(Control())
    bad: tuple[dict[str, Any], ...] = (
        {"brief": ""},
        {"agents": "all"},
        {"cap_minor": 0},
        {"documents": ["a.md"] * 13},
        {"more": 1},
    )
    for wrong in bad:
        assert c.put(URL, json={"setup": {**SETUP, **wrong}}, headers=OURS).status_code == 422
    assert c.put(URL, json={"setup": SETUP}).status_code == 403
    none = client(None)
    assert none.get(URL).json()["connected"] is False
    refused = none.put(URL, json={"setup": SETUP}, headers=OURS)
    assert (refused.status_code, refused.json()["detail"]) == (503, "setup.not_connected")


def test_without_the_store_or_a_passkey_it_says_why() -> None:
    control = Control()
    control.fail = StoreError(StoreErrorCode.UNAVAILABLE, "down")
    down = client(control).get(URL)
    assert (down.status_code, down.json()["detail"]) == (503, "setup.store_unavailable")
    control.fail = PasskeyError("passkey.no_passkey")
    bad = client(control).get(URL)
    assert (bad.status_code, bad.json()["detail"]) == (409, "passkey.no_passkey")


def test_the_board_is_shown_as_the_owners_alone() -> None:
    async def body() -> SetupOut:
        shown = await acting_as(ADMIN, desk(Control()).view(EVA))
        assert await acting_as(ADMIN, desk(Control()).approve(EVA, SetupIn.model_validate(SETUP), None)) is (
            SetupVerdict.DONE
        )
        return shown

    shown = asyncio.run(body())
    assert (shown.may_approve, shown.may_board) == (True, False)


def test_the_times_offered_are_clear_of_every_start_and_say_only_when() -> None:
    shown = asyncio.run(desk(Control(), around=AROUND).view(EVA)).model_dump(mode="json")
    assert shown["free"][:2] == ["21:20", "21:40"]
    every = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    # Two starts at one time read as one: not how many there are, nor whose.
    assert shown["taken"] == [
        {"time": "20:00", "days": every},
        {"time": "20:30", "days": ["monday", "tuesday"]},
        {"time": "21:00", "days": ["monday"]},
    ]
    assert shown["latest_here"] == "20:30"  # its own latest, not the other project's
    assert shown["unserved"] == [{"role_id": "support", "needs": "mailbox"}]


@pytest.mark.parametrize(
    ("rooms", "around", "times"),
    [
        ((EVA.workspace_id,), AROUND, 0),
        ((EVA.workspace_id, OTHER), AROUND, 3),
        ((EVA.workspace_id,), Around({EVA.workspace_id: AROUND.starts[EVA.workspace_id]}), 2),
    ],
)
def test_taken_times_go_only_to_who_may_see_every_project_they_are_from(
    rooms: tuple[UUID, ...], around: Around, times: int
) -> None:
    who = Principal(
        role=Role.ADMIN, user_id=UUID(int=5), tenant_role=None,
        workspace_roles=tuple((room, Role.ADMIN) for room in rooms),
    ).in_workspace(EVA.workspace_id)  # fmt: skip
    shown = asyncio.run(acting_as(who, desk(Control(), around=around).view(EVA)))
    assert len(shown.taken) == times
    assert shown.latest_here == "20:30"  # this project is theirs
    assert shown.free[0] == ("21:20" if OTHER in around.starts else "20:50")  # still clear of all of them


@pytest.mark.parametrize("who", [MEMBER, VIEWER])
def test_who_cannot_approve_learns_nothing_of_other_projects_starts(who: Principal) -> None:
    class Rules(Control):
        def may(self, role: Role, *, board: bool) -> bool:
            return role in {Role.OWNER, Role.ADMIN}

    shown = asyncio.run(acting_as(who, desk(Rules(), around=AROUND).view(EVA)))
    assert (shown.taken, shown.unserved, shown.free[:2]) == ((), (), ("20:00", "20:20"))


@pytest.mark.parametrize(
    ("tools", "need"),
    [
        ({"email.read", "email.draft", "folder.search"}, "mailbox"),
        ({"revenue.read", "findings.read"}, "payments"),
        ({"revenue.read", "supabase.read"}, None),  # it can work from the other one
        ({"findings.read", "folder.search"}, None),
        ({"web.search"}, None),
        (set(), None),
    ],
)
def test_what_a_role_cannot_work_without(tools: set[str], need: str | None) -> None:
    assert need_of(frozenset(tools)) == need


def test_what_may_not_work_goes_through_as_its_own_lists() -> None:
    control = Control()
    sent = SETUP | {"planned": ["Maps"], "unclear": ["Answers calls"]}
    done = client(control).put(URL, json={"setup": sent, "credential": {"id": "x"}}, headers=OURS)
    assert done.status_code == 200
    (_workspace, wanted, _credential), _who = control.calls[0]
    assert (wanted.planned, wanted.unclear) == (("Maps",), ("Answers calls",))
    too_many = SETUP | {"unclear": ["x"] * 13}
    assert client(control).put(URL, json={"setup": too_many}, headers=OURS).status_code == 422
