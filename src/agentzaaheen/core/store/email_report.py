"""What the morning email report reads about one mailbox (ADR-045; the Chairman's ask of 8 Dec 2026).

:class:`EmailReportRows` works in the one workspace of its handle (ADR-039) and
only reads: the emails on the top two steps of the ladder (L3, L4) still waiting
for a person, the reply drafts waiting for approval, and the sends that ended.
The counts by class and the emails read come from
:class:`~agentzaaheen.core.store.email_triage.EmailTriageRows` and
:class:`~agentzaaheen.core.store.email.EmailMessages`.

An email "waits for a person" while no reply to it was approved (or sent): a
draft that was rejected or a send that failed leaves it waiting. Only the
subject, the sender's address, the time and the class are read, never a body.
They are ``customer-pii`` and untrusted: never logged.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from agentzaaheen.core.store.connections import check_connector
from agentzaaheen.core.store.db import Scoped, require_aware

MAX_WAITING_LISTED = 10  # per mailbox: the oldest first; the rest are counted

# THE one definition of "an email waits for a person", shared by the morning report and Home's
# Action required: an email of this workspace on the top two steps of the ladder (L3 high, L4 severe)
# with no approved (or sent) reply. ``m`` is the email, ``c`` its classification.
_WAITS_FOR_A_PERSON = """
m.tenant_id = $1 AND m.project_id = $2 AND c.class IN ('L3', 'L4')
    AND NOT EXISTS (SELECT 1 FROM agentzaaheen.actions AS a
        WHERE a.tenant_id = m.tenant_id AND a.project_id = m.project_id AND a.target_kind = 'email_thread'
            AND a.target_ref = m.id::text AND a.status IN ('approved', 'sent'))
"""
_CLASSIFIED = """
FROM agentzaaheen.email_messages AS m
JOIN agentzaaheen.email_classifications AS c
    ON c.tenant_id = m.tenant_id AND c.project_id = m.project_id AND c.message_id = m.id
"""
# The waiting emails of one mailbox received since $4, oldest first.
# ``total`` counts them all before the limit (a window runs before LIMIT).
_WAITING = (
    "SELECT c.class AS mail_class, m.received_at, m.sender, m.subject, count(*) OVER () AS total"
    + _CLASSIFIED
    + "WHERE"
    + _WAITS_FOR_A_PERSON
    + "AND m.connector = $3 AND m.received_at >= $4 ORDER BY m.received_at, m.id LIMIT $5"
)
# How many emails of every mailbox in the workspace, received since $3, wait for a person; how many are L4.
_WAITING_COUNT = (
    "SELECT count(*) AS waiting, count(*) FILTER (WHERE c.class = 'L4') AS severe"
    + _CLASSIFIED
    + "WHERE"
    + _WAITS_FOR_A_PERSON
    + "AND m.received_at >= $3"
)
# Reply drafts of this mailbox's emails still waiting for a person: how many, and since when the oldest.
_DRAFTS = """
SELECT count(*) AS drafts, min(a.created_at) AS oldest
FROM agentzaaheen.actions AS a
JOIN agentzaaheen.email_messages AS m
    ON m.tenant_id = a.tenant_id AND m.project_id = a.project_id AND m.id::text = a.target_ref
WHERE a.tenant_id = $1 AND a.project_id = $2 AND a.status = 'proposed' AND a.target_kind = 'email_thread'
    AND m.connector = $3
"""
# Sends that ended since $4 (sent, failed), and those still not known to have arrived (any time).
_SENDS = """
SELECT
    count(*) FILTER (WHERE state = 'sent' AND finished_at >= $4) AS sent,
    count(*) FILTER (WHERE state = 'failed' AND finished_at >= $4) AS failed,
    count(*) FILTER (WHERE state = 'maybe') AS unsure
FROM agentzaaheen.email_sends WHERE tenant_id = $1 AND project_id = $2 AND connector = $3
"""


@dataclass(frozen=True)
class WaitingRow:
    """One email waiting for a person: its class, when it came, its sender's address and its subject."""

    mail_class: str
    received_at: datetime
    sender: str
    subject: str


@dataclass(frozen=True)
class WaitingCount:
    """How many emails wait for a person in the workspace, every mailbox together, and how many are severe."""

    waiting: int
    severe: int


@dataclass(frozen=True)
class MailboxActivity:
    """What waits in one mailbox, and the sends since a time: references and counts, plus the waiting list."""

    waiting: tuple[WaitingRow, ...]
    waiting_total: int
    drafts: int
    oldest_draft_at: datetime | None
    sent: int
    failed: int
    unsure: int


class EmailReportRows:
    """The report's reads in the one workspace of its handle (ADR-039)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def activity(
        self, connector: str, *, since: datetime, waiting_since: datetime, limit: int = MAX_WAITING_LISTED
    ) -> MailboxActivity:
        """The emails waiting (received since ``waiting_since``), the drafts, and sends since ``since``."""
        require_aware(since)
        require_aware(waiting_since)
        if not 1 <= limit <= MAX_WAITING_LISTED:
            raise ValueError(f"list 1 to {MAX_WAITING_LISTED} emails")
        name = check_connector(connector)
        async with self._scope.connection() as conn:
            waiting = await conn.fetch(_WAITING, *self._key, name, waiting_since, limit)
            # Both are aggregates with no GROUP BY: always exactly one row (0 and NULL when there is nothing).
            drafts = await conn.fetch(_DRAFTS, *self._key, name)
            sends = await conn.fetch(_SENDS, *self._key, name, since)
        [counted], [ended] = drafts, sends
        return MailboxActivity(
            waiting=tuple(
                WaitingRow(
                    mail_class=str(r["mail_class"]),
                    received_at=r["received_at"],
                    sender=str(r["sender"]),
                    subject=str(r["subject"]),
                )
                for r in waiting
            ),
            waiting_total=int(waiting[0]["total"]) if waiting else 0,
            drafts=int(counted["drafts"]),
            oldest_draft_at=counted["oldest"],
            sent=int(ended["sent"]),
            failed=int(ended["failed"]),
            unsure=int(ended["unsure"]),
        )

    async def waiting_count(self, *, since: datetime) -> WaitingCount:
        """How many emails received since ``since`` wait for a person, in every mailbox: counts only."""
        require_aware(since)
        async with self._scope.connection() as conn:
            # An aggregate with no GROUP BY: always exactly one row (zeros when nothing waits).
            [row] = await conn.fetch(_WAITING_COUNT, *self._key, since)
        return WaitingCount(waiting=int(row["waiting"]), severe=int(row["severe"]))


__all__ = ["MAX_WAITING_LISTED", "EmailReportRows", "MailboxActivity", "WaitingCount", "WaitingRow"]
