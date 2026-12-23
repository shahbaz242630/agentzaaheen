"""A project's "Board approvals" switch on the dashboard (ADR-051 slice 1): behind the workspace door, POSTs.

A stand-in for the switch's rules: no database. The rules themselves are held by
``tests/integration/test_board_approvals.py``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal, Role
from agentzaaheen.core.policy.board_approvals import BoardVerdict, BoardView
from agentzaaheen.core.store import StoreError, StoreErrorCode
from agentzaaheen.core.store.board_settings import BoardSettings, BoardWeek

NOW = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
OWNER = Principal(role=Role.OWNER, user_id=UUID("55555555-6666-4777-8888-999999999999"))
BASE = "/api/workspaces/eva/board-approvals"


class FakeBoard:
    def __init__(self) -> None:
        self.settings = BoardSettings(on=False, daily_cap=25)
        self.calls: list[tuple[str, Any]] = []
        self.verdict = BoardVerdict.SAVED
        self.fail: Exception | None = None

    async def read(self, workspace_id: UUID, principal: Principal) -> BoardView:
        self.calls.append(("read", principal.role))
        if self.fail is not None:
            raise self.fail
        return BoardView(
            settings=self.settings, accepted_today=2, claude_key=True, may_switch_on=True,
            may_switch_off=True, may_raise_cap=True, may_lower_cap=True, may_put_kind_back=False,
            may_take_kind_off=True,
            week_since=NOW - timedelta(days=7), week=BoardWeek(9, 1, 3, 4),
        )  # fmt: skip

    async def options(
        self,
        workspace_id: UUID,
        *,
        on: bool | None,
        daily_cap: int | None,
        kinds: Mapping[str, bool] | None,
    ) -> dict[str, object]:
        self.calls.append(("options", (on, daily_cap, kinds)))
        if daily_cap is not None and daily_cap > 200:
            raise PasskeyError(BoardVerdict.BAD_CAP.value)
        return {"challenge": "c"}

    async def change(  # the protocol's own shape
        self,
        workspace_id: UUID,
        *,
        on: bool | None,
        daily_cap: int | None,
        kinds: Mapping[str, bool] | None,
        credential: dict[str, object] | None,
        principal: Principal,
    ) -> BoardVerdict:
        self.calls.append(("change", (on, daily_cap, kinds, credential)))
        if self.verdict is BoardVerdict.SAVED:
            self.settings = BoardSettings(
                on=self.settings.on if on is None else on,
                daily_cap=daily_cap or self.settings.daily_cap,
                kinds_off=tuple(k for k, may in (kinds or {}).items() if not may),
            )
        return self.verdict


def client(board: FakeBoard | None) -> TestClient:
    async def owner() -> Principal:
        return OWNER

    app = create_app(SamplePortfolio(NOW), board_approvals=board, owner=owner)
    return TestClient(app, base_url="http://127.0.0.1")


def post(c: TestClient, path: str, body: object | None = None) -> httpx.Response:
    response: httpx.Response = c.post(path, json=body or {}, headers=OURS)
    return response


def test_reading_shows_the_switch_and_this_weeks_measure() -> None:
    page = post(client(FakeBoard()), f"{BASE}/read").json()
    assert (page["on"], page["daily_cap"], page["accepted_today"], page["claude_key"]) == (False, 25, 2, True)
    week = page["week"]
    counts = (week["by_board"], week["by_people"], week["waiting"], week["email_replies_by_people"])
    assert counts == (9, 1, 3, 4)
    assert week["share_without_person"] == 0.9


def test_switching_on_takes_options_then_a_signed_change() -> None:
    board = FakeBoard()
    c = client(board)
    assert post(c, f"{BASE}/options", {"on": True}).json() == {"options": {"challenge": "c"}}
    assert ("options", (True, None, None)) in board.calls  # what is left out, the rules take as kept
    page = post(c, BASE, {"on": True, "credential": {"id": "x"}}).json()
    assert page["on"] is True
    assert ("change", (True, None, None, {"id": "x"})) in board.calls


def test_a_refusal_is_a_409_with_its_code() -> None:
    board = FakeBoard()
    for verdict in (BoardVerdict.NEEDS_PASSKEY, BoardVerdict.NO_CLAUDE_KEY, BoardVerdict.NOT_ALLOWED):
        board.verdict = verdict
        answer = post(client(board), BASE, {"on": True})
        assert (answer.status_code, answer.json()["detail"]) == (409, verdict.value)
    board.verdict = BoardVerdict.UNCHANGED
    assert post(client(board), BASE, {"on": False}).status_code == 200
    bad = post(client(board), f"{BASE}/options", {"on": True, "daily_cap": 500})
    assert (bad.status_code, bad.json()["detail"]) == (409, "board.bad_cap")


def test_a_kind_is_taken_off_alone_and_the_page_lists_every_kind_of_the_codes_list() -> None:
    board = FakeBoard()
    page = post(client(board), f"{BASE}/read").json()
    assert page["kinds"] == [{"kind": "chain_result", "on": True}, {"kind": "agent_result", "on": True}]
    rights = ("may_raise_cap", "may_lower_cap", "may_put_kind_back", "may_take_kind_off")
    assert [page[r] for r in rights] == [True, True, False, True]
    page = post(client(board), BASE, {"kinds": {"chain_result": False}}).json()
    assert page["kinds"] == [{"kind": "chain_result", "on": False}, {"kind": "agent_result", "on": True}]
    assert ("change", (None, None, {"chain_result": False}, None)) in board.calls
    board.verdict = BoardVerdict.UNKNOWN_KIND
    answer = post(client(board), BASE, {"kinds": {"email_thread": True}})
    assert (answer.status_code, answer.json()["detail"]) == (409, "board.unknown_kind")
    many = {f"k{n}": True for n in range(21)}
    assert post(client(board), BASE, {"kinds": many}).status_code == 422
    assert post(client(board), BASE, {"kinds_off": []}).status_code == 422  # never the list itself


def test_without_the_switches_or_the_database_it_says_so() -> None:
    assert post(client(None), f"{BASE}/read").json()["detail"] == "board.read_only"
    board = FakeBoard()
    board.fail = StoreError(StoreErrorCode.UNAVAILABLE, "down")
    answer = post(client(board), f"{BASE}/read")
    assert (answer.status_code, answer.json()["detail"]) == (503, "board.store_unavailable")
