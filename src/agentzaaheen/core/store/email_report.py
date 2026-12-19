"""What the morning email report reads about one mailbox (ADR-045; the Chairman's ask of 8 Dec 2026).

:class:`EmailReportRows` works in the one workspace of its handle (ADR-039) and
only reads: the emails on the top two steps of the ladder (L3, L4) still waiting
for a person, the reply drafts waiting for approval, and the sends that ended.
The counts by class and the emails read come from
:class:`~agentzaaheen.core.store.email_triage.EmailTriageRows` and
:class:`~agentzaaheen.core.store.email.EmailMessages`.

An email "waits for a person" (:data:`WAITING_FOR_A_PERSON`, the one
definition: reuse it, never write another) when it is escalated (L3 or L4), no
reply to it was approved (or sent), and nobody marked it "dealt with" or "not
important" (migration 0059, :mod:`~agentzaaheen.core.store.email_marks`): a
draft that was rejected or a send that failed leaves it waiting.
:meth:`EmailReportRows.needs_you` lists them for the Email tab, one row per
repeat group (:data:`REPEAT_KEY`). :meth:`EmailReportRows.waiting_for_a_person`
counts them; the morning report counts only those received since the last
report, the same window as its "new" number (V1-REVIEW item 6, 11 Dec 2026).
Only the subject, the sender's address, the time and the class are read, never
a body. They are ``customer-pii`` and untrusted: never logged.

:meth:`EmailReportRows.recent` lists every stored email of a window, one row per email, the newest
first, with its class (``None``: not classified yet) and its mark if any: the Email tab's "Recent
emails", where an owner or admin may write a reply to any of them (ADR-SEC-002 amendment d), not only
to the ones waiting.

Emails read from a connection's shared mailboxes (ADR-SEC-020) are kept under the same connector, so every
count and list here includes them as they are.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from agentzaaheen.core.store.connections import check_connector
from agentzaaheen.core.store.db import Scoped, require_aware

MAX_RECENT = 100  # emails on the Email tab's "Recent emails" list; the rest are counted
MAX_WAITING_LISTED = 10  # per mailbox: the oldest first; the rest are counted
MAX_NEEDS_YOU = 100  # groups on the Email tab's "Needs you" list; the rest are counted

# An email ``m`` (email_messages) with its class ``c`` (email_classifications) waits for a person: escalated
# (L3 or L4), no reply to it approved or sent, and nobody marked it "dealt with" or "not important" (0059:
# a separate mark, so the class itself never changes). The one definition, for every count of "needs you".
WAITING_FOR_A_PERSON = """c.class IN ('L3', 'L4')
    AND NOT EXISTS (SELECT 1 FROM agentzaaheen.actions AS a
        WHERE a.tenant_id = m.tenant_id AND a.project_id = m.project_id AND a.target_kind = 'email_thread'
            AND a.target_ref = m.id::text AND a.status IN ('approved', 'sent'))
    AND NOT EXISTS (SELECT 1 FROM agentzaaheen.email_marks AS k
        WHERE k.tenant_id = m.tenant_id AND k.project_id = m.project_id AND k.message_id = m.id)"""
# The emails ``m`` with their class ``c``: the FROM every "waits for a person" read starts with.
CLASSIFIED = """FROM agentzaaheen.email_messages AS m
JOIN agentzaaheen.email_classifications AS c
    ON c.tenant_id = m.tenant_id AND c.project_id = m.project_id AND c.message_id = m.id"""
# The emails of one mailbox received since $4 that wait for a person, oldest first.
# ``total`` counts them all before the limit (a window runs before LIMIT).
_WAITING = f"""
SELECT c.class AS mail_class, m.received_at, m.sender, m.subject, count(*) OVER () AS total
{CLASSIFIED}
WHERE m.tenant_id = $1 AND m.project_id = $2 AND m.connector = $3 AND m.received_at >= $4
    AND {WAITING_FOR_A_PERSON}
ORDER BY m.received_at, m.id
LIMIT $5
"""
# Repeats are one item: the same sender and the same subject once its numbers are taken out, so an alert
# sent every 15 minutes ("... at 8:05:15 AM", "... at 7:50:17 AM") counts once (V1-REVIEW item 11).
REPEAT_KEY = r"""(lower(m.sender), regexp_replace(lower(m.subject), '[0-9]+|\m[ap]m\M', '#', 'g'))"""
# How many emails received since $3 wait for a person, in every mailbox of the workspace or in one ($4),
# repeats counted once.
_WAITING_COUNT = f"""
SELECT count(DISTINCT {REPEAT_KEY}) AS waiting
{CLASSIFIED}
WHERE m.tenant_id = $1 AND m.project_id = $2 AND m.received_at >= $3
    AND ($4::text IS NULL OR m.connector = $4)
    AND {WAITING_FOR_A_PERSON}
"""
# Of those (every mailbox, received since $3, repeats once), how many are severe (L4): Home says so.
_SEVERE_WAITING_COUNT = f"""
SELECT count(DISTINCT {REPEAT_KEY}) AS severe
{CLASSIFIED}
WHERE m.tenant_id = $1 AND m.project_id = $2 AND m.received_at >= $3 AND c.class = 'L4'
    AND {WAITING_FOR_A_PERSON}
"""
# The Email tab's "Needs you" list (12 Dec 2026): every email received since $3 that waits for a person, in
# every mailbox, one row per repeat group (:data:`REPEAT_KEY`). Each group shows its highest class and, of
# that class, its newest email (whose rules say why it was flagged); severe first, then the newest.
_NEEDS_YOU = f"""
WITH waiting AS (
    SELECT m.id, m.connector, m.provider_message_id, m.mailbox, m.received_at, m.sender, m.subject,
        c.class AS mail_class, c.category, coalesce(c.rule_ids, ARRAY[]::text[]) AS rule_ids, c.model_outcome,
        {REPEAT_KEY} AS repeat_key
    {CLASSIFIED}
    WHERE m.tenant_id = $1 AND m.project_id = $2 AND m.received_at >= $3
        AND {WAITING_FOR_A_PERSON}
), grouped AS (
    SELECT DISTINCT ON (repeat_key) id, connector, provider_message_id, mailbox, received_at, sender, subject,
        mail_class, category, rule_ids, model_outcome,
        count(*) OVER (PARTITION BY repeat_key) AS repeats,
        max(received_at) OVER (PARTITION BY repeat_key) AS newest_at
    FROM waiting
    ORDER BY repeat_key, mail_class DESC, received_at DESC, id
)
SELECT *, count(*) OVER () AS total FROM grouped
ORDER BY mail_class DESC, newest_at DESC, id
LIMIT $4
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
# The Email tab's "Recent emails" (19 Dec 2026): every stored email received since $3, in every mailbox,
# one row per email (no grouping), the newest first, with its class (NULL: not classified yet) and its
# mark (NULL: none).
_RECENT = """
SELECT m.id, m.connector, m.provider_message_id, m.mailbox, m.received_at, m.sender, m.subject,
    c.class AS mail_class, k.mark, count(*) OVER () AS total
FROM agentzaaheen.email_messages AS m
LEFT JOIN agentzaaheen.email_classifications AS c
    ON c.tenant_id = m.tenant_id AND c.project_id = m.project_id AND c.message_id = m.id
LEFT JOIN agentzaaheen.email_marks AS k
    ON k.tenant_id = m.tenant_id AND k.project_id = m.project_id AND k.message_id = m.id
WHERE m.tenant_id = $1 AND m.project_id = $2 AND m.received_at >= $3
ORDER BY m.received_at DESC, m.id DESC
LIMIT $4
"""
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
class NeedsYouGroup:
    """One row of the Email tab's "Needs you" list: a waiting email, or a group of repeats of it.

    ``message_id`` is the group's newest email of its highest class (marking it marks the whole group);
    its sender and subject are ``customer-pii`` and untrusted: never logged, shown as plain text only.
    ``rule_ids``, ``category`` and ``model_outcome`` are our own codes (why it was flagged).
    """

    message_id: UUID
    connector: str
    provider_message_id: str
    mail_class: str
    received_at: datetime  # the newest email of the group
    sender: str
    subject: str
    category: str
    rule_ids: tuple[str, ...]
    model_outcome: str
    repeats: int  # how many emails the group holds (1: no repeats)
    mailbox: str | None = None  # the shared mailbox it came to (0063, ADR-SEC-020); None: the connected one


@dataclass(frozen=True)
class NeedsYou:
    """The groups shown (at most the limit asked) and how many groups wait in all."""

    groups: tuple[NeedsYouGroup, ...]
    total: int


@dataclass(frozen=True)
class RecentEmail:
    """One row of the Email tab's "Recent emails": one stored email, waiting or not.

    Its sender and subject are ``customer-pii`` and untrusted: never logged, shown as plain text only.
    """

    message_id: UUID
    connector: str
    provider_message_id: str
    received_at: datetime
    sender: str
    subject: str
    mail_class: str | None  # None: not classified yet
    mark: str | None = None  # "dealt_with" or "not_important" when someone marked it (0059)
    mailbox: str | None = None  # the shared mailbox it came to (0063, ADR-SEC-020); None: the connected one


@dataclass(frozen=True)
class Recent:
    """The emails shown (at most the limit asked) and how many were received in the window in all."""

    emails: tuple[RecentEmail, ...]
    total: int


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

    async def waiting_for_a_person(self, *, since: datetime, connector: str | None = None) -> int:
        """How many emails received since ``since`` wait for a person (:data:`WAITING_FOR_A_PERSON`).

        Repeats (:data:`REPEAT_KEY`: same sender, same subject but for its numbers) count once.
        Every mailbox of the workspace, or only ``connector``'s. Counts only: never a sender or a subject.
        """
        require_aware(since)
        name = None if connector is None else check_connector(connector)
        async with self._scope.connection() as conn:
            found = await conn.fetchval(_WAITING_COUNT, *self._key, since, name)
        return int(found or 0)

    async def severe_waiting(self, *, since: datetime) -> int:
        """How many emails waiting for a person (every mailbox, since ``since``, repeats once) are L4."""
        require_aware(since)
        async with self._scope.connection() as conn:
            found = await conn.fetchval(_SEVERE_WAITING_COUNT, *self._key, since)
        return int(found or 0)

    async def needs_you(self, *, since: datetime, limit: int = MAX_NEEDS_YOU) -> NeedsYou:
        """The emails received since ``since`` that wait for a person, one row per repeat group.

        Severe (L4) first, then high (L3); the newest first within each. Every mailbox of the workspace.
        """
        require_aware(since)
        if not 1 <= limit <= MAX_NEEDS_YOU:
            raise ValueError(f"list 1 to {MAX_NEEDS_YOU} groups")
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_NEEDS_YOU, *self._key, since, limit)
        return NeedsYou(
            groups=tuple(
                NeedsYouGroup(
                    message_id=r["id"],
                    connector=str(r["connector"]),
                    provider_message_id=str(r["provider_message_id"]),
                    mail_class=str(r["mail_class"]),
                    received_at=r["newest_at"],
                    sender=str(r["sender"]),
                    subject=str(r["subject"]),
                    category=str(r["category"]),
                    rule_ids=tuple(r["rule_ids"]),
                    model_outcome=str(r["model_outcome"]),
                    repeats=int(r["repeats"]),
                    mailbox=r["mailbox"],
                )
                for r in rows
            ),
            total=int(rows[0]["total"]) if rows else 0,
        )

    async def recent(self, *, since: datetime, limit: int = MAX_RECENT) -> Recent:
        """Every email received since ``since``, every mailbox, one row each, the newest first."""
        require_aware(since)
        if not 1 <= limit <= MAX_RECENT:
            raise ValueError(f"list 1 to {MAX_RECENT} emails")
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_RECENT, *self._key, since, limit)
        return Recent(
            emails=tuple(
                RecentEmail(
                    message_id=r["id"],
                    connector=str(r["connector"]),
                    provider_message_id=str(r["provider_message_id"]),
                    received_at=r["received_at"],
                    sender=str(r["sender"]),
                    subject=str(r["subject"]),
                    mail_class=None if r["mail_class"] is None else str(r["mail_class"]),
                    mark=None if r["mark"] is None else str(r["mark"]),
                    mailbox=r["mailbox"],
                )
                for r in rows
            ),
            total=int(rows[0]["total"]) if rows else 0,
        )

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


__all__ = [
    "CLASSIFIED",
    "MAX_NEEDS_YOU",
    "MAX_RECENT",
    "MAX_WAITING_LISTED",
    "REPEAT_KEY",
    "WAITING_FOR_A_PERSON",
    "EmailReportRows",
    "MailboxActivity",
    "NeedsYou",
    "NeedsYouGroup",
    "Recent",
    "RecentEmail",
    "WaitingRow",
]
