"""The morning email report on a real database (migration 0052; the Chairman's ask of 8 Dec 2026).

- The report is read by code from the stored emails: new emails, classes, the L3/L4 emails still
  waiting (an approved reply takes one off the list; a draft still waiting does not), drafts and sends.
- It is written once a day on the workspace's own board (``team-customers``, customer side), audited
  by reference and counts; the next one starts where the last one ended; another workspace's board
  never holds it.
- No agent is given it and the board's week does not count it.
- The database itself refuses a report anywhere but a customer-side start in ``team-customers``, and
  keeps the 4,000-character limit to the report alone.
- A disconnected mailbox is left out (and with no mailbox left, nothing is written).

Every address is example.com; every name is made up here.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import asyncpg
import pytest

from agentzaaheen.core.api.email_morning import EmailReporting
from agentzaaheen.core.api.email_report import BOARD_MARK, DETAIL_MARK, public_part
from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Ledger
from agentzaaheen.core.policy.reply_names import ReplyNames, ReplyNamesState
from agentzaaheen.core.store import (
    EMAIL_REPORT,
    AuditRows,
    Board,
    BoardChannel,
    Connections,
    Database,
    Records,
    StoreError,
    WorkspaceRow,
)
from agentzaaheen.core.store.board_settings import BOARD_ACTOR, BoardChange, BoardSettings, BoardSettingsRows
from agentzaaheen.core.store.email_report import EmailReportRows
from agentzaaheen.core.store.email_triage import EmailTriageRows
from tests.fixtures.principals import OWNER
from tests.integration.conftest import ScratchDb, connect_as, open_db, run
from tests.integration.test_email_sends import (
    NEXT_DOOR,
    NOW,
    SHOP,
    TENANT,
    _draft,
    _email,
    _reader,
    _workspaces,  # noqa: F401  # the autouse fixture: the tenant and both workspaces exist first
)
from tests.integration.test_email_triage_store import classified
from tests.integration.test_policy_ledger import draft

DUBAI = ZoneInfo("Asia/Dubai")
AT = NOW + timedelta(hours=1)  # the report is made after the emails were read and sorted
START = AT - timedelta(hours=6)  # "today" began before it
SHOP_ROW = WorkspaceRow(workspace_id=SHOP, slug=f"w-{SHOP.hex}", name="Shop")
NEXT_ROW = WorkspaceRow(workspace_id=NEXT_DOOR, slug=f"w-{NEXT_DOOR.hex}", name="Next door")
CUSTOMER = "customer@example.com"


async def _held() -> ReplyNames:
    return ReplyNames(ReplyNamesState.EMPTY, None)


def _reporting(db: Database, at: datetime = AT) -> EmailReporting:
    return EmailReporting(db, TENANT, connectors={"gmail"}, names=_held, clock=lambda: at)


async def _classify(db: Database, email: UUID, mail_class: str) -> None:
    rows = EmailTriageRows(db.scoped(TENANT, SHOP))
    assert await rows.save(classified(email, mail_class, classified_at=NOW))


async def _inbox(db: Database) -> dict[str, UUID]:
    """Five sorted emails: two severe, two high priority, one without a reply needed."""
    await _reader(db)
    topics = {"m1": "Refund", "m2": "Delivery", "m3": "Newsletter", "m4": "Invoice", "m5": "Account"}
    ids = {name: await _email(db, name, thread=f"t-{name}", subject=topic) for name, topic in topics.items()}
    for name, mail_class in (("m1", "L4"), ("m2", "L3"), ("m3", "L0"), ("m4", "L3"), ("m5", "L4")):
        await _classify(db, ids[name], mail_class)
    # m4's reply was approved: it no longer waits. m5 has a draft still waiting: it still waits.
    approved = await _draft(db, ids["m4"], key="draft-m4")
    assert await Records(db.scoped(TENANT, SHOP)).approve_action(approved, by=uuid4(), at=NOW)
    await _draft(db, ids["m5"], key="draft-m5")
    return ids


def test_the_report_is_read_by_code_and_written_once_on_the_workspaces_own_board(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _inbox(db)
            reporting = _reporting(db)
            fact = await reporting.morning(SHOP_ROW, day=AT.date(), zone=DUBAI, start=START)
            assert fact is not None
            assert (fact.new, fact.severe, fact.high, fact.other) == (5, 2, 2, 1)
            assert (fact.waiting, fact.drafts, fact.reconnect, fact.held) == (3, 1, 0, True)
            again = await reporting.morning(SHOP_ROW, day=AT.date(), zone=DUBAI, start=START)
            assert again == fact  # "make now" again: the same counts, and no second post
            board = Board(db.scoped(TENANT, SHOP))
            [post] = await board.newest(10)
            assert (post.author, post.channel, post.customer_side) == (
                EMAIL_REPORT, BoardChannel.TEAM_CUSTOMERS, True,
            )  # fmt: skip
            assert post.thread == post.id
            assert "Replies are held" in post.body
            head, _, detail = post.body.partition(DETAIL_MARK)
            assert CUSTOMER not in head
            assert detail.count(CUSTOMER) == 3  # m1, m2 and m5: oldest first, m4 answered
            assert CUSTOMER not in public_part(post.body)[0]
            assert await Board(db.scoped(TENANT, NEXT_DOOR)).newest(10) == []  # the walls hold
            audited = [
                r for r in await AuditRows(db.scoped(TENANT)).all_rows() if r.action == "board.email_report"
            ]
            assert len(audited) == 1
            assert audited[0].target_ref == f"board_message:{post.id}"
            assert CUSTOMER not in str(audited[0].details)

    run(body())


def test_no_agent_is_given_the_report_and_the_week_does_not_count_it(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _inbox(db)
            await _reporting(db).morning(SHOP_ROW, day=AT.date(), zone=DUBAI, start=START)
            board = Board(db.scoped(TENANT, SHOP))
            assert len(await board.newest(10)) == 1
            assert await board.readable(set(BoardChannel), customer_side=True, now=AT) == []
            week = await board.week(AT - timedelta(days=7), AT + timedelta(minutes=1))
            assert (week.messages, week.conversations) == (0, 0)

    run(body())


def test_the_next_report_starts_where_the_last_one_ended(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _inbox(db)
            await _reporting(db).morning(SHOP_ROW, day=AT.date(), zone=DUBAI, start=START)
            board = Board(db.scoped(TENANT, SHOP))
            tomorrow = AT + timedelta(days=1)
            assert await board.last_email_report(START + timedelta(days=1)) == AT
            assert await board.last_email_report(START) is None
            fact = await _reporting(db, tomorrow).morning(
                SHOP_ROW, day=tomorrow.date(), zone=DUBAI, start=START + timedelta(days=1)
            )
            assert fact is not None
            # nothing new since yesterday's report, so nothing is counted again as "need you": the count is
            # for the same window as "new", never a running total (V1-REVIEW item 6)
            assert (fact.new, fact.severe, fact.high, fact.other, fact.waiting) == (0, 0, 0, 0, 0)
            assert len(await board.newest(10)) == 2

    run(body())


def test_the_report_says_what_the_board_decided_since_the_last_one_for_owners_and_admins(
    test_db: ScratchDb,
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _reader(db)
            on = BoardChange(True, 25, (), OWNER.actor, NOW, step_up_at=NOW)
            ledger = Ledger(db, TENANT)
            switched = await BoardSettingsRows(db.scoped(TENANT, SHOP)).change(
                on, before=BoardSettings(), audit=ledger.chained(draft(0))
            )
            assert switched
            for hours, code in ((-30, "board.stopped"), (0, "board.not_ready"), (0, "board.decided")):
                await ledger.record(
                    AuditDraft(
                        at=NOW + timedelta(hours=hours),
                        actor=BOARD_ACTOR,
                        action="board.skipped",
                        outcome=AuditOutcome.DENY,
                        reason_code=code,
                        correlation_id=uuid4(),
                        project_id=SHOP,
                    )
                )
            await _reporting(db).morning(SHOP_ROW, day=AT.date(), zone=DUBAI, start=START)
            [post] = await Board(db.scoped(TENANT, SHOP)).newest(10)
            _, mark, said = post.body.partition(BOARD_MARK)
            assert mark
            assert "1 went to a person: the reviewer did not call it ready (1)." in said
            assert "a stop switch" not in said  # before the last day
            assert BOARD_MARK not in public_part(post.body)[0]
            tomorrow = AT + timedelta(days=1)  # nothing since the last report: nothing said
            await _reporting(db, tomorrow).morning(
                SHOP_ROW, day=tomorrow.date(), zone=DUBAI, start=START + timedelta(days=1)
            )
            newest, _ = await Board(db.scoped(TENANT, SHOP)).newest(10)
            assert BOARD_MARK not in newest.body

    run(body())


def test_a_disconnected_mailbox_is_left_out_and_nothing_is_written(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _reader(db)
            here = db.scoped(TENANT, SHOP)
            assert await Connections(here).set_status("gmail", "disconnected", by="system:test", at=NOW)
            assert await _reporting(db).morning(SHOP_ROW, day=AT.date(), zone=DUBAI, start=START) is None
            assert await Board(here).newest(10) == []
            assert await _reporting(db).morning(NEXT_ROW, day=AT.date(), zone=DUBAI, start=START) is None

    run(body())


def test_the_reads_count_past_the_list_and_say_none_when_nothing_waits(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            rows = EmailReportRows(db.scoped(TENANT, SHOP))
            floor = NOW - timedelta(days=30)
            await _reader(db)
            quiet = await rows.activity("gmail", since=floor, waiting_since=floor)
            assert (quiet.waiting, quiet.waiting_total, quiet.drafts, quiet.oldest_draft_at) == (
                (),
                0,
                0,
                None,
            )
            assert (quiet.sent, quiet.failed, quiet.unsure) == (0, 0, 0)
            await _inbox(db)
            one = await rows.activity("gmail", since=floor, waiting_since=floor, limit=1)
            assert (len(one.waiting), one.waiting_total) == (1, 3)  # one listed, all three counted
            assert one.waiting[0].mail_class in {"L3", "L4"}
            assert (one.drafts, one.oldest_draft_at is not None) == (1, True)
            later = await rows.activity("gmail", since=floor, waiting_since=AT)  # none came after AT
            assert (later.waiting, later.waiting_total) == ((), 0)
            for wrong in (0, 11):
                with pytest.raises(ValueError, match="list 1 to 10"):
                    await rows.activity("gmail", since=floor, waiting_since=floor, limit=wrong)

    run(body())


def test_one_definition_counts_the_emails_waiting_for_a_person(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            rows = EmailReportRows(db.scoped(TENANT, SHOP))
            floor = NOW - timedelta(days=30)
            await _reader(db)
            assert await rows.waiting_for_a_person(since=floor) == 0
            await _inbox(db)
            # m1 (L4), m2 (L3) and m5 (L4, draft still waiting); m3 is L0 and m4's reply was approved
            assert await rows.waiting_for_a_person(since=floor) == 3
            assert await rows.waiting_for_a_person(since=floor, connector="gmail") == 3
            assert await rows.waiting_for_a_person(since=floor, connector="outlook") == 0
            assert await rows.waiting_for_a_person(since=AT) == 0  # none came after AT
            assert await EmailReportRows(db.scoped(TENANT, NEXT_DOOR)).waiting_for_a_person(since=floor) == 0
            with pytest.raises(StoreError):
                await rows.waiting_for_a_person(since=datetime(2026, 1, 1))  # noqa: DTZ001  # naive on purpose

    run(body())


def test_repeats_of_one_alert_count_once(test_db: ScratchDb) -> None:
    """The same sender and subject but for its numbers is one item (V1-REVIEW item 11)."""

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            rows = EmailReportRows(db.scoped(TENANT, SHOP))
            floor = NOW - timedelta(days=30)
            await _reader(db)
            alerts = (
                "Fired: lookup blocked at 12/12/2026 8:05:15 AM",
                "Fired: lookup blocked at 12/12/2026 7:50:17 PM",
            )
            for number, subject in enumerate(alerts):
                await _classify(
                    db, await _email(db, f"a{number}", thread=f"ta{number}", subject=subject), "L4"
                )
            await _classify(db, await _email(db, "other", thread="t-other", subject="Fired: disk full"), "L3")
            assert await rows.waiting_for_a_person(since=floor) == 2  # the alert once, the other once
            assert await rows.severe_waiting(since=floor) == 1

    run(body())


def test_home_counts_the_reports_waiting_emails_and_which_are_severe(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            rows = EmailReportRows(db.scoped(TENANT, SHOP))
            floor = NOW - timedelta(days=30)
            await _reader(db)
            assert (await rows.waiting_for_a_person(since=floor), await rows.severe_waiting(since=floor)) == (
                0,
                0,
            )
            await _inbox(db)
            # m1 (L4), m2 (L3) and m5 (L4, its draft not approved yet) wait; m4 was answered, m3 is L0.
            assert await rows.waiting_for_a_person(since=floor) == 3
            assert await rows.severe_waiting(since=floor) == 2
            listed = await rows.activity("gmail", since=floor, waiting_since=floor)
            assert listed.waiting_total == 3  # the morning report's list: the very same emails
            assert await rows.severe_waiting(since=AT) == 0  # none came after AT
            assert await EmailReportRows(db.scoped(TENANT, NEXT_DOOR)).severe_waiting(since=floor) == 0
            with pytest.raises(StoreError, match="timezone"):
                await rows.severe_waiting(since=floor.replace(tzinfo=None))

    run(body())


# ---- the database's own rules ---------------------------------------------------------------------------

_RAW = """
INSERT INTO agentzaaheen.board_messages
    (id, tenant_id, project_id, author, role, run_id, kind, body, posted_at, channel, thread_id,
    customer_side)
VALUES ($1, $2, $3, $4, NULL, NULL, $5, $6, $7, $8, $9, $10)
"""


async def _raw(  # each is a separate field of the row
    url: str,
    *,
    author: str = EMAIL_REPORT,
    kind: str = "discussion",
    body: str = "Email report.",
    channel: str = "team-customers",
    thread: UUID | None = None,
    customer_side: bool = True,
) -> UUID:
    message_id = uuid4()
    conn = await connect_as(url, TENANT, SHOP)
    try:
        await conn.execute(_RAW, message_id, TENANT, SHOP, author, kind, body, NOW, channel,
                           thread or message_id, customer_side)  # fmt: skip
    finally:
        await conn.close()
    return message_id


def test_the_database_keeps_the_report_to_a_customer_side_start_in_team_customers(test_db: ScratchDb) -> None:
    url = test_db.app_url
    first = run(_raw(url, body="x" * 4000))  # the report's own limit
    wrongs: tuple[dict[str, Any], ...] = (
        {"channel": "board", "customer_side": False},
        {"channel": "project"},
        {"customer_side": False},
        {"kind": "request"},
        {"thread": first},
        {"body": "x" * 4001},
    )
    for wrong in wrongs:
        with pytest.raises(asyncpg.CheckViolationError):
            run(_raw(url, **wrong))
    with pytest.raises(asyncpg.CheckViolationError):  # everyone else keeps 1,000
        run(_raw(url, author="user:chairman", channel="project", customer_side=False, body="x" * 1001))
    run(_raw(url, author="user:chairman", channel="project", customer_side=False, body="x" * 1000))
