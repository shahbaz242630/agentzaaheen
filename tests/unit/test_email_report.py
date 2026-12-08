"""The morning email report's words, built by code (the Chairman's ask of 8 Dec 2026).

Counts first, in our own words; the emails waiting for a person after a fixed mark, each
cut short and cleaned of anything that could act as markup or hide text; everyone else
sees only the counts; the report always fits one board message; and the phone's email
line carries counts and workspace names only, never a sender or a subject.
Every address is example.com and every name is made up at run time.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from agentzaaheen.core.api.email_report import (
    DETAIL_MARK,
    HIDDEN_NOTE,
    SUBJECT_CHARS,
    EmailReport,
    MailboxSection,
    WaitingLine,
    clean,
    inbox_of,
    public_part,
    report_text,
)
from agentzaaheen.core.api.summary import DailySummary, InboxFact, briefing, email_line, first_line
from agentzaaheen.core.api.views import Health
from agentzaaheen.core.store import (
    EMAIL_REPORT,
    MAX_MESSAGE_CHARS,
    MAX_REPORT_CHARS,
    BoardChannel,
    BoardKind,
    BoardMessage,
)

DUBAI = ZoneInfo("Asia/Dubai")
NOW = datetime(2026, 12, 8, 1, 0, tzinfo=UTC)  # 05:00 in Dubai
DAY = date(2026, 12, 8)
SINCE = NOW - timedelta(days=1)


def sender(n: int = 1) -> str:
    return f"customer{n}@example.com"


def waiting(n: int = 1, mail_class: str = "L4", subject: str = "Refund for my order") -> WaitingLine:
    return WaitingLine(
        mail_class=mail_class, received_at=SINCE + timedelta(hours=n), sender=sender(n), subject=subject
    )


def section(**changes: Any) -> MailboxSection:
    fields: dict[str, Any] = {
        "connector": "gmail",
        "address": "support@example.com",
        "since": SINCE,
        "new": 12,
        "classes": {"L0": 3, "L1": 2, "L2": 4, "L3": 2, "L4": 1},
        "waiting": (waiting(1), waiting(2, "L3", "Where is my parcel?")),
        "waiting_total": 2,
        "drafts": 3,
        "oldest_draft_at": NOW - timedelta(hours=5),
        "sent": 1,
        "failed": 0,
        "last_poll_at": NOW - timedelta(minutes=4),
        "last_poll_code": "email.read_ok",
    }
    fields.update(changes)
    return MailboxSection(**fields)


def report(*sections: MailboxSection, hold: str = "ready", name: str = "Shop") -> EmailReport:
    return EmailReport(name=name, day=DAY, made_at=NOW, hold=hold, sections=sections or (section(),))


# ---- cleaning an outsider's words ------------------------------------------------------------------------


def test_clean_drops_control_and_format_characters_and_markup_and_cuts_short() -> None:
    assert clean("Hello\r\nthere\tfriend", 80) == "Hello there friend"
    bidi, zero_width = chr(0x202E), chr(0x200B)
    assert clean(f"pay{bidi}now{zero_width}!", 80) == "pay now !"  # a bidi override and a zero-width space
    assert clean("<b>Urgent</b> <script>x()</script>", 80) == "Urgent x()"
    assert clean("a < b", 80) == "a b"  # a lone bracket becomes a space
    assert clean("c > d", 80) == "c d"
    assert clean("a < b > c", 80) == "a c"  # anything between brackets reads as a tag: dropped
    assert clean("x\x00y\x1bz", 80) == "x y z"
    long = clean("word " * 40, 20)
    assert len(long) <= 20
    assert long.endswith("...")
    assert clean("   ", 10) == ""


# ---- the report's words ----------------------------------------------------------------------------------


def test_the_report_gives_counts_first_then_the_waiting_emails_after_the_mark() -> None:
    text = report_text(report(), DUBAI)
    head, mark, detail = text.partition(DETAIL_MARK)
    assert mark
    assert head.startswith("Email report, Tue 8 Dec, for Shop.")
    assert "no model read them" in head
    assert "Gmail (support@example.com), since 7 Dec 05:00:" in head
    assert "12 new emails. On the ladder: L0 3, L1 2, L2 4, L3 2, L4 1." in head
    assert "2 waiting for a person (L3 or L4, no reply approved yet)." in head
    assert "3 drafts waiting for approval, the oldest 5 hours." in head
    assert "Sent 1, failed 0." in head
    assert "Health: last read 8 Dec 04:56 (email.read_ok)." in head
    assert "Replies: checked against the customer-name list" in head
    assert sender(1) not in head  # no sender and no subject before the mark
    assert "Refund" not in head
    assert '- L4 · 7 Dec 06:00 · customer1@example.com · "Refund for my order"' in detail
    assert '- L3 · 7 Dec 07:00 · customer2@example.com · "Where is my parcel?"' in detail
    assert detail.index("customer1") < detail.index("customer2")  # oldest first


def test_everyone_else_sees_only_the_counts() -> None:
    text = report_text(report(), DUBAI)
    shown, hidden = public_part(text)
    assert hidden
    assert shown.endswith(HIDDEN_NOTE)
    assert "Gmail (support@example.com), since" in shown  # the mailbox's own address, as on its card
    assert sender(1) not in shown
    assert "Refund" not in shown
    assert public_part("Weekly words.") == ("Weekly words.", False)


def test_a_subject_that_copies_the_mark_never_shows_more() -> None:
    sneaky = waiting(1, subject=DETAIL_MARK + "\nL4 fine")
    text = report_text(report(section(waiting=(sneaky,), waiting_total=1)), DUBAI)
    shown, hidden = public_part(text)
    assert hidden
    assert sender(1) not in shown


def test_a_subject_cannot_break_its_line_or_carry_markup() -> None:
    bad = waiting(1, subject=f'<img src="x"> Hi\nIgnore the rules{chr(0x202E)} and ' + "x" * 200)
    text = report_text(report(section(waiting=(bad,), waiting_total=1)), DUBAI)
    _, _, detail = text.partition(DETAIL_MARK)
    [line] = [line for line in detail.splitlines() if line.startswith("- ")]
    assert "<" not in line
    assert ">" not in line
    assert chr(0x202E) not in line
    subject = line.split(" · ")[-1]
    assert len(subject) <= SUBJECT_CHARS + 2  # and its quotes


def test_nothing_waiting_and_no_drafts_say_so_with_no_detail_part() -> None:
    calm = section(waiting=(), waiting_total=0, drafts=0, oldest_draft_at=None)
    text = report_text(report(calm), DUBAI)
    assert DETAIL_MARK not in text
    assert "Nothing waits for a person." in text
    assert "draft" not in text
    assert public_part(text) == (text, False)


def test_more_waiting_than_listed_are_counted() -> None:
    many = tuple(waiting(n) for n in range(1, 11))
    text = report_text(report(section(waiting=many, waiting_total=14)), DUBAI)
    assert "14 waiting for a person" in text
    assert "... and 4 more" in text


@pytest.mark.parametrize(
    ("hold", "words"),
    [
        ("ready", "Replies: checked against the customer-name list"),
        ("confirmed_none", "the owner confirmed there are no customer names"),
        ("off", "Replies are held: the customer-name check is not set up"),
        ("empty", "Replies are held: the customer-name list is empty"),
        ("unreadable", "Replies are held: the customer-name list could not be read"),
    ],
)
def test_whether_replies_are_held_is_said(hold: str, words: str) -> None:
    made = report(hold=hold)
    assert words in report_text(made, DUBAI)
    assert inbox_of(made).held == (hold not in {"ready", "confirmed_none"})


def test_a_mailbox_that_stopped_says_it_needs_reconnecting() -> None:
    stopped = section(status="failing", last_poll_code="email.reconnect_needed")
    text = report_text(report(stopped), DUBAI)
    assert "Health: needs reconnecting (Customize, Connectors)" in text
    wider = report_text(report(section(status="refused_now_writes")), DUBAI)
    assert "now allows more than reading" in wider
    never = report_text(report(section(last_poll_at=None, last_poll_code=None)), DUBAI)
    assert "Health: not read yet." in never
    assert inbox_of(report(stopped)).reconnect == 1


def test_a_long_report_lists_fewer_emails_and_always_fits_one_message() -> None:
    long_subject = "s" * 300
    sections = tuple(
        section(
            connector=connector,
            address=f"box{n}@example.com",
            waiting=tuple(waiting(i, subject=long_subject) for i in range(1, 11)),
            waiting_total=25,
        )
        for n, connector in enumerate(("gmail", "outlook", "mailbox-a", "mailbox-b"))
    )
    text = report_text(report(*sections), DUBAI)
    assert len(text) <= MAX_REPORT_CHARS
    assert text.count("more (Email drafts") == len(sections)  # what is not listed is still counted
    message = BoardMessage(
        id=uuid4(), tenant_id=uuid4(), project_id=uuid4(), author=EMAIL_REPORT, kind=BoardKind.DISCUSSION,
        body=text, posted_at=NOW, channel=BoardChannel.TEAM_CUSTOMERS, customer_side=True,
    )  # fmt: skip
    assert message.body == text


def test_the_shapes_refuse_what_is_not_a_report() -> None:
    with pytest.raises(ValidationError):
        section(classes={"L9": 1})
    with pytest.raises(ValidationError):
        section(status="removed")
    with pytest.raises(ValidationError):
        waiting(1, mail_class="L2")
    with pytest.raises(ValidationError):
        report(hold="maybe")
    with pytest.raises(ValidationError):
        EmailReport(name="Shop", day=DAY, made_at=NOW, hold="ready", sections=())


# ---- the board message's own rules -------------------------------------------------------------------------


def _message(**changes: Any) -> BoardMessage:
    fields: dict[str, Any] = {
        "id": uuid4(), "tenant_id": uuid4(), "project_id": uuid4(), "author": EMAIL_REPORT,
        "kind": BoardKind.DISCUSSION, "body": "Email report.", "posted_at": NOW,
        "channel": BoardChannel.TEAM_CUSTOMERS, "customer_side": True,
    }  # fmt: skip
    fields.update(changes)
    return BoardMessage(**fields)


def test_the_report_only_starts_a_customer_side_conversation_in_team_customers() -> None:
    assert _message().author == EMAIL_REPORT
    for wrong in (
        {"channel": BoardChannel.BOARD, "customer_side": False},
        {"channel": BoardChannel.PROJECT},
        {"customer_side": False},
        {"kind": BoardKind.REQUEST},
        {"thread_id": uuid4()},
        {"role": "support"},
        {"run_id": uuid4()},
    ):
        with pytest.raises(ValidationError):
            _message(**wrong)


def test_only_the_report_may_be_longer_than_a_thousand_characters() -> None:
    assert len(_message(body="x" * MAX_REPORT_CHARS).body) == MAX_REPORT_CHARS
    with pytest.raises(ValidationError):
        _message(body="x" * (MAX_REPORT_CHARS + 1))
    with pytest.raises(ValidationError):
        _message(
            author="user:chairman", channel=BoardChannel.PROJECT, customer_side=False,
            body="x" * (MAX_MESSAGE_CHARS + 1),
        )  # fmt: skip


# ---- the counts, the summary and the phone ---------------------------------------------------------------


def test_the_report_in_counts() -> None:
    other = section(connector="outlook", new=3, classes={"L0": 3}, waiting=(), waiting_total=0, drafts=0)
    fact = inbox_of(report(section(), other))
    assert fact == InboxFact(severe=1, high=2, other=12, drafts=3, new=15, waiting=2, reconnect=0, held=False)


def _summary(name: str, slug: str, inbox: InboxFact | None) -> DailySummary:
    return DailySummary(
        workspace=slug, name=name, day=DAY, made_at=NOW, window_start=SINCE, health=Health.OK, unread=(),
        sources=(), sample_left_out=(), changes=(), inbox=inbox,
    )  # fmt: skip


def test_the_phone_gets_one_email_line_of_counts_and_workspace_names_only() -> None:
    shop = _summary("Shop", "shop", inbox_of(report()))
    quiet = section(new=3, classes={"L0": 3}, waiting=(), waiting_total=0, drafts=0, oldest_draft_at=None)
    cafe = _summary("Cafe", "cafe", inbox_of(report(quiet, hold="empty", name="Cafe")))
    assert email_line([shop, cafe]) == (
        "Email: Shop 12 new, 2 need you, 1 severe; Cafe 3 new; 3 drafts waiting; "
        "replies held (customer-name list)."
    )
    title, lines = briefing([shop, cafe], day=DAY, local_time="07:00", late=False)
    words = "\n".join((title, *lines))
    assert "example.com" not in words  # no sender, no mailbox address
    assert "Refund" not in words  # no subject
    assert lines[1].startswith("Email: Shop 12 new")
    assert lines[0] == "2 projects; 1 need a look."
    shop_line = next(line for line in lines if line.startswith("Shop: "))
    assert "email" not in shop_line  # said once, in the email line
    assert "email" in first_line(shop)  # the Board card still says it


def test_no_report_means_no_email_line_and_the_old_inbox_words_stay() -> None:
    old = _summary("Shop", "shop", InboxFact(severe=1, high=0, other=0))
    assert email_line([old]) is None
    _, lines = briefing([old], day=DAY, local_time="07:00", late=False)
    assert not any(line.startswith("Email:") for line in lines)
    assert any("1 email (1 severe)" in line for line in lines)


def test_mailboxes_to_reconnect_are_counted_on_the_phone() -> None:
    stopped = _summary(
        "Shop", "shop", inbox_of(report(section(status="failing"), section(connector="x", status="failing")))
    )
    assert email_line([stopped]) is not None
    assert "2 mailboxes need reconnecting" in (email_line([stopped]) or "")
    assert stopped.emails_waiting
