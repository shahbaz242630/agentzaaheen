"""The morning email report on the board's page: counts for everyone, the waiting emails for approvers.

The GET (any person in the workspace) gives the report's counts only and says the rest was left
out; ``POST .../board/email-reports/read`` gives the reports in full to owners and admins only, and
only from our own page. Every address is example.com and made up here.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.api.board import _out
from agentzaaheen.core.api.email_report import DETAIL_MARK, HIDDEN_NOTE
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.store import (
    EMAIL_REPORT,
    BoardChannel,
    BoardKind,
    BoardMessage,
    StoreError,
    StoreErrorCode,
)
from tests.fixtures.principals import ADMIN, MEMBER, OWNER, VIEWER
from tests.unit.test_board_messages import FakeBoard, message

NOW = datetime(2026, 12, 8, 1, 0, tzinfo=UTC)
CUSTOMER = "customer@example.com"
COUNTS = "Email report, Tue 8 Dec, for Eva.\n\n1 waiting for a person."
BODY = f'{COUNTS}\n\n{DETAIL_MARK}\nGmail:\n- L4 · 7 Dec 09:00 · {CUSTOMER} · "Refund please"'
READ = "/api/workspaces/eva/board/email-reports/read"
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}


def report(body: str = BODY) -> BoardMessage:
    return BoardMessage(
        id=uuid4(), tenant_id=uuid4(), project_id=uuid4(), author=EMAIL_REPORT, kind=BoardKind.DISCUSSION,
        body=body, posted_at=NOW, channel=BoardChannel.TEAM_CUSTOMERS, customer_side=True,
    )  # fmt: skip


def client(board: FakeBoard, person: Principal | None = OWNER) -> TestClient:
    async def acting() -> Principal | None:
        return person

    app = create_app(SamplePortfolio(NOW), board=board, owner=acting)
    return TestClient(app, base_url="http://127.0.0.1")


def test_the_report_is_named_and_everyone_gets_only_its_counts() -> None:
    shown = _out(report())
    assert (shown.author, shown.detail_hidden) == ("email-report", True)
    assert shown.body == f"{COUNTS}\n\n{HIDDEN_NOTE}"
    assert not _out(message("a note")).detail_hidden
    rows = (
        client(FakeBoard([report(), message("a note")])).get("/api/workspaces/eva/board").json()["messages"]
    )
    assert [(r["author"], r["detail_hidden"]) for r in rows] == [("email-report", True), ("agent", False)]
    assert CUSTOMER not in str(rows)
    calm = _out(report(COUNTS))  # nothing waits: nothing to hide
    assert (calm.body, calm.detail_hidden) == (COUNTS, False)


@pytest.mark.parametrize("person", [OWNER, ADMIN])
def test_owners_and_admins_read_the_waiting_emails(person: Principal) -> None:
    got = client(FakeBoard([report(), message("a note")]), person).post(READ, json={}, headers=OURS)
    assert got.status_code == 200
    [row] = got.json()["messages"]  # only the reports
    assert (row["author"], row["detail_hidden"], row["body"]) == ("email-report", False, BODY)


@pytest.mark.parametrize("person", [MEMBER, VIEWER, None])
def test_nobody_else_reads_them(person: Principal | None) -> None:
    got = client(FakeBoard([report()]), person).post(READ, json={}, headers=OURS)
    assert got.status_code in {401, 403}
    assert CUSTOMER not in got.text


def test_only_from_our_own_page_and_a_store_that_does_not_answer_says_so() -> None:
    assert client(FakeBoard([report()])).post(READ, json={}).status_code == 403  # another site's page
    down = FakeBoard(StoreError(StoreErrorCode.UNAVAILABLE, "down"))
    got = client(down).post(READ, json={}, headers=OURS)
    assert (got.status_code, got.json()["detail"]) == (503, "board.store_unavailable")


def test_the_email_tab_reads_the_reports_alone_counts_only_for_everyone() -> None:
    board = FakeBoard([message("a note"), report()])
    rows = client(board, VIEWER).get("/api/workspaces/eva/board/email-reports").json()["messages"]
    assert [(r["author"], r["detail_hidden"]) for r in rows] == [("email-report", True)]
    assert CUSTOMER not in str(rows)
