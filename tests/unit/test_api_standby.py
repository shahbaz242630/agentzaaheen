"""The standby routes (ADR-047 slice 1): whether this copy is in standby, and going live with a passkey.

The rules are ``core.policy.standby``'s (on a real database in ``tests/integration/test_standby.py``);
here only what each route answers, and that a copy with no standby part is simply live.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.api.standby import StandbyStatus
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal, Role, StandbyVerdict
from agentzaaheen.core.store import StoreError, StoreErrorCode
from tests.fixtures.principals import as_owner

NOW = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1"}


class FakeStandby:
    def __init__(self, *, down: bool = False) -> None:
        self.on = True
        self.down = down
        self.seen: list[Principal | None] = []

    async def status(self, principal: Principal | None) -> StandbyStatus:
        self.seen.append(principal)
        if self.down:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        owner = principal is None or principal.role is Role.OWNER
        return StandbyStatus(standby=self.on, may_go_live=self.on and owner)

    async def options(self, *, principal: Principal) -> dict[str, Any]:
        if not self.on:
            raise PasskeyError(StandbyVerdict.ALREADY_LIVE.value)
        return {"challenge": "live", "by": str(principal.role)}

    async def go_live(self, credential: dict[str, Any] | None, *, principal: Principal) -> StandbyVerdict:
        if credential is None:
            return StandbyVerdict.NEEDS_PASSKEY
        if credential.get("id") != "good" or principal.role is not Role.OWNER:
            return StandbyVerdict.PASSKEY_FAILED
        self.on = False
        return StandbyVerdict.LIVE


def client_for(standby: FakeStandby | None) -> TestClient:
    app = create_app(SamplePortfolio(NOW), owner=as_owner, standby=standby)
    return TestClient(app, base_url="http://127.0.0.1")


def test_a_copy_without_standby_is_live_and_cannot_go_live_again() -> None:
    client = client_for(None)
    assert client.get("/api/standby").json() == {"standby": False, "may_go_live": False}
    asked = client.post("/api/standby/options", json={}, headers=OURS)
    assert (asked.status_code, asked.json()["detail"]) == (409, "standby.already_live")
    live = client.post("/api/standby/live", json={}, headers=OURS)
    assert (live.status_code, live.json()["detail"]) == (409, "standby.already_live")


def test_the_owner_goes_live_with_a_signed_answer_and_the_page_hears_it_at_once() -> None:
    fake = FakeStandby()
    client = client_for(fake)
    assert client.get("/api/standby").json() == {"standby": True, "may_go_live": True}
    assert fake.seen == [None]  # a read does not ask who is looking here (no sign-in): the try does
    asked = client.post("/api/standby/live", json={}, headers=OURS)
    assert (asked.status_code, asked.json()["detail"]) == (409, "standby.needs_passkey")
    options = client.post("/api/standby/options", json={}, headers=OURS)
    assert options.json() == {"options": {"challenge": "live", "by": "owner"}}
    failed = client.post("/api/standby/live", json={"credential": {"id": "bad"}}, headers=OURS)
    assert (failed.status_code, failed.json()["detail"]) == (409, "standby.passkey_failed")
    live = client.post("/api/standby/live", json={"credential": {"id": "good"}}, headers=OURS)
    assert live.json() == {"standby": False, "may_go_live": False}
    again = client.post("/api/standby/options", json={}, headers=OURS)
    assert (again.status_code, again.json()["detail"]) == (409, "standby.already_live")


def test_going_live_is_for_our_own_page_only() -> None:
    client = client_for(FakeStandby())
    assert client.post("/api/standby/live", json={"credential": {"id": "good"}}).status_code == 403
    assert client.post("/api/standby/options", json={}).status_code == 403


def test_a_database_that_does_not_answer_is_said() -> None:
    client = client_for(FakeStandby(down=True))
    read = client.get("/api/standby")
    assert (read.status_code, read.json()["detail"]) == (503, "standby.store_unavailable")
