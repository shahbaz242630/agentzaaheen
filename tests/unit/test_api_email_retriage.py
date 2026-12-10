"""Another look at emails the model never classified, on the dashboard (0056): behind the door, POSTs.

A stand-in for the asks' rules: no database. The rules themselves are held by
``tests/integration/test_email_retriage.py``. The wrappers that open the laptop database are here too.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any, ClassVar
from uuid import UUID, uuid4

import httpx
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.policy import Principal, Role
from agentzaaheen.core.policy.email_retriage import RetriageAsk, RetriageVerdict, RetriageView
from agentzaaheen.core.store import Database, StoreError, StoreErrorCode
from tools import dashboard_email as module
from tools import email_retriage as cli
from tools.dashboard_email import LaptopEmailRetriage

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
OWNER = Principal(role=Role.OWNER, user_id=UUID("55555555-6666-4777-8888-999999999999"))
BASE = "/api/workspaces/eva/email-retriage"


class FakeRetriage:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Role]] = []
        self.verdict = RetriageVerdict.ASKED
        self.fail: Exception | None = None

    async def view(self, workspace_id: UUID, principal: Principal) -> RetriageView:
        self.calls.append(("view", principal.role))
        if self.fail is not None:
            raise self.fail
        return RetriageView(may_read=True, may_ask=True, unread=4, asked=1)

    async def ask(self, workspace_id: UUID, principal: Principal) -> RetriageAsk:
        self.calls.append(("ask", principal.role))
        view = RetriageView(may_read=True, may_ask=True, unread=0, asked=5)
        return RetriageAsk(self.verdict, 4 if self.verdict is RetriageVerdict.ASKED else 0, view)


def client(retriage: FakeRetriage | None) -> TestClient:
    async def owner() -> Principal:
        return OWNER

    app = create_app(SamplePortfolio(NOW), email_retriage=retriage, owner=owner)
    return TestClient(app, base_url="http://127.0.0.1")


def post(c: TestClient, path: str) -> httpx.Response:
    response: httpx.Response = c.post(path, json={}, headers=OURS)
    return response


def test_the_counts_and_an_ask_with_how_many_it_marked() -> None:
    fake = FakeRetriage()
    c = client(fake)
    shown = {"may_read": True, "may_ask": True, "unread": 4, "asked": 1, "marked": 0}
    assert post(c, f"{BASE}/read").json() == shown
    assert post(c, BASE).json() == {**shown, "unread": 0, "asked": 5, "marked": 4}
    fake.verdict = RetriageVerdict.NOTHING
    assert post(c, BASE).json()["marked"] == 0
    assert fake.calls == [("view", Role.OWNER), ("ask", Role.OWNER), ("ask", Role.OWNER)]


def test_a_refused_ask_is_a_409_with_its_code() -> None:
    fake = FakeRetriage()
    fake.verdict = RetriageVerdict.NOT_ALLOWED
    refused = post(client(fake), BASE)
    assert (refused.status_code, refused.json()["detail"]) == (409, "email_retriage.not_allowed")


def test_no_database_and_a_database_that_does_not_answer_are_503s() -> None:
    off = post(client(None), f"{BASE}/read")
    assert (off.status_code, off.json()["detail"]) == (503, "email_retriage.read_only")
    fake = FakeRetriage()
    fake.fail = StoreError(StoreErrorCode.UNAVAILABLE, "down")
    down = post(client(fake), f"{BASE}/read")
    assert (down.status_code, down.json()["detail"]) == (503, "email_retriage.store_unavailable")


def test_the_routes_stay_behind_the_workspace_door() -> None:
    assert post(client(FakeRetriage()), "/api/workspaces/nobody/email-retriage/read").status_code == 404
    foreign = client(FakeRetriage()).post(f"{BASE}/read", json={})  # no request header
    assert foreign.status_code == 403


# ---- the laptop's wrapper -------------------------------------------------------------------------------


class _Control:
    made: ClassVar[list[tuple[object, UUID]]] = []

    def __init__(self, db: object, tenant: UUID, *, clock: object) -> None:
        _Control.made.append((db, tenant))

    async def view(self, workspace_id: UUID, principal: Principal) -> RetriageView:
        return RetriageView(may_read=True, may_ask=False, unread=2)

    async def ask(self, workspace_id: UUID, principal: Principal) -> RetriageAsk:
        return RetriageAsk(RetriageVerdict.NOTHING, 0, RetriageView(may_read=True, may_ask=True))


def test_the_laptop_wrapper_opens_the_database_once_and_hands_each_call_on(monkeypatch: Any) -> None:
    monkeypatch.setattr(module, "RetriageControl", _Control)
    _Control.made = []
    db, tenant = object(), uuid4()

    async def database() -> Database:
        return db  # type: ignore[return-value]

    wrapper = LaptopEmailRetriage(database, tenant, clock=lambda: NOW)
    seen = asyncio.run(wrapper.view(uuid4(), OWNER))
    done = asyncio.run(wrapper.ask(uuid4(), OWNER))
    assert (seen.unread, done.verdict) == (2, RetriageVerdict.NOTHING)
    assert _Control.made == [(db, tenant)]


# ---- the terminal command (its database part is held by the integration test) ---------------------------


def test_the_command_says_why_when_it_cannot_start(capsys: Any) -> None:
    async def nothing() -> None:
        return None

    assert cli.main(["--workspace", "shop"], prepare=nothing) == 1
    assert "laptop database is not running" in capsys.readouterr().out
    assert cli.main(["--workspace", "shop", "--from-credentials"], environ={}) == 1
    assert "no credentials from systemd" in capsys.readouterr().out


def test_the_command_reads_the_servers_password_and_reports_a_database_failure(
    capsys: Any, tmp_path: Any
) -> None:
    folder = tmp_path / "creds"
    folder.mkdir()
    env = {"CREDENTIALS_DIRECTORY": str(folder)}
    assert cli.main(["--workspace", "shop", "--from-credentials"], environ=env) == 1
    assert "postgres_password is missing" in capsys.readouterr().out
    (folder / "postgres_password").write_text("pw", encoding="utf-8")
    seen: list[str] = []

    async def set_up(admin: str) -> Any:
        seen.append(admin)
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    assert cli.main(["--workspace", "shop", "--from-credentials", "--ask"], environ=env, set_up=set_up) == 1
    assert "could not be used (store.unavailable); nothing was asked" in capsys.readouterr().out
    assert seen
    assert seen[0].startswith("postgresql://postgres:pw@")
