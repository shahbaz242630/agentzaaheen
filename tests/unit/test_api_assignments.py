"""The routes for a shared account's items with no project, and the owner's "Belongs to" (20 Dec 2026)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, assignments, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.api.assignments import AssignmentsDesk
from agentzaaheen.core.api.connections import ConnectionsDesk
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.assignments import AssignVerdict
from agentzaaheen.core.runner.connections import UnownedGroup, UnownedItems
from agentzaaheen.core.sdk import SharedItem
from agentzaaheen.core.store import StoreError, StoreErrorCode
from tests.fixtures.principals import ADMIN, MEMBER, OWNER, as_owner

NOW = datetime(2026, 12, 20, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
# A member of one workspace only (no tenant-wide role).
WORKSPACE_ONLY = MEMBER.model_copy(update={"tenant_role": None})
LOST = SharedItem(key="k-lost", slug="mystery", name="Mystery job", status="down")


class Control:
    """A stand-in AssignmentControl: records each call, answers with ``verdict`` (or raises ``refuse``)."""

    def __init__(self) -> None:
        self.verdict = AssignVerdict.SAVED
        self.refuse: Exception | None = None
        self.calls: list[tuple[str, str, str, str | None, bool, Principal]] = []

    async def options(
        self, connector: str, key: str, slug: str | None, *, principal: Principal
    ) -> dict[str, Any]:
        if self.refuse is not None:
            raise self.refuse
        self.calls.append(("options", connector, key, slug, False, principal))
        return {"challenge": "c"}

    async def save(
        self, connector: str, key: str, slug: str | None, credential: Any, *, principal: Principal
    ) -> AssignVerdict:
        if self.refuse is not None:
            raise self.refuse
        self.calls.append(("save", connector, key, slug, credential is not None, principal))
        return self.verdict


def _no_control(workspace: object, limiter: object) -> Any:  # pragma: no cover  # never asked here
    raise AssertionError


class World:
    def __init__(self, found: UnownedItems | None = None, *, who: Principal = OWNER) -> None:
        self.found = found or UnownedItems(checked=True, groups=(UnownedGroup("hcfake", (LOST,)),))
        self.control = Control()
        self.broken = False

        async def unowned() -> UnownedItems:
            if self.broken:
                raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
            return self.found

        async def control() -> Any:
            return self.control

        desk = ConnectionsDesk(
            {},
            _no_control,
            lambda: NOW,
            assignments=AssignmentsDesk(unowned, control, {"hcfake": "Fake"}),
        )

        async def acting() -> Principal:
            return who

        self.client = TestClient(
            create_app(SamplePortfolio(NOW), connections=desk, owner=as_owner if who == OWNER else acting),
            base_url="http://127.0.0.1",
        )


def test_the_items_with_no_project_are_listed_with_the_projects_to_choose_from() -> None:
    page = World().client.get("/api/assignments").json()
    assert page["available"] is True
    assert page["checked"] is True
    assert page["count"] == 1
    assert page["groups"] == [
        {
            "connector": "hcfake",
            "display_name": "Fake",
            "items": [{"key": "k-lost", "name": "Mystery job", "slug": "mystery", "status": "down"}],
        }
    ]
    assert page["projects"]
    assert set(page["projects"][0]) == {"slug", "name"}


def test_nothing_read_yet_says_not_checked() -> None:
    page = World(UnownedItems(checked=False)).client.get("/api/assignments").json()
    assert (page["checked"], page["count"], page["groups"]) == (False, 0, [])


def test_without_a_database_the_list_is_not_available() -> None:
    client = TestClient(create_app(SamplePortfolio(NOW)), base_url="http://127.0.0.1")
    assert client.get("/api/assignments").json() == {
        "available": False,
        "checked": False,
        "count": 0,
        "groups": [],
        "projects": [],
    }
    refused = client.post("/api/assignments", json={"connector": "hcfake", "key": "k"}, headers=OURS)
    assert (refused.status_code, refused.json()) == (503, {"detail": "assign.not_available"})


def test_a_choice_is_signed_then_saved_and_the_new_list_comes_back() -> None:
    world = World()
    choice = {"connector": "hcfake", "key": "k-lost", "project": "acme"}
    options = world.client.post("/api/assignments/options", json=choice, headers=OURS)
    assert options.json() == {"options": {"challenge": "c"}}
    saved = world.client.post("/api/assignments", json=choice | {"credential": {"id": "x"}}, headers=OURS)
    assert saved.status_code == 200
    assert saved.json()["count"] == 1
    cleared = world.client.post(
        "/api/assignments", json={"connector": "hcfake", "key": "k-lost"}, headers=OURS
    )
    assert cleared.status_code == 200
    assert [c[:5] for c in world.control.calls] == [
        ("options", "hcfake", "k-lost", "acme", False),
        ("save", "hcfake", "k-lost", "acme", True),
        ("save", "hcfake", "k-lost", None, False),
    ]
    assert all(c[5] == OWNER for c in world.control.calls)


@pytest.mark.parametrize(
    ("verdict", "status"),
    [
        (AssignVerdict.NEEDS_PASSKEY, 409),
        (AssignVerdict.PASSKEY_FAILED, 409),
        (AssignVerdict.NOT_ALLOWED, 403),
        (AssignVerdict.UNKNOWN_ITEM, 404),
        (AssignVerdict.UNKNOWN_PROJECT, 404),
        (AssignVerdict.BAD_ITEM, 422),
    ],
)
def test_a_refused_choice_says_why(verdict: AssignVerdict, status: int) -> None:
    world = World()
    world.control.verdict = verdict
    refused = world.client.post(
        "/api/assignments", json={"connector": "hcfake", "key": "k-lost"}, headers=OURS
    )
    assert (refused.status_code, refused.json()) == (status, {"detail": verdict.value})


@pytest.mark.parametrize(
    ("code", "status"),
    [("assign.not_allowed", 403), ("assign.unknown_item", 404), ("passkey.no_passkey", 409)],
)
def test_options_refused_by_the_policy_say_why(code: str, status: int) -> None:
    world = World()
    world.control.refuse = PasskeyError(code)
    refused = world.client.post(
        "/api/assignments/options", json={"connector": "hcfake", "key": "k"}, headers=OURS
    )
    assert (refused.status_code, refused.json()) == (status, {"detail": code})


@pytest.mark.parametrize(
    "bad",
    [
        {"connector": "Bad Connector", "key": "k"},
        {"connector": "hcfake", "key": "has space"},
        {"connector": "hcfake", "key": "k", "project": "Not A Slug"},
    ],
)
def test_a_choice_that_is_not_one_never_reaches_the_policy(bad: dict[str, str]) -> None:
    world = World()
    assert world.client.post("/api/assignments", json=bad, headers=OURS).status_code == 422
    assert world.control.calls == []


def test_a_database_that_does_not_answer_is_said_plainly() -> None:
    world = World()
    world.broken = True
    answer = world.client.get("/api/assignments")
    assert (answer.status_code, answer.json()) == (503, {"detail": "assign.store_unavailable"})


def test_a_choice_from_another_site_is_refused() -> None:
    world = World()
    refused = world.client.post("/api/assignments", json={"connector": "hcfake", "key": "k"})
    assert refused.status_code == 403
    assert world.control.calls == []


@pytest.mark.parametrize("who", [ADMIN, MEMBER, WORKSPACE_ONLY])
def test_only_someone_who_may_edit_the_tenants_settings_sees_or_chooses(
    who: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Check names can reveal other workspaces' products to a person invited to one workspace only.
    monkeypatch.setattr(assignments, "current", lambda: who)  # a signed-in person, on a page read too
    world = World(who=who)
    listed = world.client.get("/api/assignments")
    assert (listed.status_code, listed.json()) == (403, {"detail": "assign.not_allowed"})
    choice = {"connector": "hcfake", "key": "k-lost", "project": "acme"}
    options = world.client.post("/api/assignments/options", json=choice, headers=OURS)
    assert (options.status_code, options.json()) == (403, {"detail": "assign.not_allowed"})
    assert "Mystery" not in listed.text
    assert world.control.calls == []


def test_the_owner_signed_in_sees_the_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(assignments, "current", lambda: OWNER)
    assert World().client.get("/api/assignments").json()["count"] == 1
