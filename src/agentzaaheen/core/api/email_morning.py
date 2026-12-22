"""Writing the morning email report onto each workspace's message board (the Chairman's ask of 8 Dec 2026).

The morning job (``tools.dashboard_summaries``) calls :meth:`EmailReporting.morning`
for each active workspace while it gathers the daily summaries. For a workspace
with a connected mailbox it:

1. reads, for each mailbox behind the workspace's wall (ADR-039), what
   :class:`~agentzaaheen.core.api.email_report.MailboxSection` holds, since the
   last report written before today (the first report: since the mailbox was
   connected; never more than 30 days back). The emails waiting for a person
   (the briefing's "need you") are counted in the same window as the emails
   read ("new"): an email from last week is not counted again every morning
   (V1-REVIEW item 6, 11 Dec 2026: the count only ever rose);
2. reads whether replies are held (:func:`~agentzaaheen.core.policy.reply_names.reply_names`);
3. reads what the Board decided by itself since that last report, when it is
   switched on there (:func:`~agentzaaheen.core.api.board_digest.read_board_digest`);
4. writes the report into the workspace's own board (``team-customers``, customer
   side) once a day: the check and the write share one transaction under a lock
   (:meth:`~agentzaaheen.core.store.Board.add_email_report`), so "Make today's
   summaries now" never writes it twice; audited as ``board.email_report``
   (counts only);
5. returns the report in counts (:class:`~agentzaaheen.core.api.summary.InboxFact`)
   for the summary and the briefing's email line.

A mailbox that is disconnected, or whose mailbox row is missing, is left out of
the report and the log says why. Each workspace's report holds only its own
mailboxes: one workspace's emails never reach another's board. No model is
asked: everything is read by code from stored fields, never a body.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection
from datetime import date, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from agentzaaheen.core.api.board_digest import read_board_digest
from agentzaaheen.core.api.email_report import (
    HOLDS,
    MAX_MAILBOXES,
    EmailReport,
    MailboxSection,
    WaitingLine,
    inbox_of,
    report_text,
)
from agentzaaheen.core.api.summary import InboxFact
from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Ledger
from agentzaaheen.core.policy.reply_names import ReplyNames
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import (
    EMAIL_REPORT,
    Board,
    BoardChannel,
    BoardKind,
    BoardMessage,
    ConnectionRow,
    Connections,
    Database,
    Scoped,
    WorkspaceRow,
)
from agentzaaheen.core.store.email import EmailMessages, Mailboxes
from agentzaaheen.core.store.email_report import EmailReportRows
from agentzaaheen.core.store.email_triage import EmailTriageRows

LOOKBACK = timedelta(days=30)  # a report never covers more
FIRST_BOARD = timedelta(days=1)  # the first report's Board part: the day before
WRITTEN = "board.email_report_written"
NOT_CONNECTED = "email.not_connected"
NO_MAILBOX = "email.no_mailbox"
_REPORTED = frozenset({"live", "failing", "refused_now_writes"})

Clock = Callable[[], datetime]
NamesNow = Callable[[], Awaitable[ReplyNames]]


class EmailReporting:
    """The morning email report of each workspace with a connected mailbox."""

    def __init__(  # the store, which connectors are mailboxes, the name list's state, the clock
        self,
        db: Database,
        tenant: UUID,
        *,
        connectors: Collection[str],
        names: NamesNow,
        clock: Clock,
    ) -> None:
        self._db = db
        self._tenant = tenant
        self._connectors = frozenset(connectors)
        self._names = names
        self._clock = clock
        self._ledger = Ledger(db, tenant)
        self._log = get_logger("agentzaaheen.email")

    async def morning(
        self, workspace: WorkspaceRow, *, day: date, zone: ZoneInfo, start: datetime
    ) -> InboxFact | None:
        """Write ``day``'s report for ``workspace`` (once) and return it in counts; ``None``: no mailbox.

        ``start`` is when ``day`` began (local midnight): a report written since then is today's,
        and the one before it is where this report's counts start.
        """
        scope = self._db.scoped(self._tenant, workspace.workspace_id)
        rows = [r for r in await Connections(scope).list_for_workspace() if r.connector in self._connectors]
        if not rows:
            return None
        now = self._clock()
        board = Board(scope)
        last = await board.last_email_report(start)
        sections: list[MailboxSection] = []
        for row in rows:
            section = await self._section(scope, workspace, row, last, now)
            if section is not None:
                sections.append(section)
        if not sections:
            return None
        board_since = now - FIRST_BOARD if last is None else max(last, now - LOOKBACK)
        report = EmailReport(
            name=workspace.name,
            day=day,
            made_at=now,
            hold=_hold(await self._names()),
            sections=tuple(sections[:MAX_MAILBOXES]),
            board=await read_board_digest(scope, since=board_since, now=now),
        )
        await self._post(board, workspace, report, zone, start)
        return inbox_of(report)

    async def _section(
        self, scope: Scoped, workspace: WorkspaceRow, row: ConnectionRow, last: datetime | None, now: datetime
    ) -> MailboxSection | None:
        if row.status not in _REPORTED:
            say(self._log, "email_report_section_skipped", workspace=workspace.slug, source=row.connector,
                reason=NOT_CONNECTED)  # fmt: skip
            return None
        mailbox = await Mailboxes(scope).get(row.connector)
        if mailbox is None:
            say(self._log, "email_report_section_skipped", workspace=workspace.slug, source=row.connector,
                reason=NO_MAILBOX)  # fmt: skip
            return None
        floor = now - LOOKBACK
        since = max(last or mailbox.since, mailbox.since, floor)
        # "need you" in the same window as "new": since the last report, never a running total.
        activity = await EmailReportRows(scope).activity(row.connector, since=since, waiting_since=since)
        return MailboxSection(
            connector=row.connector,
            address=mailbox.address,
            since=since,
            new=await EmailMessages(scope).read_since(row.connector, since),
            classes=await EmailTriageRows(scope).counts(since, row.connector),
            waiting=tuple(
                WaitingLine(
                    mail_class=w.mail_class, received_at=w.received_at, sender=w.sender, subject=w.subject
                )
                for w in activity.waiting
            ),
            waiting_total=activity.waiting_total,
            drafts=activity.drafts,
            oldest_draft_at=activity.oldest_draft_at,
            sent=activity.sent,
            failed=activity.failed,
            unsure=activity.unsure,
            status=row.status,
            last_poll_at=mailbox.last_poll_at,
            last_poll_code=mailbox.last_poll_code,
        )

    async def _post(
        self, board: Board, workspace: WorkspaceRow, report: EmailReport, zone: ZoneInfo, start: datetime
    ) -> None:
        message = BoardMessage(
            id=uuid4(),
            tenant_id=self._tenant,
            project_id=workspace.workspace_id,
            author=EMAIL_REPORT,
            kind=BoardKind.DISCUSSION,
            body=report_text(report, zone),
            posted_at=report.made_at,
            channel=BoardChannel.TEAM_CUSTOMERS,
            customer_side=True,
        )
        counts = inbox_of(report)
        if not await board.add_email_report(message, since=start):
            say(self._log, "email_report_kept", workspace=workspace.slug)
            return
        say(self._log, "email_report_written", workspace=workspace.slug, entries=len(report.sections),
            count=counts.new or 0, waiting=counts.waiting, failing=counts.reconnect)  # fmt: skip
        await self._ledger.record(
            AuditDraft(
                at=report.made_at,
                actor=EMAIL_REPORT,
                action="board.email_report",
                outcome=AuditOutcome.INFO,
                reason_code=WRITTEN,
                correlation_id=uuid4(),
                project_id=workspace.workspace_id,
                target_ref=f"board_message:{message.id}",
                details={
                    "workspace": workspace.slug,
                    "mailboxes": len(report.sections),
                    "new": counts.new or 0,
                    "waiting": counts.waiting,
                    "drafts": counts.drafts,
                    "held": counts.held,
                },
            )
        )


def _hold(names: ReplyNames) -> str:
    """The name list's state for the report; one it does not know reads as unreadable (held)."""
    state = names.state.value
    return state if state in HOLDS else "unreadable"


__all__ = ["LOOKBACK", "NOT_CONNECTED", "NO_MAILBOX", "WRITTEN", "EmailReporting"]
