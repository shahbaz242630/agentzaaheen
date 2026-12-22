"""The morning email report, written by code (ADR-045; the Chairman's ask of 8 Dec 2026).

Every morning, with the daily summaries, each workspace with a connected mailbox
gets one report on its own message board. :class:`EmailReport` holds what code
read from the stored emails, never a body, and no model reads or writes any of it:

- per mailbox, since the last report (the first one: since it was connected):
  the emails read, how many sit on each step of the ladder (L0 to L4), the reply
  drafts waiting for approval and how old the oldest is, the sends that went out
  or failed, and how the mailbox stands (last read, needs reconnecting);
- whether replies are held (the customer-name list, :mod:`~agentzaaheen.core.policy.reply_names`);
- what the Board decided by itself since the last report, when it is switched on
  (:mod:`~agentzaaheen.core.api.board_digest`);
- the L3 and L4 emails still waiting for a person, oldest first, at most ten per
  mailbox: class, when it came, the sender's address and the subject cut short.

:func:`report_text` words it. Everything before :data:`DETAIL_MARK` is counts and
our own words (the Board's part under its own :data:`BOARD_MARK`); the waiting
emails come after it. Their senders and subjects are
an outsider's words (``customer-pii``, untrusted): :func:`clean` strips control
and format characters and anything that looks like markup, and the page shows
them as plain text only. :func:`public_part` is what everyone in the workspace
may read; the part after either mark is for owners and admins (as the drafts page).

:func:`inbox_of` turns the report into the summary's :class:`InboxFact`, so the
briefing's email line (counts and workspace names only, for the phone) and the
report always agree.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from datetime import date, datetime
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from agentzaaheen.core.api.board_digest import BoardDigest, digest_text
from agentzaaheen.core.api.summary import InboxFact
from agentzaaheen.core.store import MAX_REPORT_CHARS

MAX_SHOWN = 10  # waiting emails listed per mailbox; the rest are counted
MAX_MAILBOXES = 8
SUBJECT_CHARS = 80
SENDER_CHARS = 60
CLASSES: tuple[str, ...] = ("L0", "L1", "L2", "L3", "L4")
HOLDS: tuple[str, ...] = ("ready", "confirmed_none", "off", "empty", "unreadable")  # ReplyNamesState
# The line that starts the part for owners and admins. Longer than any workspace name (80), and none of
# our own words before it can hold it, so cutting at its first appearance never shows less than meant.
DETAIL_MARK = (
    "Waiting for a person (for owners and admins; the subjects are the senders' own words, not ours):"
)
HIDDEN_NOTE = (
    "Which emails wait, with their senders and subjects, is shown to owners and admins "
    "(Show the waiting emails)."
)
# The line that starts the Board's part, for owners and admins too (ADR-051 decision 9); long for the same
# reason. It comes before DETAIL_MARK, so what everyone may read ends at whichever comes first.
BOARD_MARK = "What the Board decided by itself, and what it left to a person (for owners and admins only):"
BOARD_HIDDEN_NOTE = "What the Board decided by itself is shown to owners and admins."
_TAG = re.compile(r"<[^<>]{0,200}>")
_CODE = r"^[a-z0-9_]+(\.[a-z0-9_]+)*$"
_HOLD_WORDS: dict[str, str] = {
    "ready": "Replies: checked against the customer-name list before anyone can send them.",
    "confirmed_none": "Replies: the owner confirmed there are no customer names to check.",
    "off": "Replies are held: the customer-name check is not set up (Customize, Customer names).",
    "empty": "Replies are held: the customer-name list is empty and nobody confirmed there are none "
    "(Customize, Customer names).",
    "unreadable": "Replies are held: the customer-name list could not be read just now.",
}
_PROVIDERS = {"gmail": "Gmail", "outlook": "Outlook"}


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class WaitingLine(_View):
    """One email waiting for a person. ``sender`` and ``subject`` are an outsider's words: untrusted."""

    mail_class: str = Field(pattern=r"^L[34]$")
    received_at: AwareDatetime
    sender: str = Field(min_length=1, max_length=320)
    subject: str = Field(max_length=2000)


class MailboxSection(_View):
    """One connected mailbox since ``since``: counts, its health, and the emails waiting for a person."""

    connector: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    address: str | None = Field(default=None, max_length=320)  # the mailbox's own address, as on its card
    since: AwareDatetime
    new: int = Field(ge=0)
    classes: dict[str, int]  # L0 to L4
    waiting: tuple[WaitingLine, ...] = Field(default=(), max_length=MAX_SHOWN)
    waiting_total: int = Field(default=0, ge=0)
    drafts: int = Field(default=0, ge=0)
    oldest_draft_at: AwareDatetime | None = None
    sent: int = Field(default=0, ge=0)
    failed: int = Field(default=0, ge=0)
    unsure: int = Field(default=0, ge=0)  # sends not known to have arrived ("maybe")
    status: str = Field(default="live", pattern=r"^(live|failing|refused_now_writes)$")
    last_poll_at: AwareDatetime | None = None
    last_poll_code: str | None = Field(default=None, pattern=_CODE, max_length=80)

    @field_validator("classes")
    @classmethod
    def _ladder(cls, value: dict[str, int]) -> dict[str, int]:
        if not set(value) <= set(CLASSES) or any(n < 0 for n in value.values()):
            raise ValueError("counts by class are L0 to L4, never below 0")
        return value

    @property
    def needs_reconnecting(self) -> bool:
        """The connection stopped and needs the owner to connect it again."""
        return self.status != "live"


class EmailReport(_View):
    """One workspace's morning email report, as code read it."""

    name: str = Field(min_length=1, max_length=80)  # the workspace's name
    day: date
    made_at: AwareDatetime
    hold: str = Field(pattern=r"^(ready|confirmed_none|off|empty|unreadable)$")
    sections: tuple[MailboxSection, ...] = Field(min_length=1, max_length=MAX_MAILBOXES)
    board: BoardDigest | None = None  # the Board is off here, or did nothing: nothing is said

    @property
    def held(self) -> bool:
        """Every reply is held (no usable customer-name list)."""
        return self.hold not in {"ready", "confirmed_none"}


def clean(text: str, limit: int) -> str:
    """An outsider's words made safe to show as one plain line: no control or format characters, no markup.

    Tags are removed, any ``<`` or ``>`` left becomes a space, every Unicode control, format (bidi
    overrides, zero-width), private-use or unassigned character becomes a space, spaces are
    collapsed, and the line is cut to ``limit`` characters with "..." when longer.
    """
    no_tags = _TAG.sub(" ", text)
    plain = "".join(" " if ch in "<>" or unicodedata.category(ch).startswith("C") else ch for ch in no_tags)
    words = " ".join(plain.split())
    if len(words) <= limit:
        return words
    return words[: max(limit - 3, 1)].rstrip() + "..."


def _count(count: int, one: str, many: str | None = None) -> str:
    return f"{count} {one}" if count == 1 else f"{count} {many or one + 's'}"


def _when(at: datetime, zone: ZoneInfo) -> str:
    local = at.astimezone(zone)
    return f"{local.day} {local.strftime('%b %H:%M')}"


def _age(since: datetime, now: datetime) -> str:
    hours = max(int((now - since).total_seconds() // 3600), 0)
    if hours < 1:
        return "under an hour"
    if hours < 48:
        return _count(hours, "hour")
    return _count(hours // 24, "day")


def _mailbox_name(section: MailboxSection) -> str:
    provider = _PROVIDERS.get(section.connector, section.connector)
    return f"{provider} ({clean(section.address, 120)})" if section.address else provider


def _health(section: MailboxSection, zone: ZoneInfo) -> str:
    if section.status == "failing":
        return "Health: needs reconnecting (Customize, Connectors); nothing is read until then."
    if section.status == "refused_now_writes":
        return "Health: stopped: its sign-in now allows more than reading. Connect it again with read only."
    if section.last_poll_at is None:
        return "Health: not read yet."
    code = f" ({section.last_poll_code})" if section.last_poll_code else ""
    return f"Health: last read {_when(section.last_poll_at, zone)}{code}."


def _counts(section: MailboxSection, made_at: datetime, zone: ZoneInfo) -> list[str]:
    ladder = ", ".join(f"{c} {section.classes.get(c, 0)}" for c in CLASSES)
    lines = [
        f"{_mailbox_name(section)}, since {_when(section.since, zone)}:",
        f"{_count(section.new, 'new email')}. On the ladder: {ladder}.",
    ]
    if section.waiting_total:
        lines.append(f"{section.waiting_total} waiting for a person (L3 or L4, no reply approved yet).")
    else:
        lines.append("Nothing waits for a person.")
    if section.drafts:
        oldest = (
            f", the oldest {_age(section.oldest_draft_at, made_at)}"
            if section.oldest_draft_at is not None
            else ""
        )
        lines.append(f"{_count(section.drafts, 'draft')} waiting for approval{oldest}.")
    sends = f"Sent {section.sent}, failed {section.failed}"
    if section.unsure:
        sends += f", {section.unsure} not known to have arrived (check the Sends list)"
    lines.append(sends + ".")
    lines.append(_health(section, zone))
    return lines


def _waiting_lines(section: MailboxSection, shown: int, zone: ZoneInfo) -> list[str]:
    lines = [f"{_mailbox_name(section)}:"]
    for email in section.waiting[:shown]:
        subject = clean(email.subject, SUBJECT_CHARS) or "(no subject)"
        sender = clean(email.sender, SENDER_CHARS)
        lines.append(f'- {email.mail_class} · {_when(email.received_at, zone)} · {sender} · "{subject}"')
    rest = section.waiting_total - min(shown, len(section.waiting))
    if rest > 0:
        lines.append(f"... and {rest} more (Email drafts and the Connectors card).")
    return lines


def _text(report: EmailReport, zone: ZoneInfo, shown: Sequence[int]) -> str:
    when = f"{report.day.strftime('%a')} {report.day.day} {report.day.strftime('%b')}"
    parts = [
        f"Email report, {when}, for {report.name}. Written by code from the stored emails' counts, "
        "senders and subjects; no model read them."
    ]
    for section in report.sections:
        parts.append("\n".join(_counts(section, report.made_at, zone)))
    parts.append(_HOLD_WORDS[report.hold])
    if report.board is not None:
        parts.append(f"{BOARD_MARK}\n{digest_text(report.board, last='email report')}")
    waiting = [
        "\n".join(_waiting_lines(section, n, zone))
        for section, n in zip(report.sections, shown, strict=True)
        if section.waiting_total
    ]
    if waiting:
        parts.append(DETAIL_MARK + "\n" + "\n\n".join(waiting))
    return "\n\n".join(parts)


def report_text(report: EmailReport, zone: ZoneInfo) -> str:
    """The report as one board message, at most :data:`MAX_REPORT_CHARS` characters.

    When it would be longer, fewer waiting emails are listed (the longest list first); the
    rest are still counted.
    """
    shown = [len(s.waiting) for s in report.sections]
    text = _text(report, zone, shown)
    while len(text) > MAX_REPORT_CHARS and any(shown):
        longest = max(range(len(shown)), key=lambda i: shown[i])
        shown[longest] -= 1
        text = _text(report, zone, shown)
    return text[:MAX_REPORT_CHARS]


def public_part(body: str) -> tuple[str, bool]:
    """What everyone in the workspace may read, and whether a part for owners and admins was cut off."""
    notes = [
        note for mark, note in ((BOARD_MARK, BOARD_HIDDEN_NOTE), (DETAIL_MARK, HIDDEN_NOTE)) if mark in body
    ]
    if not notes:
        return body, False
    head = body.partition(BOARD_MARK)[0].partition(DETAIL_MARK)[0]
    return "\n\n".join([head.rstrip(), *notes]), True


def inbox_of(report: EmailReport) -> InboxFact:
    """The report in counts, for the daily summary and the briefing's email line (never any words)."""
    sections = report.sections

    def total(cls: str) -> int:
        return sum(s.classes.get(cls, 0) for s in sections)

    return InboxFact(
        severe=total("L4"),
        high=total("L3"),
        other=total("L0") + total("L1") + total("L2"),
        drafts=sum(s.drafts for s in sections),
        new=sum(s.new for s in sections),
        waiting=sum(s.waiting_total for s in sections),
        reconnect=sum(1 for s in sections if s.needs_reconnecting),
        held=report.held,
    )


__all__ = [
    "BOARD_HIDDEN_NOTE",
    "BOARD_MARK",
    "CLASSES",
    "DETAIL_MARK",
    "HIDDEN_NOTE",
    "HOLDS",
    "MAX_MAILBOXES",
    "MAX_SHOWN",
    "EmailReport",
    "MailboxSection",
    "WaitingLine",
    "clean",
    "inbox_of",
    "public_part",
    "report_text",
]
