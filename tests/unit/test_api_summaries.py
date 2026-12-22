"""The summary routes: the Board's lines, a workspace's days, the briefings, and "make now" (F17 slice 6).

Without a database every route says it is not connected; a saved summary that
no longer reads as one is shown as unreadable, never guessed; the workspace
comes from the address; "make now" answers only our own page.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextvars import copy_context
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.api.principal import act_as
from agentzaaheen.core.api.summaries import _briefing
from agentzaaheen.core.api.summary import briefing, summarise
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.store import BriefingRow, StoreError, StoreErrorCode, SummaryRow, WorkspaceRow
from tests.fixtures.principals import ADMIN, MEMBER, OWNER, VIEWER

NOW = datetime(2026, 10, 25, 3, 0, tzinfo=UTC)
DAY = date(2026, 10, 25)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
GOOD = summarise("zaaheen", "Zaaheen", None, day=DAY, made_at=NOW, window_start=NOW - timedelta(days=1))


class Backend:
    def __init__(self, *, down: bool = False) -> None:
        self.down = down
        self.asked: list[str] = []
        self.made = 0

    def _check(self) -> None:
        if self.down:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    async def newest(self) -> Mapping[str, SummaryRow]:
        self._check()
        return {
            "zaaheen": SummaryRow(DAY, NOW, GOOD.model_dump(mode="json")),
            "eva": SummaryRow(DAY, NOW, {"version": 99}),
        }

    async def recent(self, workspace: WorkspaceRow) -> Sequence[SummaryRow]:
        self._check()
        self.asked.append(workspace.slug)
        return [
            SummaryRow(DAY, NOW, GOOD.model_dump(mode="json")),
            SummaryRow(DAY - timedelta(days=1), NOW, {}),
        ]

    async def briefings(self) -> Sequence[BriefingRow]:
        self._check()
        return [
            BriefingRow(
                DAY, NOW, "Agent Zaaheen briefing", "1 project.\nDetails.", "not_sent", None, "net.timeout"
            )
        ]

    async def make_now(self) -> tuple[int, int]:
        self._check()
        self.made += 1
        return 5, 0

    async def today(self) -> date:
        self._check()
        return DAY

    async def days(self, workspace: WorkspaceRow) -> Sequence[date]:
        self._check()
        self.asked.append(workspace.slug)
        return [DAY, DAY - timedelta(days=2)]

    async def on_day(self, workspace: WorkspaceRow, day: date) -> SummaryRow | None:
        self._check()
        self.asked.append(workspace.slug)
        return SummaryRow(day, NOW, GOOD.model_dump(mode="json")) if day == DAY else None

    async def board_days(self) -> Sequence[date]:
        self._check()
        return [DAY, DAY - timedelta(days=5)]

    async def board_on(self, day: date) -> Mapping[str, SummaryRow]:
        self._check()
        return {"zaaheen": SummaryRow(day, NOW, GOOD.model_dump(mode="json"))} if day == DAY else {}

    async def briefing_days(self) -> Sequence[date]:
        self._check()
        return [DAY]

    async def briefing_on(self, day: date) -> BriefingRow | None:
        self._check()
        if day != DAY:
            return None
        return BriefingRow(DAY, NOW, "Agent Zaaheen briefing", "1 project.", "sent", NOW, None)


def client(backend: Backend | None) -> TestClient:
    return TestClient(create_app(SamplePortfolio(NOW), summaries=backend), base_url="http://127.0.0.1")


def test_without_a_database_every_route_says_not_connected() -> None:
    c = client(None)
    assert c.get("/api/summaries").json() == {"connected": False, "workspaces": {}}
    assert c.get("/api/workspaces/zaaheen/summaries").json() == {"connected": False, "days": []}
    assert c.get("/api/briefings").json() == {"connected": False, "briefings": []}
    off: dict[str, object] = {"connected": False, "today": None, "days": []}
    assert c.get("/api/summaries/days").json() == off
    assert c.get("/api/workspaces/zaaheen/summaries/days").json() == off
    assert c.get("/api/briefings/days").json() == off
    assert c.get("/api/summaries/day/2026-10-25").json() == {"connected": False, "workspaces": {}}
    assert c.get("/api/workspaces/zaaheen/summaries/day/2026-10-25").json() == {
        "connected": False, "day": "2026-10-25", "summary": None,
    }  # fmt: skip
    assert c.get("/api/briefings/day/2026-10-25").json() == {
        "connected": False, "day": "2026-10-25", "briefing": None,
    }  # fmt: skip
    made = c.post("/api/summaries/make", json={}, headers=OURS)
    assert (made.status_code, made.json()) == (503, {"detail": "summaries.not_connected"})


def test_the_board_gets_one_line_each_and_an_unreadable_one_says_so() -> None:
    found = client(Backend()).get("/api/summaries").json()
    assert found["connected"] is True
    assert found["workspaces"]["zaaheen"]["line"] == ("Nothing to report: no real source is connected yet.")
    assert found["workspaces"]["eva"] == {
        "day": "2026-10-25", "made_at": "2026-10-25T03:00:00Z", "health": "unknown", "line": None,
    }  # fmt: skip


def test_a_workspace_gets_its_days_from_the_address() -> None:
    backend = Backend()
    days = client(backend).get("/api/workspaces/eva/summaries").json()["days"]
    assert backend.asked == ["eva"]
    assert days[0]["summary"]["workspace"] == "zaaheen"  # the facts as saved
    assert (days[1]["summary"], days[1]["line"]) == (None, None)  # unreadable, never guessed
    assert client(backend).get("/api/workspaces/nope/summaries").status_code == 404


def test_the_briefings_show_the_exact_words_and_whether_they_went() -> None:
    (row,) = client(Backend()).get("/api/briefings").json()["briefings"]
    assert (row["message"], row["state"], row["reason"]) == (
        "1 project.\nDetails.",
        "not_sent",
        "net.timeout",
    )


SOME_ONLY = ADMIN.model_copy(
    update={"tenant_role": None}
)  # an admin of some workspaces, with no role over them all


@pytest.mark.parametrize(
    ("person", "full"),
    [(None, True), (OWNER, True), (ADMIN, True), (MEMBER, False), (VIEWER, False), (SOME_ONLY, False)],
)
def test_what_the_board_decided_is_in_the_briefing_for_owners_and_admins_only(
    person: Principal | None, full: bool
) -> None:
    said = {"zaaheen": "4 decided."}
    title, lines = briefing([GOOD], day=DAY, local_time="07:00", late=False, board=said)
    row = BriefingRow(DAY, NOW, title, "\n".join(lines), "sent", NOW, None)

    def read() -> str:
        act_as(person)  # None: sign-in is off, so this computer's owner reads it
        return _briefing(row).message

    message = copy_context().run(read)
    assert ("4 decided." in message) is full
    assert [x for x in message.split("\n") if "4 decided." not in x] == [
        x for x in lines if "4 decided." not in x
    ]


def test_make_now_answers_only_our_page() -> None:
    backend = Backend()
    assert client(backend).post("/api/summaries/make", json={}).status_code == 403
    assert backend.made == 0
    made = client(backend).post("/api/summaries/make", json={}, headers=OURS)
    assert (made.status_code, made.json()) == (200, {"made": 5, "failed": 0})


def test_a_database_that_is_down_is_said_in_words() -> None:
    c = client(Backend(down=True))
    for answer in (
        c.get("/api/summaries"),
        c.get("/api/workspaces/zaaheen/summaries"),
        c.get("/api/briefings"),
        c.post("/api/summaries/make", json={}, headers=OURS),
        c.get("/api/summaries/days"),
        c.get("/api/summaries/day/2026-10-25"),
        c.get("/api/workspaces/zaaheen/summaries/days"),
        c.get("/api/workspaces/zaaheen/summaries/day/2026-10-25"),
        c.get("/api/briefings/days"),
        c.get("/api/briefings/day/2026-10-25"),
    ):
        assert (answer.status_code, answer.json()) == (503, {"detail": "summaries.store_unavailable"})


# ---------------------------------------------------------------- the date picker (V1 review item 4)


def test_the_days_with_a_summary_come_with_today_for_the_calendar() -> None:
    backend = Backend()
    c = client(backend)
    assert c.get("/api/summaries/days").json() == {
        "connected": True, "today": "2026-10-25", "days": ["2026-10-25", "2026-10-20"],
    }  # fmt: skip
    assert c.get("/api/workspaces/eva/summaries/days").json()["days"] == ["2026-10-25", "2026-10-23"]
    assert backend.asked == ["eva"]  # the workspace comes from the address
    assert c.get("/api/briefings/days").json()["days"] == ["2026-10-25"]
    assert c.get("/api/workspaces/nope/summaries/days").status_code == 404


def test_a_chosen_day_is_shown_and_a_day_with_none_says_so() -> None:
    c = client(Backend())
    shown = c.get("/api/workspaces/eva/summaries/day/2026-10-25").json()
    assert (shown["day"], shown["summary"]["day"]) == ("2026-10-25", "2026-10-25")
    assert shown["summary"]["summary"]["workspace"] == "zaaheen"
    gap = c.get("/api/workspaces/eva/summaries/day/2026-10-24").json()
    assert gap == {"connected": True, "day": "2026-10-24", "summary": None}
    board = c.get("/api/summaries/day/2026-10-25").json()["workspaces"]
    assert list(board) == ["zaaheen"]
    assert c.get("/api/summaries/day/2026-10-24").json() == {"connected": True, "workspaces": {}}
    briefing = c.get("/api/briefings/day/2026-10-25").json()["briefing"]
    assert (briefing["state"], briefing["message"]) == ("sent", "1 project.")
    assert c.get("/api/briefings/day/2026-10-24").json()["briefing"] is None


def test_a_day_that_is_not_a_date_is_refused() -> None:
    c = client(Backend())
    assert c.get("/api/summaries/day/yesterday").status_code == 422
    assert c.get("/api/workspaces/eva/summaries/day/2026-13-01").status_code == 422
    assert c.get("/api/briefings/day/2026-02-30").status_code == 422
