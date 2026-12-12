"""Home's Action required: how many emails wait for a person in a workspace (V1 review, item 2).

A stand-in for the store: no database. The query itself is held by
``tests/integration/test_email_report.py``.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api import emails_waiting as module
from agentzaaheen.core.api.emails_waiting import (
    HOME_WAITING_WINDOW,
    UNAVAILABLE,
    EmailsWaitingDesk,
    EmailsWaitingOut,
)
from agentzaaheen.core.policy import Principal, Role
from agentzaaheen.core.store import Database, StoreError, StoreErrorCode

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
OWNER = Principal(role=Role.OWNER, user_id=UUID("55555555-6666-4777-8888-999999999999"))
PATH = "/api/workspaces/eva/emails-waiting"


class FakeWaiting:
    def __init__(self, fail: Exception | None = None) -> None:
        self.fail = fail
        self.asked: list[UUID] = []

    async def count(self, workspace_id: UUID) -> EmailsWaitingOut:
        self.asked.append(workspace_id)
        if self.fail is not None:
            raise self.fail
        return EmailsWaitingOut(waiting=3, severe=1)


def client(waiting: FakeWaiting | None) -> TestClient:
    async def owner() -> Principal:
        return OWNER

    app = create_app(SamplePortfolio(NOW), emails_waiting=waiting, owner=owner)
    return TestClient(app, base_url="http://127.0.0.1")


def test_the_counts_are_read_for_the_workspace_behind_the_door() -> None:
    fake = FakeWaiting()
    answer = client(fake).get(PATH)
    assert (answer.status_code, answer.json()) == (200, {"waiting": 3, "severe": 1})
    assert len(fake.asked) == 1
    assert client(fake).get("/api/workspaces/nobody-here/emails-waiting").status_code == 404


def test_without_an_email_store_there_are_no_emails_to_wait() -> None:
    assert client(None).get(PATH).json() == {"waiting": 0, "severe": 0}


def test_a_store_that_cannot_be_read_is_a_503_never_a_made_up_number(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeWaiting(StoreError(StoreErrorCode.UNAVAILABLE, "down"))
    answer = client(fake).get(PATH)
    assert (answer.status_code, answer.json()["detail"]) == (503, UNAVAILABLE)
    said = capsys.readouterr().err
    assert "emails_waiting_not_read" in said
    assert "Could not count the emails waiting for a person in the eva workspace" in said


class FakeRows:
    asked: ClassVar[list[tuple[str, datetime]]] = []
    waiting = 2

    def __init__(self, scope: Any) -> None:
        self.scope = scope

    async def waiting_for_a_person(self, *, since: datetime) -> int:
        FakeRows.asked.append(("waiting", since))
        return FakeRows.waiting

    async def severe_waiting(self, *, since: datetime) -> int:
        FakeRows.asked.append(("severe", since))
        return 1


class FakeDb:
    def __init__(self) -> None:
        self.scoped_with: list[tuple[UUID, UUID]] = []

    def scoped(self, tenant: UUID, workspace: UUID) -> str:
        self.scoped_with.append((tenant, workspace))
        return "scope"


def test_the_desk_counts_the_last_7_days_in_the_one_workspace(monkeypatch: Any) -> None:
    monkeypatch.setattr(module, "EmailReportRows", FakeRows)
    db = FakeDb()

    async def database() -> Database:
        return db  # type: ignore[return-value]

    tenant, workspace = uuid4(), uuid4()
    desk = EmailsWaitingDesk(database, tenant, clock=lambda: NOW)
    assert asyncio.run(desk.count(workspace)) == EmailsWaitingOut(waiting=2, severe=1)
    assert db.scoped_with == [(tenant, workspace)]
    floor = NOW - timedelta(days=7)  # widened from a day once emails can be marked dealt with (0058)
    assert floor == NOW - HOME_WAITING_WINDOW
    assert FakeRows.asked == [("waiting", floor), ("severe", floor)]
    FakeRows.asked.clear()
    FakeRows.waiting = 0  # nothing waits: no second read
    assert asyncio.run(desk.count(workspace)) == EmailsWaitingOut(waiting=0, severe=0)
    assert FakeRows.asked == [("waiting", floor)]
