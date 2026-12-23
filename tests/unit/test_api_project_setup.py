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
from agentzaaheen.core.api.project_setup import DashboardSetup, SetupIn, SetupOut
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Role
from agentzaaheen.core.policy.agent_schedules import WantedSchedule
from agentzaaheen.core.policy.chains import ChainSchedule
from agentzaaheen.core.policy.project_setup import SetupVerdict, WantedAgent, WantedSetup
from agentzaaheen.core.store import ProjectSetup, StoreError, StoreErrorCode, WorkspaceRow
from tests.fixtures.principals import ADMIN, acting_as, as_owner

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
EVA = WorkspaceRow(UUID(int=77), "eva", "Eva")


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
        self.kept = ProjectSetup("A shop.", ("README.md",), "user:x", NOW, NOW)
        return self.verdict


def desk(control: Control, woken: list[str] | None = None) -> DashboardSetup:
    async def opened() -> Any:
        return control

    async def zone() -> ZoneInfo:
        return ZoneInfo("Asia/Dubai")

    return DashboardSetup(opened, zone, None if woken is None else (lambda: woken.append("docs")))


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
    assert done.json() == {
        "connected": True,
        "approved": {"brief": "A shop.", "documents": ["README.md"], "set_at": "2026-12-18T09:00:00Z"},
        "may_approve": True,
        "may_board": True,
        "claude_key": True,
        "zone": "Asia/Dubai",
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
