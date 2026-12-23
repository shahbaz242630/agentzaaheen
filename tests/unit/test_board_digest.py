"""What the Board did by itself, in the briefing and the email report (ADR-051 slice 3): words and marks.

The reads run against a real Postgres in ``tests/integration``. Everything here is made up.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from agentzaaheen.core.api import SamplePortfolio
from agentzaaheen.core.api.board_digest import PASSED_WORDS, BoardDigest, PassedFact, digest_text
from agentzaaheen.core.api.email_report import (
    BOARD_HIDDEN_NOTE,
    BOARD_MARK,
    DETAIL_MARK,
    HIDDEN_NOTE,
    EmailReport,
    MailboxSection,
    WaitingLine,
    public_part,
    report_text,
)
from agentzaaheen.core.api.summary import MAX_MESSAGE_BYTES, briefing, summarise
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.runner.agent_results import CUT_OFF
from agentzaaheen.core.runner.board_decide import BoardCode
from agentzaaheen.core.runner.chains import FIX_STOPPED
from agentzaaheen.core.scheduler import Plan
from agentzaaheen.core.store import BriefingRow, StoreError, StoreErrorCode, WorkspaceRow
from tools.dashboard_summaries import NO_TOPIC, LaptopSummaries

UTC_ZONE = ZoneInfo("UTC")
NOW = datetime(2026, 12, 8, 5, 0, tzinfo=UTC)
DAY = NOW.date()
SHOP = WorkspaceRow(uuid4(), "shop", "Shop")
CAFE = WorkspaceRow(uuid4(), "cafe", "Cafe")
DIGEST = BoardDigest(
    decided=4,
    passed=(
        PassedFact(reason="board.customer_data", count=2),
        PassedFact(reason="board.daily_cap", count=1),
    ),
    week_by_board=9,
    week_closed=12,
)


def test_every_reason_the_board_leaves_a_result_to_a_person_has_plain_words() -> None:
    not_passed = {BoardCode.ACCEPTED, BoardCode.SENT_BACK, BoardCode.FIXED, BoardCode.OFF, BoardCode.DECIDED}
    assert set(PASSED_WORDS) == {c.value for c in BoardCode if c not in not_passed} | {FIX_STOPPED, CUT_OFF}


def test_the_digest_in_plain_words() -> None:
    assert digest_text(DIGEST, last="briefing") == (
        "The Board decided 4 by itself since the last briefing. 3 went to a person: may hold customer data "
        "(2), the daily limit was reached (1). Last 7 days: 75% of decisions closed without a person "
        "(9 of 12)."
    )
    quiet = BoardDigest(decided=0, passed=(PassedFact(reason="board.stopped", count=1),))
    assert digest_text(quiet, last="email report") == (  # nothing closed this week: no share, never 0%
        "The Board decided none by itself since the last email report. 1 went to a person: a stop switch "
        "was on (1)."
    )


# ---- the briefing


def _summary(workspace: WorkspaceRow) -> Any:
    return summarise(
        workspace.slug, workspace.name, None, day=DAY, made_at=NOW, window_start=NOW - timedelta(days=1)
    )


def test_the_briefing_says_it_right_under_its_own_project() -> None:
    summaries = [_summary(SHOP), _summary(CAFE)]
    _, plain = briefing(summaries, day=DAY, local_time="07:00", late=False)
    _, lines = briefing(summaries, day=DAY, local_time="07:00", late=False, board={"shop": "It decided 1."})
    at = next(n for n, line in enumerate(lines) if line.startswith("Shop: "))
    assert lines[at + 1] == "Shop, Board approvals: It decided 1."
    assert [line for n, line in enumerate(lines) if n != at + 1] == list(plain)


def test_a_full_briefing_leaves_a_project_out_with_its_board_line_and_still_fits() -> None:
    many = [WorkspaceRow(uuid4(), f"p{n}", f"Project {n}") for n in range(30)]
    said = {w.slug: digest_text(DIGEST, last="briefing") for w in many}
    _, lines = briefing([_summary(w) for w in many], day=DAY, local_time="07:00", late=False, board=said)
    assert len("\n".join(lines).encode()) <= MAX_MESSAGE_BYTES
    shown = [line for line in lines if line.startswith("Project ")]
    assert len(shown) % 2 == 0
    assert f"... and {30 - len(shown) // 2} more projects." in lines


class _Briefings:
    def __init__(self, *rows: BriefingRow) -> None:
        self.rows = list(rows)

    async def briefings(self, *, until: date, days: int = 7) -> list[BriefingRow]:
        return [r for r in self.rows if r.day <= until][:days]


def _row(days_ago: int, state: Any, reason: str | None = None) -> BriefingRow:
    at = NOW - timedelta(days=days_ago)
    return BriefingRow(at.date(), at, "t", "m", state, at if state == "sent" else None, reason)


def _lines(control: _Briefings, digests: Any) -> dict[str, str]:
    job = LaptopSummaries(
        control=None,  # type: ignore[arg-type]  # handed to the reader itself
        portfolio=SamplePortfolio(NOW),
        directory=WorkspaceDirectory([SHOP, CAFE]),
        clock=lambda: NOW,
        zone=UTC_ZONE,
        board_digest=digests,
    )
    due = Plan(DAY, gather=False, send=True, late=False, local_time="07:00",
               window_start=NOW - timedelta(days=1, hours=2))  # fmt: skip
    return asyncio.run(job._board_lines(control, due))  # type: ignore[arg-type]


def test_the_briefing_counts_from_the_last_one_that_reached_the_owner() -> None:
    since: list[datetime] = []

    async def digests(workspace: WorkspaceRow, start: datetime) -> BoardDigest | None:
        since.append(start)
        return DIGEST if workspace is SHOP else None  # off there, or nothing happened: nothing said

    failed = "net.timeout"
    today = _row(0, "waiting")
    assert _lines(_Briefings(today, _row(1, "not_sent", failed), _row(2, "sent")), digests) == {
        "shop": digest_text(DIGEST, last="briefing")
    }
    _lines(_Briefings(_row(1, "not_sent", NO_TOPIC)), digests)  # kept on the dashboard: it was shown
    _lines(_Briefings(_row(1, "not_sent", failed), _row(2, "not_sent", failed)), digests)
    _lines(_Briefings(), digests)
    assert since[::2] == [
        NOW - timedelta(days=2), NOW - timedelta(days=1), NOW - timedelta(days=2),
        NOW - timedelta(days=1, hours=2),
    ]  # fmt: skip


def test_a_board_that_cannot_be_read_is_said_and_without_a_reader_nothing_is() -> None:
    async def down(_w: WorkspaceRow, _s: datetime) -> BoardDigest | None:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    words = "could not be read (store.unavailable)."
    assert _lines(_Briefings(), down) == {"shop": words, "cafe": words}
    assert _lines(_Briefings(), None) == {}


# ---- the email report


def _report(board: BoardDigest | None, *, waiting: bool) -> str:
    line = WaitingLine(mail_class="L4", received_at=NOW, sender="customer1@example.com", subject="Refund")
    section = MailboxSection(
        connector="gmail", since=NOW - timedelta(days=1), new=1, classes={"L4": 1},
        waiting=(line,) if waiting else (), waiting_total=1 if waiting else 0,
    )  # fmt: skip
    report = EmailReport(name="Shop", day=DAY, made_at=NOW, hold="ready", sections=(section,), board=board)
    return report_text(report, UTC_ZONE)


def test_the_reports_board_part_is_for_owners_and_admins_only() -> None:
    assert len(BOARD_MARK) > 80  # longer than any workspace name
    words = digest_text(DIGEST, last="email report")
    both = _report(DIGEST, waiting=True)
    assert both.index(BOARD_MARK) < both.index(words) < both.index(DETAIL_MARK)
    shown, hidden = public_part(both)
    assert hidden
    assert shown.endswith(f"{BOARD_HIDDEN_NOTE}\n\n{HIDDEN_NOTE}")
    assert "went to a person" not in shown
    assert "customer1" not in shown
    shown, hidden = public_part(_report(DIGEST, waiting=False))
    assert hidden
    assert shown.endswith(BOARD_HIDDEN_NOTE)
    assert "went to a person" not in shown
    assert BOARD_MARK not in _report(None, waiting=True)  # off, or nothing happened: nothing said
