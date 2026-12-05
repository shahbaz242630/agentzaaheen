"""The settings routes: read freely, change after Windows Hello, same-origin only (white label A3)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import (
    DEFAULT_SETTINGS,
    SavedSettings,
    SettingsVerdict,
    TenantSettings,
    settings_problem,
)
from agentzaaheen.core.policy.tenant_settings import cleaned
from agentzaaheen.core.store import StoreError, StoreErrorCode

NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
SIGNED = {"id": "cred", "response": {"signature": "sig"}}
WANTED = {
    "time_zone": "Europe/London",
    "briefing_gather_time": "06:00",
    "briefing_send_time": "08:30",
    "weekly_meeting_day": "friday",
    "owner_display_name": "Founder",
    "product_name": "Acme Ops",
}
DEFAULTS = {
    "time_zone": "Asia/Dubai",
    "briefing_gather_time": "05:00",
    "briefing_send_time": "07:00",
    "weekly_meeting_day": "monday",
    "owner_display_name": "Chairman",
    "product_name": "Agent Zaaheen",
}


class FakeSettings:
    """Saves like the real one: only good values, and only with a signature."""

    def __init__(self) -> None:
        self.saved: SavedSettings = SavedSettings(DEFAULT_SETTINGS, None)
        self.broken = False
        self.asked: list[TenantSettings] = []

    async def read(self) -> SavedSettings:
        if self.broken:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return self.saved

    async def options(self, wanted: TenantSettings) -> dict[str, Any]:
        problem = settings_problem(cleaned(wanted))
        if problem is not None:
            raise PasskeyError(problem.value)
        self.asked.append(wanted)
        return {"challenge": "c"}

    async def save(self, wanted: TenantSettings, credential: dict[str, Any] | None) -> SettingsVerdict:
        problem = settings_problem(cleaned(wanted))
        if problem is not None:
            return problem
        if credential is None:
            return SettingsVerdict.NEEDS_PASSKEY
        self.saved = SavedSettings(cleaned(wanted), NOW)
        return SettingsVerdict.SAVED


def client(settings: FakeSettings | None) -> TestClient:
    return TestClient(create_app(SamplePortfolio(NOW), settings=settings), base_url="http://127.0.0.1")


def post(c: TestClient, path: str, body: object) -> httpx.Response:
    response: httpx.Response = c.post(path, json=body, headers=OURS)
    return response


def test_the_defaults_are_shown_until_something_is_saved() -> None:
    assert client(FakeSettings()).get("/api/settings").json() == {
        **DEFAULTS,
        "switches": True,
        "changed_at": None,
    }


def test_without_a_database_the_defaults_are_shown_read_only() -> None:
    c = client(None)
    assert c.get("/api/settings").json() == {**DEFAULTS, "switches": False, "changed_at": None}
    refused = post(c, "/api/settings", {**WANTED, "credential": SIGNED})
    assert (refused.status_code, refused.json()) == (503, {"detail": "settings.read_only"})
    options = post(c, "/api/settings/options", WANTED)
    assert (options.status_code, options.json()) == (503, {"detail": "settings.read_only"})


def test_changing_asks_windows_hello_for_the_exact_values_then_saves() -> None:
    fake = FakeSettings()
    c = client(fake)
    unsigned = post(c, "/api/settings", WANTED)
    assert (unsigned.status_code, unsigned.json()) == (409, {"detail": "settings.needs_passkey"})
    assert post(c, "/api/settings/options", WANTED).json() == {"options": {"challenge": "c"}}
    assert fake.asked == [TenantSettings(**WANTED)]
    done = post(c, "/api/settings", {**WANTED, "credential": SIGNED})
    assert done.status_code == 200
    assert done.json() == {**WANTED, "switches": True, "changed_at": "2026-12-05T09:00:00Z"}
    assert c.get("/api/settings").json()["owner_display_name"] == "Founder"


def test_a_bad_value_is_refused_with_its_own_reason() -> None:
    c = client(FakeSettings())
    for change, code in (
        ({"time_zone": "Mars/Olympus"}, "settings.bad_zone"),
        ({"briefing_send_time": "25:00"}, "settings.bad_time"),
        ({"briefing_gather_time": "09:00"}, "settings.bad_order"),
        ({"weekly_meeting_day": "funday"}, "settings.bad_day"),
        ({"product_name": ""}, "settings.bad_name"),
    ):
        for path in ("/api/settings", "/api/settings/options"):
            body = (
                {**WANTED, **change, "credential": SIGNED}
                if path == "/api/settings"
                else {**WANTED, **change}
            )
            answer = post(c, path, body)
            assert (answer.status_code, answer.json()) == (409, {"detail": code}), (path, change)


def test_a_missing_or_extra_field_is_refused_before_anything_is_saved() -> None:
    fake = FakeSettings()
    c = client(fake)
    missing = {k: v for k, v in WANTED.items() if k != "product_name"}
    assert post(c, "/api/settings", {**missing, "credential": SIGNED}).status_code == 422
    assert post(c, "/api/settings", {**WANTED, "extra": "x", "credential": SIGNED}).status_code == 422
    assert post(c, "/api/settings", {**WANTED, "product_name": "p" * 201}).status_code == 422
    assert fake.saved.changed_at is None


def test_a_page_from_elsewhere_is_refused() -> None:
    fake = FakeSettings()
    c = client(fake)
    no_header = c.post("/api/settings", json={**WANTED, "credential": SIGNED})
    assert no_header.status_code == 403
    elsewhere = c.post(
        "/api/settings",
        json={**WANTED, "credential": SIGNED},
        headers={**OURS, "Origin": "https://evil.example"},
    )
    assert elsewhere.status_code == 403
    assert fake.saved.changed_at is None


def test_a_database_that_does_not_answer_is_said_plainly() -> None:
    fake = FakeSettings()
    fake.broken = True
    response = client(fake).get("/api/settings")
    assert (response.status_code, response.json()) == (503, {"detail": "settings.store_unavailable"})
