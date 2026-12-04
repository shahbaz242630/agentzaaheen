"""The board's weekly meeting in the real database (ADR-038, F14 slice 3).

The week is counted by the database (never anyone's words); the Board Secretary writes the
minutes once a week into ``board``; the database itself refuses a Secretary message anywhere
else, as an answer, or customer side; and a Monday morning job puts the week into each summary.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import asyncpg
import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.api import SamplePortfolio
from agentzaaheen.core.api.summary import first_line, read_summary
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.policy import SummaryControl
from agentzaaheen.core.store import (
    SECRETARY,
    AuditRows,
    Board,
    BoardChannel,
    BoardKind,
    BoardMessage,
    BoardWeek,
    Database,
    WorkspaceRow,
)
from tests.integration.conftest import ScratchDb, connect_as, open_db, run
from tests.integration.test_runner import EVA, NOW, TENANT, ZAAHEEN, Clock
from tests.integration.test_runner import _workspaces as _workspaces  # noqa: PLC0414  # the same projects
from tools.dashboard_summaries import LaptopSummaries

SINCE = NOW - timedelta(days=7)
EVA_ROW = WorkspaceRow(workspace_id=EVA, slug="eva", name="Eva")
CHAIRMAN = "user:chairman"

_RAW = """
INSERT INTO agentzaaheen.board_messages
    (id, tenant_id, project_id, author, role, run_id, kind, body, posted_at, channel, thread_id,
    customer_side)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
"""


async def _raw(  # each is a separate field of the row
    url: str,
    *,
    at: datetime,
    role: str | None = "monitoring",
    kind: str = "discussion",
    channel: str = "project",
    thread: UUID | None = None,
    author: str | None = None,
    customer_side: bool = False,
    workspace: UUID = EVA,
) -> UUID:
    """One message written straight into the table, as the app role."""
    message_id = uuid4()
    if author is None:
        author = f"agent:{uuid4()}"
    agent = author.startswith("agent:")
    conn = await connect_as(url, TENANT, workspace)
    try:
        await conn.execute(
            _RAW,
            message_id,
            TENANT,
            workspace,
            author,
            role if agent else None,
            uuid4() if agent else None,
            kind,
            "words nobody outside should see",
            at,
            channel,
            thread or message_id,
            customer_side,
        )
    finally:
        await conn.close()
    return message_id


async def _week(db: Database, workspace: UUID = EVA) -> BoardWeek:
    return await Board(db.scoped(TENANT, workspace)).week(SINCE, NOW)


def _minutes(at: datetime = NOW, *, workspace: UUID = EVA) -> BoardMessage:
    return BoardMessage(
        id=uuid4(),
        tenant_id=TENANT,
        project_id=workspace,
        author=SECRETARY,
        kind=BoardKind.DISCUSSION,
        body="Weekly meeting minutes for Eva.",
        posted_at=at,
        channel=BoardChannel.BOARD,
    )


# ---- the week, counted


def test_the_week_is_counted_from_the_board(test_db: ScratchDb) -> None:
    url = test_db.app_url
    day = SINCE + timedelta(days=2)
    # a request nobody answered, in the week
    run(_raw(url, at=day, kind="request"))
    # a request that was answered: not waiting
    asked = run(_raw(url, at=day, kind="request", channel="help"))
    run(_raw(url, at=day + timedelta(hours=1), channel="help", thread=asked))
    # a conversation that reached the turn limit, with the Chairman's word in it
    full = run(_raw(url, at=day))
    for n in range(1, 10):
        run(_raw(url, at=day + timedelta(minutes=n), thread=full, author=CHAIRMAN if n == 9 else None))
    # heads report in board; one customer-side conversation; the last week and another project left out
    run(_raw(url, at=day, channel="board", role="cpo"))
    run(_raw(url, at=day, channel="board", role="cpo"))
    run(_raw(url, at=day, channel="board", role="cfo"))
    run(_raw(url, at=day, role="customer-support", customer_side=True))
    run(_raw(url, at=SINCE - timedelta(minutes=1), kind="request"))
    run(_raw(url, at=day, kind="request", workspace=ZAAHEEN))

    async def body() -> BoardWeek:
        async with open_db(url) as db:
            await Board(db.scoped(TENANT, EVA)).add_minutes(_minutes(day), since=day)  # not counted
            return await _week(db)

    week = run(body())
    assert week.messages == 1 + 2 + 10 + 3 + 1
    assert week.conversations == 1 + 1 + 1 + 3 + 1
    assert week.started == week.conversations
    assert week.waiting == 1
    assert week.full == 1
    assert week.customer_side == 1
    assert week.chairman == 1
    assert week.board_notes == {"cpo": 2, "cfo": 1}


def test_an_answer_after_the_week_ends_still_leaves_the_request_waiting(test_db: ScratchDb) -> None:
    url = test_db.app_url
    asked = run(_raw(url, at=NOW - timedelta(hours=1), kind="request"))
    run(_raw(url, at=NOW + timedelta(minutes=5), thread=asked))  # after the meeting's count

    async def body() -> BoardWeek:
        async with open_db(url) as db:
            return await _week(db)

    week = run(body())
    assert (week.messages, week.waiting) == (1, 1)


def test_an_empty_board_is_a_quiet_week_not_a_failure(test_db: ScratchDb) -> None:
    async def body() -> BoardWeek:
        async with open_db(test_db.app_url) as db:
            return await _week(db)

    assert run(body()) == BoardWeek(
        messages=0, conversations=0, started=0, waiting=0, full=0, customer_side=0, chairman=0
    )


def test_a_week_must_end_after_it_starts(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await Board(db.scoped(TENANT, EVA)).week(NOW, NOW)

    with pytest.raises(ValueError, match="ends after"):
        run(body())


# ---- the Secretary's minutes


def test_the_minutes_are_written_once_a_week_and_audited(test_db: ScratchDb) -> None:
    async def body() -> tuple[bool, bool, bool, list[BoardMessage], list[tuple[str, str, str]]]:
        async with open_db(test_db.app_url) as db:
            control = SummaryControl(db, TENANT, Clock())
            first = await control.write_minutes(EVA_ROW, "Weekly meeting minutes for Eva.", since=SINCE)
            again = await control.write_minutes(EVA_ROW, "Weekly meeting minutes for Eva.", since=SINCE)
            next_week = await control.write_minutes(
                EVA_ROW, "Weekly meeting minutes for Eva.", since=NOW + timedelta(minutes=1)
            )
            kept = await Board(db.scoped(TENANT, EVA)).newest(50, now=NOW)
            rows = await AuditRows(db.scoped(TENANT)).all_rows()
            return first, again, next_week, kept, [(r.actor, r.action, r.reason_code) for r in rows]

    first, again, next_week, kept, audit = run(body())
    assert (first, again, next_week) == (True, False, True)
    assert len(kept) == 2
    assert all(
        (m.author, m.channel, m.is_answer, m.customer_side, m.role, m.run_id)
        == (SECRETARY, BoardChannel.BOARD, False, False, None, None)
        for m in kept
    )
    assert audit.count((SECRETARY, "board.minutes", "board.minutes_written")) == 2


def test_last_mondays_minutes_never_stop_this_mondays(test_db: ScratchDb) -> None:
    """Review finding: minutes written after 05:00 last Monday fall inside this week's count."""
    last_monday = NOW - timedelta(days=7)
    clock = Clock()

    async def body() -> tuple[bool, bool]:
        async with open_db(test_db.app_url) as db:
            control = SummaryControl(db, TENANT, clock)
            clock.now = last_monday + timedelta(hours=1)
            first = await control.write_minutes(EVA_ROW, "Minutes.", since=last_monday)
            clock.now = NOW + timedelta(hours=1)
            second = await control.write_minutes(EVA_ROW, "Minutes.", since=NOW)
            return first, second

    assert run(body()) == (True, True)


def test_two_writers_at_once_write_the_minutes_once(test_db: ScratchDb) -> None:
    async def body() -> tuple[list[bool], int]:
        async with open_db(test_db.app_url) as db:
            control = SummaryControl(db, TENANT, Clock())
            done = await asyncio.gather(
                *(control.write_minutes(EVA_ROW, "Minutes.", since=SINCE) for _ in range(5))
            )
            kept = await Board(db.scoped(TENANT, EVA)).newest(50, now=NOW)
            return list(done), sum(1 for m in kept if m.author == SECRETARY)

    done, kept = run(body())
    assert (sorted(done), kept) == ([False, False, False, False, True], 1)


def test_only_the_secretary_writes_through_the_minutes_door(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            message = _minutes().model_copy(update={"author": CHAIRMAN})
            await Board(db.scoped(TENANT, EVA)).add_minutes(message, since=NOW)

    with pytest.raises(ValueError, match="Secretary"):
        run(body())


def test_minutes_stay_in_their_own_workspace(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await Board(db.scoped(TENANT, EVA)).add_minutes(_minutes(workspace=ZAAHEEN), since=NOW)

    with pytest.raises(ValueError, match="own workspace"):
        run(body())


@pytest.mark.parametrize(
    ("channel", "answers", "customer_side", "kind"),
    [
        ("project", False, False, "discussion"),  # never outside board
        ("board", True, False, "discussion"),  # never an answer
        ("board", False, False, "request"),  # never a request
    ],
)
def test_the_database_refuses_a_secretary_message_out_of_place(
    test_db: ScratchDb, channel: str, answers: bool, customer_side: bool, kind: str
) -> None:
    url = test_db.app_url
    root = run(_raw(url, at=NOW, channel=channel)) if answers else None
    with pytest.raises(asyncpg.CheckViolationError):
        run(
            _raw(
                url,
                at=NOW,
                author=SECRETARY,
                channel=channel,
                thread=root,
                customer_side=customer_side,
                kind=kind,
            )
        )


def test_the_database_refuses_a_made_up_author(test_db: ScratchDb) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        run(_raw(test_db.app_url, at=NOW, author="system:someone-else"))


def test_heads_can_answer_the_minutes(test_db: ScratchDb) -> None:
    url = test_db.app_url

    async def minutes() -> UUID:
        async with open_db(url) as db:
            message = _minutes()
            await Board(db.scoped(TENANT, EVA)).add_minutes(message, since=NOW)
            return message.id

    root = run(minutes())
    run(_raw(url, at=NOW + timedelta(minutes=1), channel="board", role="cpo", thread=root))

    async def body() -> list[BoardMessage]:
        async with open_db(url) as db:
            return await Board(db.scoped(TENANT, EVA)).newest(50, now=NOW + timedelta(minutes=2))

    answer, first = run(body())
    assert (answer.thread, answer.role, first.author) == (root, "cpo", SECRETARY)


# ---- a Monday morning, end to end


def test_a_monday_morning_writes_the_minutes_and_the_briefing_says_the_week(test_db: ScratchDb) -> None:
    url = test_db.app_url
    monday = datetime(2026, 10, 26, 1, 0, tzinfo=UTC)  # 05:00 in Dubai
    run(_raw(url, at=monday - timedelta(days=2), kind="request"))
    run(_raw(url, at=monday - timedelta(days=1), channel="board", role="cpo"))
    clock = Clock()
    clock.now = monday
    phone: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        phone.append(request)
        return httpx.Response(200)

    async def body() -> tuple[list[BoardMessage], str | None, str]:
        async with open_db(url) as db:
            control = SummaryControl(db, TENANT, clock)

            async def opened() -> SummaryControl:
                return control

            summaries = LaptopSummaries(
                control=opened,
                portfolio=SamplePortfolio(monday),
                directory=WorkspaceDirectory([EVA_ROW]),
                clock=clock,
                zone=ZoneInfo("Asia/Dubai"),
                topic=SecretStr("abcdefghijklmnopqrstuvwx"),
                transport=httpx.MockTransport(serve),
                board=True,
            )
            await summaries.tick()  # 05:00: gather, with the board's week
            clock.now = monday + timedelta(hours=2)
            await summaries.tick()  # 07:00: the briefing
            kept = await Board(db.scoped(TENANT, EVA)).newest(50, now=clock.now)
            rows = await control.recent(EVA_ROW, until=monday.date(), days=1)
            summary = read_summary(rows[0].facts)
            line = None if summary is None else first_line(summary)
            briefed = (await control.briefings(until=monday.date(), days=1))[0].message
            return kept, line, briefed

    kept, line, briefed = run(body())
    minutes = [m for m in kept if m.author == SECRETARY]
    assert len(minutes) == 1
    assert "2 messages in 2 conversations, 2 new. 1 request still waits" in minutes[0].body
    assert "Reports in board: cpo 1." in minutes[0].body
    assert "words nobody outside should see" not in minutes[0].body
    assert line is not None
    assert "board this week: 2 messages in 2 conversations, 1 request waiting for an answer" in line
    assert "board this week" in briefed
    assert "words nobody outside should see" not in briefed
    assert len(phone) == 1
