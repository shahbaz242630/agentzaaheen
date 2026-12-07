"""A project's email triage lists on the dashboard (ADR-045 E3): behind the workspace door, every call a POST.

A stand-in for the lists' rules: no database. The rules themselves are held by
``tests/unit/test_policy_email_settings.py``. Every address is made up (example.com).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal, Role
from agentzaaheen.core.policy.email_settings import ChangeVerdict, SettingsVerdict, SettingsView
from agentzaaheen.core.sdk.email_triage import ROUTINE_CHOICES, ListsProblem, TriageSettings
from agentzaaheen.core.store import StoreError, StoreErrorCode

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
OWNER = Principal(role=Role.OWNER, user_id=UUID("55555555-6666-4777-8888-999999999999"))
VIEWER = Principal(role=Role.VIEWER, user_id=UUID("55555555-6666-4777-8888-999999999998"))
BASE = "/api/workspaces/eva/email-settings"


class FakeSettings:
    def __init__(self) -> None:
        self.lists = TriageSettings(vip_senders=frozenset({"vip@example.com"}))
        self.calls: list[tuple[str, Any]] = []
        self.verdict: ChangeVerdict = SettingsVerdict.SAVED
        self.fail: Exception | None = None

    async def read(self, workspace_id: UUID, principal: Principal) -> SettingsView:
        self.calls.append(("read", principal.role))
        if self.fail is not None:
            raise self.fail
        may = principal.role is not Role.VIEWER
        return SettingsView(may_read=may, may_change=may, lists=self.lists, changed_at=NOW)

    async def options(self, workspace_id: UUID, wanted: TriageSettings) -> dict[str, object]:
        self.calls.append(("options", wanted))
        if wanted.routine_categories - set(ROUTINE_CHOICES):
            raise PasskeyError(ListsProblem.BAD_CATEGORY.value)
        return {"challenge": "c"}

    async def change(
        self,
        workspace_id: UUID,
        wanted: TriageSettings,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> ChangeVerdict:
        self.calls.append(("change", (wanted, credential)))
        if self.verdict is SettingsVerdict.SAVED:
            self.lists = wanted
        return self.verdict


def client(settings: FakeSettings | None, who: Principal = OWNER) -> TestClient:
    async def owner() -> Principal:
        return who

    app = create_app(SamplePortfolio(NOW), email_settings=settings, owner=owner)
    return TestClient(app, base_url="http://127.0.0.1")


def post(c: TestClient, path: str, body: object | None = None) -> httpx.Response:
    response: httpx.Response = c.post(path, json=body or {}, headers=OURS)
    return response


def test_a_member_or_above_reads_the_lists_and_the_choices() -> None:
    page = post(client(FakeSettings()), f"{BASE}/read").json()
    assert (page["may_read"], page["may_change"]) == (True, True)
    assert page["vip_senders"] == ["vip@example.com"]
    assert page["languages"] == ["en"]
    assert page["routine_choices"] == list(ROUTINE_CHOICES)


def test_a_viewer_gets_no_lists() -> None:
    page = post(client(FakeSettings(), VIEWER), f"{BASE}/read").json()
    assert (page["may_read"], page["vip_senders"], page["languages"]) == (False, [], [])


def test_a_change_is_cleaned_and_answers_the_new_lists() -> None:
    fake = FakeSettings()
    body = {"vip_senders": [" New@Example.com "], "routine_categories": ["thanks"], "languages": ["EN"]}
    page = post(client(fake), BASE, body).json()
    assert page["vip_senders"] == ["new@example.com"]
    assert page["routine_categories"] == ["thanks"]
    (_, (wanted, credential)) = fake.calls[0]
    assert (wanted.languages, credential) == (frozenset({"en"}), None)


def test_a_change_that_needs_a_passkey_says_so_and_options_follow() -> None:
    fake = FakeSettings()
    fake.verdict = SettingsVerdict.NEEDS_PASSKEY
    c = client(fake)
    refused = post(c, BASE, {"routine_categories": ["how_to"], "languages": ["en"]})
    assert (refused.status_code, refused.json()["detail"]) == (409, "email_settings.needs_passkey")
    options = post(c, f"{BASE}/options", {"routine_categories": ["how_to"], "languages": ["en"]})
    assert options.json() == {"options": {"challenge": "c"}}
    fake.verdict = SettingsVerdict.SAVED
    signed = post(c, BASE, {"routine_categories": ["how_to"], "languages": ["en"], "credential": {"id": "s"}})
    assert signed.status_code == 200
    assert fake.calls[-2][1][1] == {"id": "s"}


def test_unchanged_lists_are_fine_and_a_bad_list_is_a_409() -> None:
    fake = FakeSettings()
    fake.verdict = SettingsVerdict.UNCHANGED
    assert post(client(fake), BASE, {"languages": ["en"]}).status_code == 200
    fake.verdict = ListsProblem.BAD_ADDRESS
    bad = post(client(fake), BASE, {"vip_senders": ["nope"], "languages": ["en"]})
    assert (bad.status_code, bad.json()["detail"]) == (409, "email_settings.bad_address")
    options = post(client(fake), f"{BASE}/options", {"routine_categories": ["money"], "languages": ["en"]})
    assert (options.status_code, options.json()["detail"]) == (409, "email_settings.bad_category")


def test_too_many_values_never_reach_the_rules() -> None:
    fake = FakeSettings()
    many = {"vip_senders": [f"p{i}@example.com" for i in range(201)], "languages": ["en"]}
    assert post(client(fake), BASE, many).status_code == 422
    assert fake.calls == []


def test_without_the_laptop_database_or_with_it_down_the_page_says_so() -> None:
    off = post(client(None), f"{BASE}/read")
    assert (off.status_code, off.json()["detail"]) == (503, "email_settings.read_only")
    fake = FakeSettings()
    fake.fail = StoreError(StoreErrorCode.UNAVAILABLE, "down")
    down = post(client(fake), f"{BASE}/read")
    assert (down.status_code, down.json()["detail"]) == (503, "email_settings.store_unavailable")


def test_a_foreign_page_cannot_change_the_lists() -> None:
    fake = FakeSettings()
    response = client(fake).post(BASE, json={"languages": ["en"]}, headers={"Origin": "https://evil.example"})
    assert response.status_code in {403, 400}
    assert fake.calls == []


def test_an_unknown_project_is_refused_at_the_door() -> None:
    fake = FakeSettings()
    assert post(client(fake), "/api/workspaces/nobody/email-settings/read").status_code == 404
    assert fake.calls == []
