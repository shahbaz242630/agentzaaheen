"""A person's own mark on an email that waited for them (migration 0059; the Email tab, 12 Dec 2026).

:class:`EmailMarks` works in the one workspace of its handle (ADR-039). :meth:`~EmailMarks.mark_group`
marks an email "dealt with" or "not important", **with every other email of its repeat group still
waiting** (:data:`~agentzaaheen.core.store.email_report.REPEAT_KEY`: the same sender and the same subject
but for its numbers, so "Azure alert x 94" leaves the list in one go), and writes its audit entry in the
same transaction. A marked email no longer waits for a person
(:data:`~agentzaaheen.core.store.email_report.WAITING_FOR_A_PERSON`); its class never changes.

The first mark on an email is kept for good (the database grants no UPDATE or DELETE). A mark holds no
words of the email: log lines name only the kind of record, never an address or a subject.
"""

from __future__ import annotations

from collections.abc import Callable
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
_MARK_OF = """
SELECT mark FROM agentzaaheen.email_marks WHERE tenant_id = $1 AND project_id = $2 AND message_id = $3
"""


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

    async def mark_of(self, message_id: UUID) -> EmailMark | None:
        """The mark kept on ``message_id`` here, or ``None``."""
        async with self._scope.connection() as conn:
            found = await conn.fetchval(_MARK_OF, *self._key, message_id)
        return None if found is None else EmailMark(found)


__all__ = ["EmailMark", "EmailMarks"]
