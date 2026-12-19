"""A person's own mark on an email that waited for them (migration 0059; the Email tab, 12 Dec 2026).

:class:`EmailMarks` works in the one workspace of its handle (ADR-039). :meth:`~EmailMarks.mark_group`
marks an email "dealt with" or "not important", **with every other email of its repeat group still
waiting** (:data:`~agentzaaheen.core.store.email_report.REPEAT_KEY`: the same sender and the same subject
but for its numbers, so "Azure alert x 94" leaves the list in one go), and writes its audit entry in the
same transaction. A marked email no longer waits for a person
(:data:`~agentzaaheen.core.store.email_report.WAITING_FOR_A_PERSON`); its class never changes.

A mark is never rewritten (no UPDATE grant): a second mark on a marked email changes nothing. It can be
**taken back** (migration 0061, the Chairman's Undo of 12 Dec): :meth:`~EmailMarks.unmark_group` deletes the
marks of one click (Undo) or of the group within a window (Unmark), so they wait for a person again;
the audit log keeps the history.
**Mark all** (19 Dec 2026): :meth:`~EmailMarks.mark_all` marks every email of the workspace still waiting that
was received at or before a moment (old ones too, oldest first, at most a cap a call), all with one moment, so
:meth:`~EmailMarks.unmark_click` (Undo) takes back exactly that press; :meth:`~EmailMarks.waiting_before`
counts them first, for the confirm words.
:meth:`~EmailMarks.marked` lists the marked groups for the Email tab's "Marked" view. A mark holds no words
of the email: log lines name only the kind of record, never an address or a subject.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from agentzaaheen.core.store.audit import append_in
from agentzaaheen.core.store.connections import AuditBuild
from agentzaaheen.core.store.db import Scoped, require_aware
from agentzaaheen.core.store.email_report import CLASSIFIED, REPEAT_KEY, WAITING_FOR_A_PERSON


class EmailMark(StrEnum):
    """What the person said about the email. Safe to store, log and show."""

    DEALT_WITH = "dealt_with"
    NOT_IMPORTANT = "not_important"


# Every email of this workspace still waiting for a person in the same repeat group as email $3 (itself
# included, if it still waits) gets the mark; one already marked keeps its first mark.
_MARK_GROUP = f"""
WITH target AS (
    SELECT {REPEAT_KEY} AS repeat_key FROM agentzaaheen.email_messages AS m
    WHERE m.tenant_id = $1 AND m.project_id = $2 AND m.id = $3
)
INSERT INTO agentzaaheen.email_marks (tenant_id, project_id, message_id, mark, marked_by, marked_at)
SELECT m.tenant_id, m.project_id, m.id, $4, $5, $6
{CLASSIFIED}
WHERE m.tenant_id = $1 AND m.project_id = $2
    AND {WAITING_FOR_A_PERSON}
    AND EXISTS (SELECT 1 FROM target AS t WHERE t.repeat_key = {REPEAT_KEY})
ON CONFLICT (tenant_id, project_id, message_id) DO NOTHING
RETURNING message_id
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
# The marks of this workspace on emails in the same repeat group as email $3 (itself included): taken back.
# Undo right after a click names that click ($4 its moment, $5 its person): only the marks that click made.
# Unmark on the "Marked" list names its window ($6): only the marks on the emails that list shows.
_UNMARK_GROUP = f"""
WITH target AS (
    SELECT {REPEAT_KEY} AS repeat_key FROM agentzaaheen.email_messages AS m
    WHERE m.tenant_id = $1 AND m.project_id = $2 AND m.id = $3
)
DELETE FROM agentzaaheen.email_marks AS k
USING agentzaaheen.email_messages AS m
WHERE k.tenant_id = $1 AND k.project_id = $2
    AND m.tenant_id = k.tenant_id AND m.project_id = k.project_id AND m.id = k.message_id
    AND EXISTS (SELECT 1 FROM target AS t WHERE t.repeat_key = {REPEAT_KEY})
    AND ($4::timestamptz IS NULL OR (k.marked_at = $4 AND k.marked_by = $5))
    AND ($6::timestamptz IS NULL OR m.received_at >= $6)
RETURNING k.message_id
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
# The marked emails received since $3, one row per repeat group: the newest mark of the group says which mark,
# who and when; the newest email of the group is the one to unmark (unmarking takes back the whole group).
_MARKED = f"""
WITH marked AS (
    SELECT m.id, m.connector, m.mailbox, m.received_at, m.sender, m.subject, c.class AS mail_class,
        k.mark, k.marked_by, k.marked_at, {REPEAT_KEY} AS repeat_key
    {CLASSIFIED}
    JOIN agentzaaheen.email_marks AS k
        ON k.tenant_id = m.tenant_id AND k.project_id = m.project_id AND k.message_id = m.id
    WHERE m.tenant_id = $1 AND m.project_id = $2 AND m.received_at >= $3
), grouped AS (
    SELECT DISTINCT ON (repeat_key) id, connector, mailbox, sender, subject, mark, marked_by, marked_at,
        max(mail_class) OVER (PARTITION BY repeat_key) AS mail_class,
        max(received_at) OVER (PARTITION BY repeat_key) AS newest_at,
        count(*) OVER (PARTITION BY repeat_key) AS repeats
    FROM marked
    ORDER BY repeat_key, marked_at DESC, received_at DESC, id
)
SELECT *, count(*) OVER () AS total FROM grouped
ORDER BY marked_at DESC, id
LIMIT $4
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
MAX_MARKED = 100  # groups on the "Marked" list; the rest are counted
MAX_MARK_ALL = 5_000  # emails one "Mark all" press marks (the oldest first); it says how many are left
# Mark all: every email of this workspace received at or before $3 that waits for a person, the oldest first,
# at most $7, gets the mark ($4), by $5, at $6 (one moment for the whole press, so Undo names it).
_MARK_ALL = f"""
WITH chosen AS (
    SELECT m.id
    {CLASSIFIED}
    WHERE m.tenant_id = $1 AND m.project_id = $2 AND m.received_at <= $3
        AND {WAITING_FOR_A_PERSON}
    ORDER BY m.received_at, m.id
    LIMIT $7
)
INSERT INTO agentzaaheen.email_marks (tenant_id, project_id, message_id, mark, marked_by, marked_at)
SELECT $1, $2, chosen.id, $4, $5, $6 FROM chosen
ON CONFLICT (tenant_id, project_id, message_id) DO NOTHING
RETURNING message_id
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
# How many emails of this workspace received at or before $3 wait for a person (every one, repeats too):
# in all, received since $4 (the list's window), and severe (L4).
_WAITING_BEFORE = f"""
SELECT count(*) AS total,
    count(*) FILTER (WHERE m.received_at >= $4) AS recent,
    count(*) FILTER (WHERE c.class = 'L4') AS severe
{CLASSIFIED}
WHERE m.tenant_id = $1 AND m.project_id = $2 AND m.received_at <= $3
    AND {WAITING_FOR_A_PERSON}
"""  # nosec B608  # our own fixed SQL pieces joined, never a value
# Undo of one press of one person ($3 its moment, $4 its person): every mark it made, in any group.
_UNMARK_CLICK = """
DELETE FROM agentzaaheen.email_marks
WHERE tenant_id = $1 AND project_id = $2 AND marked_at = $3 AND marked_by = $4
RETURNING message_id
"""
_MARK_OF = """
SELECT mark FROM agentzaaheen.email_marks WHERE tenant_id = $1 AND project_id = $2 AND message_id = $3
"""


@dataclass(frozen=True)
class MarkedGroup:
    """One row of the "Marked" list: a marked email, or a group of its repeats (``repeats`` > 1).

    Its sender and subject are ``customer-pii`` and untrusted: never logged, shown as plain text only.
    """

    message_id: UUID  # the group's newest marked email: unmarking it takes back the whole group
    mail_class: str
    received_at: datetime  # the newest of the group
    sender: str
    subject: str
    mark: EmailMark  # the group's newest mark
    marked_by: str
    marked_at: datetime
    repeats: int
    connector: str = ""  # its mailbox's connector: a reply goes from there (ADR-SEC-002 amendment d)
    mailbox: str | None = None  # the shared mailbox it came to (0063, ADR-SEC-020); None: the connected one


@dataclass(frozen=True)
class AllWaiting:
    """How many emails wait for a person up to a moment: in all, how many are recent, how many severe."""

    total: int
    recent: int  # received within the list's window
    severe: int  # L4

    @property
    def older(self) -> int:
        """Received before the list's window."""
        return self.total - self.recent


@dataclass(frozen=True)
class MarkedAll:
    """What one "Mark all" press did: how many it marked, and how many still wait up to its moment."""

    marked: int
    remaining: int


@dataclass(frozen=True)
class Marked:
    """The groups shown (at most the limit asked) and how many marked groups there are in all."""

    groups: tuple[MarkedGroup, ...]
    total: int


class EmailMarks:
    """The marks of the one workspace of its handle (ADR-039)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def mark_group(
        self,
        message_id: UUID,
        mark: EmailMark,
        *,
        by: str,
        at: datetime,
        audit: Callable[[int], AuditBuild],
    ) -> int:
        """Mark ``message_id`` and the rest of its repeat group still waiting; how many were marked.

        ``audit`` is handed the count and gives the entry written in the same transaction (also when
        nothing was marked: an email of another workspace, or one no longer waiting, marks nothing).
        """
        require_aware(at)
        async with self._scope.write("a person's mark on an email") as conn:
            marked = await conn.fetch(_MARK_GROUP, *self._key, message_id, mark.value, by, at)
            await append_in(conn, self._key[0], audit(len(marked)))
        return len(marked)

    async def unmark_group(
        self,
        message_id: UUID,
        *,
        click: tuple[datetime, str] | None = None,
        since: datetime | None = None,
        audit: Callable[[int], AuditBuild],
    ) -> int:
        """Take back marks in ``message_id``'s repeat group; how many were taken back.

        ``click`` (the moment and the person of one mark, as :meth:`mark_group` was given them): only the
        marks that click made (Undo), never the group's marks of other days. ``since``: only the marks on
        emails received since then (the "Marked" list's window). The emails wait for a person again (their
        class never changed). ``audit`` is handed the count and gives the entry written in the same
        transaction (also when nothing was taken back).
        """
        if click is not None:
            require_aware(click[0])
        if since is not None:
            require_aware(since)
        at, by = click if click is not None else (None, None)
        async with self._scope.write("taking back a person's mark on an email") as conn:
            taken = await conn.fetch(_UNMARK_GROUP, *self._key, message_id, at, by, since)
            await append_in(conn, self._key[0], audit(len(taken)))
        return len(taken)

    async def mark_all(  # noqa: PLR0913  # the mark, up to when, who, when, the cap and the audit entry
        self,
        mark: EmailMark,
        *,
        before: datetime,
        by: str,
        at: datetime,
        limit: int = MAX_MARK_ALL,
        audit: Callable[[MarkedAll], AuditBuild],
    ) -> MarkedAll:
        """Mark every email still waiting that was received at or before ``before`` (oldest first, ``limit``).

        All the marks carry the one moment ``at``: :meth:`unmark_click` with it and ``by`` takes all back.
        ``audit`` is handed what was done and gives the entry written in the same transaction.
        """
        require_aware(before)
        require_aware(at)
        if not 1 <= limit <= MAX_MARK_ALL:
            raise ValueError(f"mark 1 to {MAX_MARK_ALL} emails")
        async with self._scope.write("a person's mark on every waiting email") as conn:
            marked = await conn.fetch(_MARK_ALL, *self._key, before, mark.value, by, at, limit)
            left = await conn.fetchval(_WAITING_BEFORE, *self._key, before, before)  # its first column: all
            done = MarkedAll(marked=len(marked), remaining=int(left or 0))
            await append_in(conn, self._key[0], audit(done))
        return done

    async def waiting_before(self, *, before: datetime, recent_since: datetime) -> AllWaiting:
        """How many emails received at or before ``before`` wait for a person (repeats each count)."""
        require_aware(before)
        require_aware(recent_since)
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(_WAITING_BEFORE, *self._key, before, recent_since)
        if row is None:  # pragma: no cover  # an aggregate with no GROUP BY: always one row
            return AllWaiting(0, 0, 0)
        return AllWaiting(total=int(row["total"]), recent=int(row["recent"]), severe=int(row["severe"]))

    async def unmark_click(self, *, at: datetime, by: str, audit: Callable[[int], AuditBuild]) -> int:
        """Take back every mark of one press (its moment ``at``, its person ``by``); how many came back."""
        require_aware(at)
        async with self._scope.write("taking back one press of marks") as conn:
            taken = await conn.fetch(_UNMARK_CLICK, *self._key, at, by)
            await append_in(conn, self._key[0], audit(len(taken)))
        return len(taken)

    async def marked(self, *, since: datetime, limit: int = MAX_MARKED) -> Marked:
        """The marked emails received since ``since``, one row per repeat group, the latest marked first."""
        require_aware(since)
        if not 1 <= limit <= MAX_MARKED:
            raise ValueError(f"list 1 to {MAX_MARKED} groups")
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_MARKED, *self._key, since, limit)
        return Marked(
            groups=tuple(
                MarkedGroup(
                    message_id=r["id"],
                    mail_class=str(r["mail_class"]),
                    received_at=r["newest_at"],
                    sender=str(r["sender"]),
                    subject=str(r["subject"]),
                    mark=EmailMark(r["mark"]),
                    marked_by=str(r["marked_by"]),
                    marked_at=r["marked_at"],
                    repeats=int(r["repeats"]),
                    connector=str(r["connector"]),
                    mailbox=r["mailbox"],
                )
                for r in rows
            ),
            total=int(rows[0]["total"]) if rows else 0,
        )

    async def mark_of(self, message_id: UUID) -> EmailMark | None:
        """The mark kept on ``message_id`` here, or ``None``."""
        async with self._scope.connection() as conn:
            found = await conn.fetchval(_MARK_OF, *self._key, message_id)
        return None if found is None else EmailMark(found)


__all__ = [
    "MAX_MARKED",
    "MAX_MARK_ALL",
    "AllWaiting",
    "EmailMark",
    "EmailMarks",
    "Marked",
    "MarkedAll",
    "MarkedGroup",
]
