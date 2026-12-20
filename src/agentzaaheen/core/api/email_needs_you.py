"""The Email tab's "Needs you" list, and a person's mark on an email (V1 review, Email tab, 12 Dec 2026).

Both routes sit behind the workspace door and name the person acting, so both are POSTs:

- ``.../emails/needs-you/read``: the emails received in the last :data:`HOME_WAITING_WINDOW` that wait
  for a person (:data:`~agentzaaheen.core.store.email_report.WAITING_FOR_A_PERSON`, the one definition
  Home counts too), one row per repeat group (``REPEAT_KEY``: "Azure alert x 94" is one row), severe
  first. Each row says **why it was flagged in plain words**, written here from our own rule codes,
  never from the email (:func:`why_flagged`), and, when the stored message id makes one, a link that
  opens it in Gmail or Outlook (built by code from the id: never a stored link). Plus today's counts
  (last 24 hours) for the mailbox strip. The senders and subjects are a customer's words
  (``customer-pii``, untrusted): for the workspace's owners and admins only (``READ_EMAIL_DRAFT``, as
  the drafts page and the email report), cleaned of control characters and markup, shown as plain
  text. Anyone else gets ``may_read: false`` and the counts only.
- ``.../emails/{id}/mark``: **Dealt with** or **Not important** (``MARK_EMAIL``, an admin's). The email
  and every other email of its repeat group still waiting leave the list and Home's "Action required"
  (:class:`~agentzaaheen.core.store.email_marks.EmailMarks`). The class never changes. Audited
  (``email.marked``) in the same transaction, with the count and the mark, never an address or a subject;
  a refused mark is audited too. A row an active lesson matches carries ``suggestion`` (ADR-050 slice 1:
  L3 only, no ``severe.*`` rule, never the ~10% holdout; the class never changes); "Mark it" is this mark
  with ``lesson_id``, which records the lesson's use (``lesson.used``).
- ``.../emails/{id}/unmark``: **Undo** / **Unmark** (``MARK_EMAIL``; migration 0061, the Chairman's ask of
  12 Dec). Undo names the click (``marked_at``, as the mark answered it): only that person's marks of that
  moment come back, never the group's marks of other days. Unmark (no ``marked_at``) takes back the group's
  marks on the emails the "Marked" list shows (its window). Those emails wait for a person again.
  Audited (``email.unmarked``) in the same transaction, with the count; a refused one too.
- ``.../emails/mark-all`` (with ``.../mark-all/options`` and ``.../mark-all/undo``): **Mark all as Not
  important** (``MARK_EMAIL_ALL``: an owner's or admin's passkey for exactly that press), every email waiting
  up to the moment the page read the list, old ones too; one Undo takes the whole press back
  (:mod:`~agentzaaheen.core.api.email_mark_all`). The list's read gives the confirm step its numbers
  (``all_waiting``) when the person may (``may_mark_all``).
- ``.../emails/marked/read``: the "Marked" list: the marked emails of the same window, one row per repeat
  group, the latest marked first, with which mark, who and when (owners and admins, as the list).

An email read from one of an Outlook connection's **shared mailboxes** (ADR-SEC-020) says so: its row's
``mailbox`` is that shared address, its link opens it in that mailbox
(``outlook.office365.com/owa/{shared address}/``), and ``shared`` says it came there. ``shared_reply`` is true
when a reply can go from that shared mailbox now (ADR-SEC-002 amendment b: the connection's sender is live and
was added with "Also reply from shared mailboxes", and the mailbox is still listed): the page then offers the
normal reply flow; otherwise it says to reply from Outlook itself.

**Write a reply** (ADR-SEC-002 amendment d): ``may_write`` says the person may write a reply themselves
(``WRITE_EMAIL_REPLY``, an owner's or admin's); a row's ``reply_ready`` says a reply to it could be sent now
(its mailbox's sender is live; for a shared mailbox's email, ``shared_reply``). The page offers "Write a
reply" only when both are true; the draft route (``core.api.email_drafts``) checks the same again. It
is offered on every stored email, not only the waiting ones (19 Dec 2026): the "Marked" list's rows carry
``reply_ready`` too, and ``.../emails/recent/read`` lists every email received in the last
:data:`RECENT_WINDOW`, one row each, the newest first (owners and admins, cleaned as the list, with the same
link), each with ``reply_ready``. One rule decides it for all three lists (:func:`reply_state`).

Log lines name codes and counts only.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, Protocol
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.email_mark_all import (
    BAD_TIME,
    MARKED_ALL,
    NOT_ALLOWED,
    NOTHING_WAITING,
    ONLY_NOT_IMPORTANT,
    AllWaitingOut,
    MarkAll,
    MarkAllIn,
    MarkAllOptionsIn,
    MarkAllResult,
    MarkAllSigner,
    UndoAllIn,
)
from agentzaaheen.core.api.email_report import clean
from agentzaaheen.core.api.emails_waiting import HOME_WAITING_WINDOW
from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import (
    AuditDraft,
    AuditOutcome,
    Channel,
    Ledger,
    Operation,
    Principal,
    authorize,
)
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.sdk.email import shared_mailbox_address
from agentzaaheen.core.store import Database, Scoped, StoreError
from agentzaaheen.core.store.connections import AuditBuild
from agentzaaheen.core.store.email import Mailboxes
from agentzaaheen.core.store.email_marks import EmailMark, EmailMarks, MarkedGroup
from agentzaaheen.core.store.email_report import EmailReportRows, NeedsYouGroup, RecentEmail
from agentzaaheen.core.store.email_sends import EmailSenders
from agentzaaheen.core.store.lessons import Lessons, Suggestion

AUDIT_ACTION = "email.marked"
UNMARK_ACTION = "email.unmarked"
LESSON_USED = "lesson.used"  # "Mark it" on a lesson's suggestion (ADR-050 slice 1)
TODAY = timedelta(hours=24)  # the mailbox strip's "today"
RECENT_WINDOW = timedelta(days=7)  # the "Recent emails" list
SUBJECT_CHARS = 200
SENDER_CHARS = 120
MARKED = "email_marks.marked"
NOTHING = "email_marks.nothing"  # no email of this workspace waits under that id (or it was marked already)
UNMARKED = "email_marks.unmarked"
NOT_MARKED = "email_marks.not_marked"  # no mark of this workspace to take back under that id

# Why an email was flagged, in plain words: our own fixed phrases for the rule ids triage stores (the rule
# ids of ``core.sdk.email_triage``). Rules that sort mail down (``loop.*``) never flag an email.
RULE_WORDS: Mapping[str, str] = {
    "severe.money": "mentions a payment or money",
    "severe.payment_number": "holds what looks like a card or bank number",
    "severe.legal": "mentions a legal matter",
    "severe.complaint": "reads like a complaint",
    "severe.security": "security alert",
    "severe.press": "mentions the press",
    "severe.partnership": "mentions a partnership",
    "severe.threat": "reads like a threat",
    "severe.health_minors": "mentions health or children",
    "severe.attachment": "has an attachment",
    "severe.instructions": "holds text addressed to the AI",
    "severe.auth_failed": "the sender could not be verified",
    "high.vip": "from one of your VIPs",
    "high.urgent": "says it is urgent",
    "high.thread_third": "a long back-and-forth",
    "high.reply_to_differs": "replies would go to a different address",
    "high.language": "not in English",
}
# When no rule explains the class, the model (or its absence) does.
MODEL_WORDS: Mapping[str, str] = {
    "triage.model_answered": "the model thought it important",
    "triage.model_unsure": "the model was not sure, so it waits for you",
    "triage.model_failed": "the model could not read it, so it waits for you",
    "triage.rules_only": "no private model could read it, so it waits for you",
}
_GMAIL_ID = re.compile(r"^[0-9a-f]{1,32}$")
_GRAPH_ID = re.compile(r"^[A-Za-z0-9_-]{1,256}={0,2}$")


def why_flagged(mail_class: str, rule_ids: Sequence[str], model_outcome: str) -> tuple[str, ...]:
    """Why an email waits for a person, in plain words, from our own codes only (never its words).

    The rules that fired first; when none of them asks for the class it has (an L4 with no severe rule,
    an L3 with no rule at all), what the model did (or that no model could read it) says why.
    """
    words = [RULE_WORDS[r] for r in dict.fromkeys(rule_ids) if r in RULE_WORDS]
    severe_rule = any(r.startswith("severe.") and r in RULE_WORDS for r in rule_ids)
    explained = severe_rule if mail_class == "L4" else bool(words)
    if not explained:
        words.append(MODEL_WORDS.get(model_outcome, "the model thought it important"))
    return tuple(words)


def open_link(
    connector: str, provider_message_id: str, address: str | None, shared: str | None = None
) -> str | None:
    """A link that opens the email in its provider's web mail, built from its id; ``None`` when none fits.

    Gmail: the message's hex id in the account of the mailbox's address. Outlook: Graph's id, as Graph's own
    ``webLink`` names it: at outlook.live.com for a personal Microsoft account (hotmail, outlook, live, msn),
    at outlook.office365.com for a work or school mailbox. An email of a shared mailbox (``shared``,
    ADR-SEC-020) opens in that mailbox: ``outlook.office365.com/owa/{shared address}/`` (shared mailboxes are
    work mailboxes only); its address must pass the strict check, else no link.
    """
    if connector == "gmail" and _GMAIL_ID.fullmatch(provider_message_id):
        account = f"?authuser={quote(address, safe='')}" if address else ""
        return f"https://mail.google.com/mail/{account}#all/{provider_message_id}"
    if connector == "outlook" and _GRAPH_ID.fullmatch(provider_message_id):
        item = quote(provider_message_id, safe="")
        tail = f"?ItemID={item}&exvsurl=1&viewmodel=ReadMessageItem"
        if shared is not None:
            box = shared_mailbox_address(shared)
            return None if box != shared or box is None else f"https://outlook.office365.com/owa/{box}/{tail}"
        host = "outlook.live.com" if personal_microsoft(address) else "outlook.office365.com"
        return f"https://{host}/owa/{tail}"
    return None


_PERSONAL_MICROSOFT = frozenset({"hotmail", "outlook", "live", "msn"})


def personal_microsoft(address: str | None) -> bool:
    """Whether the address is a personal Microsoft account's: domain hotmail.*, outlook.*, live.* or msn.*."""
    if not address or "@" not in address:
        return False
    label = address.rpartition("@")[2].split(".", 1)[0]
    return label.casefold() in _PERSONAL_MICROSOFT


_PROVIDER = {"gmail": "Gmail", "outlook": "Outlook"}


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SuggestionOut(_View):
    """An active lesson matches the email (ADR-050 slice 1): which one, and how many like it were marked."""

    lesson_id: UUID
    count: int = Field(ge=0)


class NeedsYouRowOut(_View):
    """One row of the list: a waiting email, or a group of its repeats (``repeats`` > 1)."""

    id: UUID  # the group's newest email of its highest class: marking it marks the group
    mail_class: Literal["L3", "L4"]
    received_at: datetime  # the newest of the group
    sender: str = Field(max_length=SENDER_CHARS)  # a customer's words: plain text only
    subject: str = Field(max_length=SUBJECT_CHARS)  # a customer's words: plain text only
    why: tuple[str, ...]  # our own words
    repeats: int = Field(ge=1)
    provider: str | None  # "Gmail" or "Outlook", where ``open_url`` opens it
    open_url: str | None
    mailbox: str | None = None  # the mailbox's address (a shared one's, if it came there) ``open_url`` opens
    shared: bool = False  # it came to a shared mailbox (ADR-SEC-020)
    shared_reply: bool = False  # a reply can go from that shared mailbox now (ADR-SEC-002 amendment b)
    reply_ready: bool = False  # a reply to it could be sent now: its mailbox has a live sender (amendment d)
    suggestion: SuggestionOut | None = None  # an active lesson matches it (ADR-050): "Likely not important"


class NeedsYouOut(_View):
    """The list as the Email tab shows it."""

    may_read: bool  # owners and admins: the senders and subjects
    may_mark: bool
    may_write: bool = False  # owners and admins: write a reply themselves (ADR-SEC-002 amendment d)
    window_days: int
    waiting_today: int = Field(ge=0)  # received in the last 24 hours, repeats once
    severe_today: int = Field(ge=0)
    total: int = Field(ge=0)  # groups waiting in the window (more than shown when over the limit)
    rows: tuple[NeedsYouRowOut, ...] = ()
    marked: int = 0  # how many emails this mark took off the list (0 on a read)
    unmarked: int = 0  # how many emails an unmark put back on the list (0 on a read)
    marked_at: datetime | None = None  # the moment of this mark: Undo names it to take back only this click
    may_mark_all: bool = False  # owners and admins, with their passkey: Mark all as Not important
    all_waiting: AllWaitingOut | None = None  # what Mark all would take now (for whoever may)


class MarkAllOut(_View):
    """What a Mark all press did, and the list after it."""

    page: NeedsYouOut
    marked: int = Field(ge=0)
    marked_at: datetime | None  # the press's moment: Undo names it to take the whole press back
    remaining: int = Field(ge=0)  # still waiting up to that moment (over the cap a press): press again


class OptionsOut(_View):
    """WebAuthn options for signing one exact press."""

    options: dict[str, Any]


class MarkedRowOut(_View):
    """One row of the "Marked" list: a marked email, or a group of its repeats (``repeats`` > 1)."""

    id: UUID  # the group's newest marked email: unmarking it takes back the whole group
    mail_class: Literal["L3", "L4"]
    received_at: datetime
    sender: str = Field(max_length=SENDER_CHARS)  # a customer's words: plain text only
    subject: str = Field(max_length=SUBJECT_CHARS)  # a customer's words: plain text only
    mark: EmailMark
    marked_by: str = Field(max_length=200)  # our own actor reference ("user:<id>"), never an address
    marked_at: datetime
    repeats: int = Field(ge=1)
    mailbox: str | None = None  # the shared mailbox's address when it came to one (ADR-SEC-020)
    shared: bool = False
    reply_ready: bool = False  # a reply to it could be sent now (ADR-SEC-002 amendment d)


class MarkedOut(_View):
    """The "Marked" list as the Email tab shows it (owners and admins only)."""

    may_read: bool
    may_mark: bool
    may_write: bool = False  # owners and admins: write a reply themselves (ADR-SEC-002 amendment d)
    window_days: int
    total: int = Field(ge=0)
    rows: tuple[MarkedRowOut, ...] = ()


class RecentRowOut(_View):
    """One row of "Recent emails": one stored email of the window, waiting or not."""

    id: UUID
    mail_class: Literal["L0", "L1", "L2", "L3", "L4"] | None  # None: not classified yet
    received_at: datetime
    sender: str = Field(max_length=SENDER_CHARS)  # a customer's words: plain text only
    subject: str = Field(max_length=SUBJECT_CHARS)  # a customer's words: plain text only
    mark: EmailMark | None = None  # someone marked it dealt with or not important
    provider: str | None
    open_url: str | None
    mailbox: str | None = None
    shared: bool = False
    shared_reply: bool = False
    reply_ready: bool = False


class RecentOut(_View):
    """The "Recent emails" list as the Email tab shows it (owners and admins only)."""

    may_read: bool
    may_write: bool = False
    window_days: int
    total: int = Field(ge=0)  # emails received in the window (more than shown when over the limit)
    rows: tuple[RecentRowOut, ...] = ()


@dataclass(frozen=True)
class ReplyState:
    """Where a reply could go now, per connection: the one rule behind every list's ``reply_ready``."""

    addresses: Mapping[str, str | None]  # each connection's own mailbox address
    shared: Mapping[str, frozenset[str]]  # the shared mailboxes a reply can go from now, per connection
    live: frozenset[str]  # the connections whose sender is live

    def shared_reply(self, connector: str, mailbox: str | None) -> bool:
        """A reply can go from that shared mailbox now (ADR-SEC-002 amendment b)."""
        return mailbox is not None and mailbox in self.shared.get(connector, frozenset())

    def ready(self, connector: str, mailbox: str | None) -> bool:
        """A reply to an email of this mailbox could be sent now (amendment d)."""
        return connector in self.live and (mailbox is None or self.shared_reply(connector, mailbox))


async def reply_state(scope: Scoped, emails: Iterable[tuple[str, str | None]]) -> ReplyState:
    """Read, once per connection of ``emails`` (connector, shared mailbox), its address and its sender."""
    found = list(emails)
    mailboxes, senders = Mailboxes(scope), EmailSenders(scope)
    addresses: dict[str, str | None] = {}
    shared: dict[str, frozenset[str]] = {}
    live: set[str] = set()
    for connector in {c for c, _ in found}:
        box = await mailboxes.get(connector)
        addresses[connector] = None if box is None else box.address
        shared[connector] = frozenset()
        sender = await senders.get(connector)
        if sender is None or sender.status != "live":
            continue
        live.add(connector)
        if sender.shared_send and any(c == connector and m is not None for c, m in found):
            shared[connector] = frozenset(row.address for row in await mailboxes.shared(connector))
    return ReplyState(addresses, shared, frozenset(live))


@dataclass(frozen=True)
class MarkResult:
    """How a mark ended (:data:`MARKED`, :data:`NOTHING`, :data:`NOT_ALLOWED`) and how many it took."""

    verdict: str
    marked: int
    at: datetime | None = None  # the moment of the marks made (None when none were)


class MarkIn(_View):
    """The person's mark; ``lesson_id`` when they took a lesson's suggestion ("Mark it", ADR-050)."""

    mark: EmailMark
    lesson_id: UUID | None = None


class UnmarkIn(_View):
    """Undo names its click (``marked_at`` from the mark's answer); Unmark on the list names none."""

    marked_at: datetime | None = None


class EmailNeedsYou(Protocol):
    """The list and the marks (:class:`EmailNeedsYouDesk` in real use)."""

    async def page(self, workspace_id: UUID, principal: Principal) -> NeedsYouOut:
        """The list for an owner or admin; the counts only for anyone else."""
        ...

    async def mark(
        self,
        workspace_id: UUID,
        principal: Principal,
        message_id: UUID,
        mark: EmailMark,
        *,
        lesson_id: UUID | None = None,
    ) -> MarkResult:
        """Mark the email and its repeat group still waiting, if this person may (and record "Mark it")."""
        ...

    async def unmark(
        self, workspace_id: UUID, principal: Principal, message_id: UUID, marked_at: datetime | None
    ) -> MarkResult:
        """Undo one click (``marked_at``), or unmark the group within the window, if this person may."""
        ...

    async def marked(self, workspace_id: UUID, principal: Principal) -> MarkedOut:
        """The marked groups for an owner or admin; nothing for anyone else."""
        ...

    async def mark_all_options(
        self, workspace_id: UUID, principal: Principal, mark: EmailMark, before: datetime
    ) -> tuple[str | None, dict[str, object]]:
        """Options to sign exactly this Mark all press; or why it may not be signed."""
        ...

    async def mark_all(
        self,
        workspace_id: UUID,
        principal: Principal,
        mark: EmailMark,
        before: datetime,
        credential: dict[str, object] | None,
    ) -> MarkAllResult:
        """Mark every email waiting up to ``before``, once signed."""
        ...

    async def undo_mark_all(
        self, workspace_id: UUID, principal: Principal, marked_at: datetime
    ) -> MarkAllResult:
        """Take back every mark of this person's press at ``marked_at``."""
        ...

    async def recent(self, workspace_id: UUID, principal: Principal) -> RecentOut:
        """Every email of the window for an owner or admin; nothing for anyone else."""
        ...


class EmailNeedsYouDesk:
    """One tenant's list and marks, read from its database (opened on first use)."""

    def __init__(
        self,
        database: Callable[[], Awaitable[Database]],
        tenant_id: UUID,
        *,
        clock: Callable[[], datetime],
        passkeys: Callable[[], Awaitable[MarkAllSigner]] | None = None,
    ) -> None:
        self._database = database
        self._tenant = tenant_id
        self._clock = clock
        self._log = get_logger("agentzaaheen.email")
        # Mark all (19 Dec 2026): with no passkeys (the chat's own desk), nobody may mark all.
        self._all = MarkAll(database, tenant_id, passkeys=passkeys, clock=clock, window=HOME_WAITING_WINDOW)

    def _may(self, principal: Principal, operation: Operation) -> bool:
        return authorize(
            principal.role, operation, Channel.DASHBOARD, step_up_at=None, now=self._clock()
        ).allowed

    async def page(self, workspace_id: UUID, principal: Principal) -> NeedsYouOut:
        """The groups waiting in the window, for owners and admins; the counts only for anyone else."""
        db = await self._database()
        scope = db.scoped(self._tenant, workspace_id)
        rows, now = EmailReportRows(scope), self._clock()
        waiting = await rows.waiting_for_a_person(since=now - TODAY)
        severe = await rows.severe_waiting(since=now - TODAY) if waiting else 0
        may_read = self._may(principal, Operation.READ_EMAIL_DRAFT)
        base = NeedsYouOut(
            may_read=may_read,
            may_mark=may_read and self._may(principal, Operation.MARK_EMAIL),
            may_write=may_read and self._may(principal, Operation.WRITE_EMAIL_REPLY),
            window_days=HOME_WAITING_WINDOW.days,
            waiting_today=waiting,
            severe_today=severe,
            total=0,
        )
        if not may_read:
            return base
        if self._all.may(principal, now) and self._all.signs:
            base = base.model_copy(
                update={"may_mark_all": True, "all_waiting": await self._all.counts(scope, now)}
            )
        found = await rows.needs_you(since=now - HOME_WAITING_WINDOW)
        state = await reply_state(scope, ((g.connector, g.mailbox) for g in found.groups))
        hints = await Lessons(scope).suggestions([g.message_id for g in found.groups])
        listed = tuple(_row(g, state, hints.get(g.message_id)) for g in found.groups)
        return base.model_copy(update={"total": found.total, "rows": listed})

    async def mark(
        self,
        workspace_id: UUID,
        principal: Principal,
        message_id: UUID,
        mark: EmailMark,
        *,
        lesson_id: UUID | None = None,
    ) -> MarkResult:
        """Mark the email and the rest of its repeat group still waiting, if this person may (audited).

        With ``lesson_id`` (the person pressed "Mark it" on a lesson's suggestion, ADR-050) a Not important
        mark that took also records the lesson's use, once per email (``lesson.used``, audited).
        """
        now = self._clock()
        db = await self._database()
        ledger = Ledger(db, self._tenant)
        if not self._may(principal, Operation.MARK_EMAIL):
            await ledger.record(
                self._draft(workspace_id, message_id, mark, NOT_ALLOWED, 0, principal.actor, now)
            )
            self._said(workspace_id, NOT_ALLOWED, 0, principal.actor)
            return MarkResult(NOT_ALLOWED, 0)

        def audit(count: int) -> AuditBuild:
            verdict = MARKED if count else NOTHING
            return ledger.chained(
                self._draft(workspace_id, message_id, mark, verdict, count, principal.actor, now)
            )

        scope = db.scoped(self._tenant, workspace_id)
        marked = await EmailMarks(scope).mark_group(message_id, mark, by=principal.actor, at=now, audit=audit)
        verdict = MARKED if marked else NOTHING
        self._said(workspace_id, verdict, marked, principal.actor)
        if lesson_id is not None and marked and mark is EmailMark.NOT_IMPORTANT:
            await self._used(scope, ledger, workspace_id, lesson_id, message_id, principal.actor, now)
        return MarkResult(verdict, marked, now if marked else None)

    async def _used(  # noqa: PLR0913, PLR0917  # where, the ledger, which lesson and email, who, when
        self,
        scope: Scoped,
        ledger: Ledger,
        workspace_id: UUID,
        lesson_id: UUID,
        message_id: UUID,
        actor: str,
        now: datetime,
    ) -> None:
        entry = AuditDraft(
            at=now,
            actor=actor,
            action=LESSON_USED,
            outcome=AuditOutcome.ALLOW,
            reason_code="lesson.done",
            correlation_id=uuid4(),
            project_id=workspace_id,
            target_ref=f"lesson:{lesson_id}",
            details={"message": str(message_id)},
        )
        used = await Lessons(scope).record_use(
            lesson_id, message_id, "accepted", by=actor, at=now, audit=ledger.chained(entry)
        )
        say(self._log, "lesson_used", actor=actor, project_id=str(workspace_id), count=int(used))

    async def unmark(
        self, workspace_id: UUID, principal: Principal, message_id: UUID, marked_at: datetime | None
    ) -> MarkResult:
        """Undo one click of this person's, or unmark the group within the window, if they may (audited)."""
        now = self._clock()
        db = await self._database()
        ledger = Ledger(db, self._tenant)

        def entry(verdict: str, count: int) -> AuditDraft:
            return AuditDraft(
                at=now,
                actor=principal.actor,
                action=UNMARK_ACTION,
                outcome=AuditOutcome.DENY if verdict == NOT_ALLOWED else AuditOutcome.ALLOW,
                reason_code=verdict,
                correlation_id=uuid4(),
                project_id=workspace_id,
                target_ref=f"email_message:{message_id}",
                details={"count": count, "undo": marked_at is not None},
            )

        if not self._may(principal, Operation.MARK_EMAIL):
            await ledger.record(entry(NOT_ALLOWED, 0))
            self._unsaid(workspace_id, NOT_ALLOWED, 0, principal.actor)
            return MarkResult(NOT_ALLOWED, 0)
        taken = await EmailMarks(db.scoped(self._tenant, workspace_id)).unmark_group(
            message_id,
            click=None if marked_at is None else (marked_at, principal.actor),
            since=None if marked_at is not None else now - HOME_WAITING_WINDOW,
            audit=lambda n: ledger.chained(entry(UNMARKED if n else NOT_MARKED, n)),
        )
        verdict = UNMARKED if taken else NOT_MARKED
        self._unsaid(workspace_id, verdict, taken, principal.actor)
        return MarkResult(verdict, taken)

    async def marked(self, workspace_id: UUID, principal: Principal) -> MarkedOut:
        """The marked groups of the window, for owners and admins; nothing for anyone else."""
        may_read = self._may(principal, Operation.READ_EMAIL_DRAFT)
        base = MarkedOut(
            may_read=may_read,
            may_mark=may_read and self._may(principal, Operation.MARK_EMAIL),
            may_write=may_read and self._may(principal, Operation.WRITE_EMAIL_REPLY),
            window_days=HOME_WAITING_WINDOW.days,
            total=0,
        )
        if not may_read:
            return base
        db = await self._database()
        scope = db.scoped(self._tenant, workspace_id)
        found = await EmailMarks(scope).marked(since=self._clock() - HOME_WAITING_WINDOW)
        state = await reply_state(scope, ((g.connector, g.mailbox) for g in found.groups))
        rows = tuple(_marked_row(g, state) for g in found.groups)
        return base.model_copy(update={"total": found.total, "rows": rows})

    async def recent(self, workspace_id: UUID, principal: Principal) -> RecentOut:
        """Every email received in :data:`RECENT_WINDOW`, the newest first, for owners and admins only."""
        may_read = self._may(principal, Operation.READ_EMAIL_DRAFT)
        base = RecentOut(
            may_read=may_read,
            may_write=may_read and self._may(principal, Operation.WRITE_EMAIL_REPLY),
            window_days=RECENT_WINDOW.days,
            total=0,
        )
        if not may_read:
            return base
        db = await self._database()
        scope = db.scoped(self._tenant, workspace_id)
        found = await EmailReportRows(scope).recent(since=self._clock() - RECENT_WINDOW)
        state = await reply_state(scope, ((e.connector, e.mailbox) for e in found.emails))
        rows = tuple(_recent_row(e, state) for e in found.emails)
        return base.model_copy(update={"total": found.total, "rows": rows})

    async def mark_all_options(
        self, workspace_id: UUID, principal: Principal, mark: EmailMark, before: datetime
    ) -> tuple[str | None, dict[str, object]]:
        """Options for this person's own passkey to sign exactly this Mark all press; or why not."""
        return await self._all.options(workspace_id, principal, mark, before)

    async def mark_all(
        self,
        workspace_id: UUID,
        principal: Principal,
        mark: EmailMark,
        before: datetime,
        credential: dict[str, object] | None,
    ) -> MarkAllResult:
        """Mark every email waiting up to ``before`` Not important, once signed (audited)."""
        return await self._all.mark_all(workspace_id, principal, mark, before, credential)

    async def undo_mark_all(
        self, workspace_id: UUID, principal: Principal, marked_at: datetime
    ) -> MarkAllResult:
        """Take back every mark of this person's press at ``marked_at`` (audited)."""
        return await self._all.undo(workspace_id, principal, marked_at)

    def _said(self, workspace_id: UUID, verdict: str, count: int, actor: str) -> None:
        say(
            self._log, "email_marked", actor=actor, count=count, project_id=str(workspace_id), verdict=verdict
        )

    def _unsaid(self, workspace_id: UUID, verdict: str, count: int, actor: str) -> None:
        say(
            self._log,
            "email_unmarked",
            actor=actor,
            count=count,
            project_id=str(workspace_id),
            verdict=verdict,
        )

    @staticmethod
    def _draft(  # noqa: PLR0913, PLR0917  # where, which email, the mark, how it ended, how many, who, when
        workspace_id: UUID,
        message_id: UUID,
        mark: EmailMark,
        verdict: str,
        count: int,
        actor: str,
        now: datetime,
    ) -> AuditDraft:
        return AuditDraft(
            at=now,
            actor=actor,
            action=AUDIT_ACTION,
            outcome=AuditOutcome.DENY if verdict == NOT_ALLOWED else AuditOutcome.ALLOW,
            reason_code=verdict,
            correlation_id=uuid4(),
            project_id=workspace_id,
            target_ref=f"email_message:{message_id}",
            details={"mark": mark.value, "count": count},
        )


def _row(group: NeedsYouGroup, state: ReplyState, hint: Suggestion | None = None) -> NeedsYouRowOut:
    address = state.addresses.get(group.connector)
    url = open_link(group.connector, group.provider_message_id, address, group.mailbox)
    shown = address if group.mailbox is None else group.mailbox
    return NeedsYouRowOut(
        id=group.message_id,
        mail_class="L4" if group.mail_class == "L4" else "L3",
        received_at=group.received_at,
        sender=clean(group.sender, SENDER_CHARS),
        subject=clean(group.subject, SUBJECT_CHARS) or "(no subject)",
        why=why_flagged(group.mail_class, group.rule_ids, group.model_outcome),
        repeats=group.repeats,
        provider=_PROVIDER.get(group.connector) if url else None,
        open_url=url,
        mailbox=shown if url else None,
        shared=group.mailbox is not None,
        shared_reply=state.shared_reply(group.connector, group.mailbox),
        reply_ready=state.ready(group.connector, group.mailbox),
        suggestion=None if hint is None else SuggestionOut(lesson_id=hint.lesson_id, count=hint.count),
    )


type MailClass = Literal["L0", "L1", "L2", "L3", "L4"]
_CLASSES: Mapping[str, MailClass] = {"L0": "L0", "L1": "L1", "L2": "L2", "L3": "L3", "L4": "L4"}
_MARKS = frozenset(m.value for m in EmailMark)


def _recent_row(email: RecentEmail, state: ReplyState) -> RecentRowOut:
    address = state.addresses.get(email.connector)
    url = open_link(email.connector, email.provider_message_id, address, email.mailbox)
    shown = address if email.mailbox is None else email.mailbox
    return RecentRowOut(
        id=email.message_id,
        mail_class=_CLASSES.get(email.mail_class or ""),  # None: not classified yet
        received_at=email.received_at,
        sender=clean(email.sender, SENDER_CHARS),
        subject=clean(email.subject, SUBJECT_CHARS) or "(no subject)",
        mark=EmailMark(email.mark) if email.mark in _MARKS else None,
        provider=_PROVIDER.get(email.connector) if url else None,
        open_url=url,
        mailbox=shown if url else None,
        shared=email.mailbox is not None,
        shared_reply=state.shared_reply(email.connector, email.mailbox),
        reply_ready=state.ready(email.connector, email.mailbox),
    )


def _marked_row(group: MarkedGroup, state: ReplyState) -> MarkedRowOut:
    return MarkedRowOut(
        id=group.message_id,
        mail_class="L4" if group.mail_class == "L4" else "L3",
        received_at=group.received_at,
        sender=clean(group.sender, SENDER_CHARS),
        subject=clean(group.subject, SUBJECT_CHARS) or "(no subject)",
        mark=group.mark,
        marked_by=group.marked_by[:200],
        marked_at=group.marked_at,
        repeats=group.repeats,
        mailbox=group.mailbox,
        shared=group.mailbox is not None,
        reply_ready=state.ready(group.connector, group.mailbox),
    )


# How a refused Mark all press answers: not theirs (403), a wrong ask (400), sign it first or again (409).
_STATUS: Mapping[str, int] = {
    NOT_ALLOWED: 403,
    ONLY_NOT_IMPORTANT: 400,
    BAD_TIME: 400,
}


def email_needs_you_routes(
    app: FastAPI, needs_you: EmailNeedsYou | None, refuse_foreign: Callable[..., Any]
) -> None:
    """The list and mark routes, both behind the workspace door."""
    log = get_logger("agentzaaheen.api")

    def ready() -> EmailNeedsYou:
        if needs_you is None:
            raise HTTPException(status_code=503, detail="email_marks.read_only")
        return needs_you

    async def stored[T](call: Awaitable[T], workspace: str) -> T:
        try:
            return await call
        except StoreError as exc:
            say(log, "email_needs_you_not_read", workspace=workspace, code=exc.code.value)
            raise HTTPException(status_code=503, detail="email_marks.store_unavailable") from None

    @app.post("/api/workspaces/{slug}/emails/needs-you/read", dependencies=[Depends(refuse_foreign)])
    async def read_needs_you(workspace: InWorkspace) -> NeedsYouOut:
        return await stored(ready().page(workspace.workspace_id, acting()), workspace.slug)

    @app.post("/api/workspaces/{slug}/emails/{message_id}/mark", dependencies=[Depends(refuse_foreign)])
    async def mark_email(workspace: InWorkspace, message_id: UUID, marking: MarkIn) -> NeedsYouOut:
        desk, principal = ready(), acting()
        done = await stored(
            desk.mark(
                workspace.workspace_id, principal, message_id, marking.mark, lesson_id=marking.lesson_id
            ),
            workspace.slug,
        )
        if done.verdict == NOT_ALLOWED:
            raise HTTPException(status_code=403, detail=NOT_ALLOWED)
        page = await stored(desk.page(workspace.workspace_id, principal), workspace.slug)
        return page.model_copy(update={"marked": done.marked, "marked_at": done.at})

    @app.post("/api/workspaces/{slug}/emails/mark-all/options", dependencies=[Depends(refuse_foreign)])
    async def mark_all_options(workspace: InWorkspace, asked: MarkAllOptionsIn) -> OptionsOut:
        call = ready().mark_all_options(workspace.workspace_id, acting(), asked.mark, asked.before)
        try:
            refused, options = await stored(call, workspace.slug)
        except PasskeyError as exc:  # e.g. no passkey set up yet
            raise HTTPException(status_code=409, detail=exc.code) from None
        if refused is not None:
            raise HTTPException(status_code=_STATUS.get(refused, 409), detail=refused)
        return OptionsOut(options=options)

    @app.post("/api/workspaces/{slug}/emails/mark-all", dependencies=[Depends(refuse_foreign)])
    async def mark_all(workspace: InWorkspace, asked: MarkAllIn) -> MarkAllOut:
        desk, principal = ready(), acting()
        done = await stored(
            desk.mark_all(workspace.workspace_id, principal, asked.mark, asked.before, asked.credential),
            workspace.slug,
        )
        if done.verdict not in {MARKED_ALL, NOTHING_WAITING}:
            raise HTTPException(status_code=_STATUS.get(done.verdict, 409), detail=done.verdict)
        page = await stored(desk.page(workspace.workspace_id, principal), workspace.slug)
        return MarkAllOut(page=page, marked=done.marked, marked_at=done.at, remaining=done.remaining)

    @app.post("/api/workspaces/{slug}/emails/mark-all/undo", dependencies=[Depends(refuse_foreign)])
    async def undo_mark_all(workspace: InWorkspace, asked: UndoAllIn) -> NeedsYouOut:
        desk, principal = ready(), acting()
        done = await stored(
            desk.undo_mark_all(workspace.workspace_id, principal, asked.marked_at), workspace.slug
        )
        if done.verdict == NOT_ALLOWED:
            raise HTTPException(status_code=403, detail=NOT_ALLOWED)
        page = await stored(desk.page(workspace.workspace_id, principal), workspace.slug)
        return page.model_copy(update={"unmarked": done.marked})

    @app.post("/api/workspaces/{slug}/emails/marked/read", dependencies=[Depends(refuse_foreign)])
    async def read_marked(workspace: InWorkspace) -> MarkedOut:
        return await stored(ready().marked(workspace.workspace_id, acting()), workspace.slug)

    @app.post("/api/workspaces/{slug}/emails/recent/read", dependencies=[Depends(refuse_foreign)])
    async def read_recent(workspace: InWorkspace) -> RecentOut:
        return await stored(ready().recent(workspace.workspace_id, acting()), workspace.slug)

    @app.post("/api/workspaces/{slug}/emails/{message_id}/unmark", dependencies=[Depends(refuse_foreign)])
    async def unmark_email(workspace: InWorkspace, message_id: UUID, unmarking: UnmarkIn) -> NeedsYouOut:
        desk, principal = ready(), acting()
        done = await stored(
            desk.unmark(workspace.workspace_id, principal, message_id, unmarking.marked_at), workspace.slug
        )
        if done.verdict == NOT_ALLOWED:
            raise HTTPException(status_code=403, detail=NOT_ALLOWED)
        page = await stored(desk.page(workspace.workspace_id, principal), workspace.slug)
        return page.model_copy(update={"unmarked": done.marked})


__all__ = [
    "AUDIT_ACTION",
    "MODEL_WORDS",
    "NOT_ALLOWED",
    "RECENT_WINDOW",
    "RULE_WORDS",
    "UNMARK_ACTION",
    "EmailNeedsYou",
    "EmailNeedsYouDesk",
    "MarkAllOut",
    "MarkIn",
    "MarkResult",
    "MarkedOut",
    "MarkedRowOut",
    "NeedsYouOut",
    "NeedsYouRowOut",
    "RecentOut",
    "RecentRowOut",
    "ReplyState",
    "SuggestionOut",
    "UnmarkIn",
    "email_needs_you_routes",
    "open_link",
    "personal_microsoft",
    "reply_state",
    "why_flagged",
]
