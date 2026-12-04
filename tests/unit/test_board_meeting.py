"""The board's weekly meeting, without a database (ADR-038, F14 slice 3).

Mondays only: the week from 05:00 the Monday before; the summary carries the board's
week in counts, the Board Secretary's minutes are written from counts and role names
(never anyone's words), the briefing line says it, heads are asked to answer the minutes,
and a board that cannot be read is listed as unread, never as a quiet week.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from agentzaaheen.core.api import SamplePortfolio
from agentzaaheen.core.api.summary import BoardWeekFact, HeadNote, first_line, minutes_text, read_summary
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.policy import SummaryControl
from agentzaaheen.core.policy.board import SYSTEM_SEAT, BoardSeat
from agentzaaheen.core.runner.tool_loop import board_text, messages_for
from agentzaaheen.core.scheduler import is_meeting_day, meeting_start, week_start
from agentzaaheen.core.store import (
    SECRETARY,
    BoardChannel,
    BoardKind,
    BoardMessage,
    BoardWeek,
    StoreError,
    StoreErrorCode,
    WorkspaceRow,
)
from tests.unit.test_dashboard_summaries import Store
from tools.dashboard_summaries import LaptopSummaries, board_week_fact

DUBAI = ZoneInfo("Asia/Dubai")
MONDAY = datetime(2026, 10, 26, 1, 0, tzinfo=UTC)  # 05:00 in Dubai, a Monday
SUNDAY = MONDAY - timedelta(days=1)
EVA = WorkspaceRow(uuid4(), "eva", "Eva")
WEEK = BoardWeek(
    messages=12,
    conversations=5,
    started=3,
    waiting=2,
    full=1,
    customer_side=1,
    chairman=1,
    board_notes={"cpo": 2, "monitoring": 4, "project-lead": 1},
)


# ---- the clock


def test_monday_is_the_meeting_day() -> None:
    assert [is_meeting_day(date(2026, 10, 26) + timedelta(days=n)) for n in range(7)] == [
        True, False, False, False, False, False, False,
    ]  # fmt: skip


def test_the_week_starts_at_05_00_the_monday_before() -> None:
    assert week_start(date(2026, 10, 26), DUBAI) == datetime(2026, 10, 19, 1, 0, tzinfo=UTC)
    london = ZoneInfo("Europe/London")  # across the clock change on 25 Oct: still 05:00 on the wall
    assert week_start(date(2026, 11, 2), london) == datetime(2026, 10, 26, 5, 0, tzinfo=UTC)


# ---- the fact and its words


def test_only_heads_and_the_project_lead_are_named_as_reports() -> None:
    fact = board_week_fact(WEEK, MONDAY)
    assert fact.heads == (HeadNote(role="cpo", notes=2), HeadNote(role="project-lead", notes=1))
    assert (fact.messages, fact.waiting, fact.minutes) == (12, 2, False)


def test_the_minutes_are_counts_and_role_names_only() -> None:
    fact = board_week_fact(WEEK, MONDAY)
    text = minutes_text("Eva", fact, date(2026, 10, 26))
    assert text == (
        "Weekly meeting minutes for Eva, week to Mon 26 Oct (the Board Secretary, written by code). "
        "12 messages in 5 conversations, 3 new. 2 requests still wait for an answer. "
        "1 conversation reached the 10-message limit. 1 conversation customer side (kept from Claude roles). "
        "The Chairman wrote 1 message. Reports in board: cpo 2, project-lead 1. "
        "Heads: answer these minutes with your progress, blockers and asks."
    )


def test_a_quiet_week_says_so_and_asks_the_heads_to_report() -> None:
    quiet = board_week_fact(BoardWeek(messages=0, conversations=0, started=0, waiting=0, full=0,
                                      customer_side=0, chairman=0), MONDAY)  # fmt: skip
    text = minutes_text("Eva", quiet, date(2026, 10, 26))
    assert "A quiet week: no messages on the board." in text
    assert "No head posted a report in board this week." in text
    assert "wait" not in text.split("board.")[1].split("Heads")[0]


def test_one_waiting_request_waits() -> None:
    one = board_week_fact(WEEK.model_copy(update={"waiting": 1}), MONDAY)
    assert "1 request still waits for an answer." in minutes_text("Eva", one, date(2026, 10, 26))


def test_minutes_never_pass_a_board_messages_limit() -> None:
    many = BoardWeekFact(
        since=MONDAY, messages=1, conversations=1, started=1, waiting=0, full=0, customer_side=0,
        chairman=0, heads=tuple(HeadNote(role=f"head-{n}", notes=1) for n in range(40)),
    )  # fmt: skip
    assert len(minutes_text("E" * 80, many, date(2026, 10, 26))) <= 1000


# ---- the Secretary's message


def _message(**changes: Any) -> BoardMessage:
    fields: dict[str, Any] = {
        "id": uuid4(), "tenant_id": uuid4(), "project_id": uuid4(), "author": SECRETARY,
        "kind": BoardKind.DISCUSSION, "body": "Minutes.", "posted_at": MONDAY, "channel": BoardChannel.BOARD,
    }  # fmt: skip
    return BoardMessage(**(fields | changes))


@pytest.mark.parametrize(
    "changes",
    [
        {"channel": BoardChannel.PROJECT},
        {"thread_id": uuid4()},
        {"kind": BoardKind.REQUEST},
        {"role": "cpo"},
        {"run_id": uuid4()},
    ],
)
def test_the_secretary_only_starts_the_minutes_in_board(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="Secretary"):
        _message(**changes)


def test_agents_see_the_minutes_as_the_secretarys_and_heads_are_asked_to_answer() -> None:
    minutes = _message()
    assert "the Board Secretary (weekly minutes, written by code)" in board_text([minutes])
    head = BoardSeat(channels=frozenset({BoardChannel.PROJECT, BoardChannel.HELP, BoardChannel.BOARD}),
                     team=None, reads_customer_side=False, posts_customer_side=False)  # fmt: skip
    asked = messages_for({}, [], "task", [minutes], head)[0]["content"]
    assert "Weekly meeting: on Mondays" in asked
    assert "Weekly meeting" not in messages_for({}, [], "task", [minutes], SYSTEM_SEAT)[0]["content"]


# ---- the Monday job


class BoardStore(Store):
    """``Store`` plus the board's week and the minutes; ``fail_board`` makes reading the board fail."""

    def __init__(self) -> None:
        super().__init__()
        self.fail_board = False
        self.minutes: list[tuple[str, str, datetime]] = []
        self.weeks: list[tuple[datetime, datetime]] = []
        self.now = MONDAY

    async def board_week(self, workspace: WorkspaceRow, since: datetime, until: datetime) -> BoardWeek:
        if self.fail_board:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        self.weeks.append((since, until))
        return WEEK

    async def write_minutes(self, workspace: WorkspaceRow, body: str, *, since: datetime) -> bool:
        if any(slug == workspace.slug and at >= since for slug, _, at in self.minutes):
            return False
        self.minutes.append((workspace.slug, body, self.now))  # kept at the time it is written
        return True


def _job(store: BoardStore, now: datetime, *, board: bool = True) -> LaptopSummaries:
    store.now = now

    async def opened() -> SummaryControl:
        return store  # type: ignore[return-value]

    return LaptopSummaries(
        control=opened,
        portfolio=SamplePortfolio(now),
        directory=WorkspaceDirectory([EVA]),
        clock=lambda: now,
        zone=DUBAI,
        board=board,
    )


def _made(store: BoardStore, now: datetime) -> Any:
    summary = read_summary(store.rows[("eva", now.date())].facts)
    assert summary is not None
    return summary


def test_on_monday_the_summary_carries_the_week_and_the_minutes_are_written_once() -> None:
    store = BoardStore()
    asyncio.run(_job(store, MONDAY).make_now())
    asyncio.run(_job(store, MONDAY).make_now())  # made again: still one set of minutes
    summary = _made(store, MONDAY)
    assert store.weeks[0] == (datetime(2026, 10, 19, 1, 0, tzinfo=UTC), MONDAY)
    assert len(store.minutes) == 1
    assert store.minutes[0][1].startswith("Weekly meeting minutes for Eva")
    assert summary.board.minutes is True
    assert summary.board.heads == (HeadNote(role="cpo", notes=2), HeadNote(role="project-lead", notes=1))
    assert "board this week: 12 messages in 5 conversations, 2 requests waiting for an answer" in first_line(
        summary
    )


def test_every_monday_gets_its_minutes() -> None:
    store = BoardStore()
    for week in range(3):
        asyncio.run(_job(store, MONDAY + timedelta(days=7 * week, hours=1)).make_now())
    assert len(store.minutes) == 3


def test_this_weeks_minutes_count_from_the_meeting_days_midnight() -> None:
    assert meeting_start(date(2026, 10, 26), DUBAI) == datetime(2026, 10, 25, 20, 0, tzinfo=UTC)


def test_other_days_and_a_job_without_the_board_leave_it_out() -> None:
    store = BoardStore()
    asyncio.run(_job(store, SUNDAY).make_now())
    assert _made(store, SUNDAY).board is None
    asyncio.run(_job(store, MONDAY, board=False).make_now())
    assert _made(store, MONDAY).board is None
    assert (store.weeks, store.minutes) == ([], [])


def test_a_board_that_cannot_be_read_is_listed_never_a_quiet_week() -> None:
    store = BoardStore()
    store.fail_board = True
    asyncio.run(_job(store, MONDAY).make_now())
    summary = _made(store, MONDAY)
    assert summary.board is None
    assert ("Message board", "store.unavailable") in [(u.title, u.reason) for u in summary.unread]
    assert store.minutes == []


def test_a_quiet_week_is_said_in_the_line() -> None:
    quiet = BoardWeekFact(since=MONDAY, messages=0, conversations=0, started=0, waiting=0, full=0,
                          customer_side=0, chairman=0)  # fmt: skip
    store = BoardStore()
    asyncio.run(_job(store, SUNDAY).make_now())
    summary = _made(store, SUNDAY).model_copy(update={"board": quiet})
    assert "board quiet this week" in first_line(summary)
    assert not summary.nothing_to_report
