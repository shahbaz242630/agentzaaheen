"""What agents learned in one workspace, each lesson with its evidence (migration 0072; ADR-050 slice 1).

:class:`Lessons` works in the one workspace of its handle (ADR-039):

- :meth:`~Lessons.facts`: every mark of the workspace with the stored facts of its email (class, category,
  rules, sender, List-Id), for the grouping in :mod:`~agentzaaheen.core.store.lesson_groups`;
- :meth:`~Lessons.listed` / :meth:`~Lessons.one`: the lessons, each with its evidence counted (clicks, days,
  emails) and the last time a suggestion of it was taken;
- :meth:`~Lessons.evidence`: the marked emails behind a lesson (sender and subject are ``customer-pii``,
  untrusted: shown as plain text to owners and admins only, never logged);
- :meth:`~Lessons.propose`, :meth:`~Lessons.add_evidence`, :meth:`~Lessons.move`,
  :meth:`~Lessons.suggest_retiring`, :meth:`~Lessons.delete`, :meth:`~Lessons.record_use`: every change
  writes its audit entry in the same transaction (``audit`` gives it);
- :meth:`~Lessons.suggestions`: which waiting emails an ``active`` lesson matches (L3 only, no ``severe.*``
  rule, never the holdout).

Who may do what is the policy layer's (``core.policy.lessons``).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

import asyncpg

from agentzaaheen.core.store.audit import append_in
from agentzaaheen.core.store.connections import AuditBuild
from agentzaaheen.core.store.db import Scoped, require_aware
from agentzaaheen.core.store.email_report import CLASSIFIED
from agentzaaheen.core.store.lesson_groups import (
    KIND,
    Group,
    MarkFact,
    held_out,
    key_of,
    may_suggest,
)

type LessonStatus = Literal["candidate", "active", "set_aside", "off"]
type UseOutcome = Literal["accepted", "dismissed"]
MAX_EVIDENCE = 200  # marked emails shown behind one lesson

_FACTS = """
SELECT k.message_id, k.mark, k.marked_by, k.marked_at, c.class AS mail_class, c.category,
    coalesce(c.rule_ids, ARRAY[]::text[]) AS rule_ids, m.sender, m.list_id
FROM agentzaaheen.email_marks AS k
JOIN agentzaaheen.email_messages AS m
    ON m.tenant_id = k.tenant_id AND m.project_id = k.project_id AND m.id = k.message_id
JOIN agentzaaheen.email_classifications AS c
    ON c.tenant_id = k.tenant_id AND c.project_id = k.project_id AND c.message_id = k.message_id
WHERE k.tenant_id = $1 AND k.project_id = $2
"""
# Each lesson with its evidence counted (marks for an email lesson, corrections for the others), how many
# runs were given it, and the last time it was used (a suggestion taken, or given to a run).
_LESSONS = """
SELECT l.*, e.clicks + w.items AS clicks, e.days + w.days AS days, e.emails, g.runs,
    greatest(
        (SELECT max(u.at) FROM agentzaaheen.lesson_uses AS u
            WHERE u.tenant_id = l.tenant_id AND u.project_id = l.project_id AND u.lesson_id = l.id
                AND u.outcome = 'accepted'),
        g.last_given_at
    ) AS last_used_at
FROM agentzaaheen.lessons AS l
CROSS JOIN LATERAL (
    SELECT count(DISTINCT (x.marked_by, x.marked_at)) AS clicks,
        count(DISTINCT (x.marked_at AT TIME ZONE 'UTC')::date) AS days, count(x.message_id) AS emails
    FROM agentzaaheen.lesson_evidence AS x
    WHERE x.tenant_id = l.tenant_id AND x.project_id = l.project_id AND x.lesson_id = l.id
) AS e
CROSS JOIN LATERAL (
    SELECT count(*) AS items, count(DISTINCT (y.at AT TIME ZONE 'UTC')::date) AS days
    FROM agentzaaheen.lesson_work_evidence AS y
    WHERE y.tenant_id = l.tenant_id AND y.project_id = l.project_id AND y.lesson_id = l.id
) AS w
CROSS JOIN LATERAL (
    SELECT count(*) AS runs, max(z.at) AS last_given_at
    FROM agentzaaheen.lesson_runs AS z
    WHERE z.tenant_id = l.tenant_id AND z.project_id = l.project_id AND z.lesson_id = l.id
) AS g
WHERE l.tenant_id = $1 AND l.project_id = $2 AND ($3::uuid IS NULL OR l.id = $3)
ORDER BY l.proposed_at DESC, l.id
"""
_EVIDENCE = """
SELECT e.message_id, e.marked_at, m.received_at, m.sender, m.subject,
    m.body_blanked_at IS NOT NULL AS body_gone
FROM agentzaaheen.lesson_evidence AS e
JOIN agentzaaheen.email_messages AS m
    ON m.tenant_id = e.tenant_id AND m.project_id = e.project_id AND m.id = e.message_id
WHERE e.tenant_id = $1 AND e.project_id = $2 AND e.lesson_id = $3
ORDER BY e.marked_at DESC, e.message_id
LIMIT $4
"""
_PROPOSE = """
INSERT INTO agentzaaheen.lessons (tenant_id, project_id, id, kind, group_hash, category, rule_ids,
    sender_domain, list_id, text, trust, status, proposed_at, updated_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, 'trusted', 'candidate', $11, $11)
ON CONFLICT (tenant_id, project_id, kind, group_hash) DO NOTHING
RETURNING id
"""
# Evidence is added only for marks that still exist (an Undo may have just taken one back).
_ADD_EVIDENCE = """
INSERT INTO agentzaaheen.lesson_evidence (tenant_id, project_id, lesson_id, message_id, marked_by, marked_at)
SELECT k.tenant_id, k.project_id, $3, k.message_id, k.marked_by, k.marked_at
FROM agentzaaheen.email_marks AS k
WHERE k.tenant_id = $1 AND k.project_id = $2 AND k.message_id = ANY($4::uuid[]) AND k.mark = 'not_important'
ON CONFLICT DO NOTHING
RETURNING message_id
"""
_MOVE = """
UPDATE agentzaaheen.lessons
SET status = $4, decided_by = $5, decided_at = $6, updated_at = $6, text = coalesce($7, text),
    step_up_at = coalesce($9, step_up_at),
    retire_suggested = CASE WHEN $4 = 'active' AND status <> 'active' THEN false ELSE retire_suggested END
WHERE tenant_id = $1 AND project_id = $2 AND id = $3 AND status = ANY($8::text[])
RETURNING id
"""
_BACK_TO_CANDIDATE = """
UPDATE agentzaaheen.lessons SET status = 'candidate', updated_at = $4
WHERE tenant_id = $1 AND project_id = $2 AND id = $3 AND status = 'active'
RETURNING id
"""
_RETIRE = """
UPDATE agentzaaheen.lessons SET retire_suggested = true, updated_at = $4
WHERE tenant_id = $1 AND project_id = $2 AND id = $3 AND status = 'active' AND NOT retire_suggested
RETURNING id
"""
_DELETE = "DELETE FROM agentzaaheen.lessons WHERE tenant_id = $1 AND project_id = $2 AND id = $3 RETURNING id"
# A use counts once per lesson and email, only for an active lesson and an email of this workspace.
_USE = """
INSERT INTO agentzaaheen.lesson_uses (tenant_id, project_id, lesson_id, message_id, outcome, by, at)
SELECT l.tenant_id, l.project_id, l.id, $4, $5, $6, $7
FROM agentzaaheen.lessons AS l
WHERE l.tenant_id = $1 AND l.project_id = $2 AND l.id = $3 AND l.status = 'active'
    AND EXISTS (SELECT 1 FROM agentzaaheen.email_messages AS m
        WHERE m.tenant_id = l.tenant_id AND m.project_id = l.project_id AND m.id = $4)
ON CONFLICT DO NOTHING
RETURNING lesson_id
"""
_COUNT_USE = """
UPDATE agentzaaheen.lessons
SET used = used + $4, helped = helped + $4, contradicted = contradicted + $5, updated_at = $6
WHERE tenant_id = $1 AND project_id = $2 AND id = $3
"""
_PROPOSED_SINCE = """
SELECT count(*) FROM agentzaaheen.lessons
WHERE tenant_id = $1 AND project_id = $2 AND proposed_at >= $3 AND kind <> 'person.taught'
"""
_KEYS_OF = f"""
SELECT m.id, c.class AS mail_class, c.category, coalesce(c.rule_ids, ARRAY[]::text[]) AS rule_ids,
    m.sender, m.list_id
{CLASSIFIED}
WHERE m.tenant_id = $1 AND m.project_id = $2 AND m.id = ANY($3::uuid[])
"""  # nosec B608  # our own fixed SQL pieces joined, never a value


@dataclass(frozen=True)
class Lesson:
    """One lesson, its evidence counted. Its text is our own template's (or a person's edit)."""

    id: UUID
    kind: str
    group_hash: str
    category: str | None  # an email lesson's keys (None for the other kinds)
    rule_ids: tuple[str, ...] | None
    sender_domain: str | None
    list_id: str | None
    text: str
    trust: str
    status: LessonStatus
    used: int
    helped: int
    contradicted: int
    retire_suggested: bool
    proposed_at: datetime
    decided_by: str | None
    decided_at: datetime | None
    clicks: int  # separate clicks behind it
    days: int  # different UTC days of those clicks
    emails: int  # marked emails behind it
    last_used_at: datetime | None = None
    applies_to: str | None = None  # who it is for: role:<id> or task:email_reply (None: an email lesson)
    runs: int = 0  # runs it was given to


@dataclass(frozen=True)
class EvidenceRow:
    """One marked email behind a lesson. Sender and subject are ``customer-pii``: never logged."""

    message_id: UUID
    received_at: datetime
    sender: str
    subject: str
    marked_at: datetime
    body_gone: bool


@dataclass(frozen=True)
class Suggestion:
    """A waiting email an active lesson matches: which lesson, and how many emails like it were marked."""

    lesson_id: UUID
    count: int


def _lesson(row: asyncpg.Record) -> Lesson:
    return Lesson(
        id=row["id"],
        kind=str(row["kind"]),
        group_hash=str(row["group_hash"]),
        category=row["category"],
        rule_ids=None if row["rule_ids"] is None else tuple(row["rule_ids"]),
        sender_domain=row["sender_domain"],
        list_id=row["list_id"],
        text=str(row["text"]),
        trust=str(row["trust"]),
        status=row["status"],
        used=int(row["used"]),
        helped=int(row["helped"]),
        contradicted=int(row["contradicted"]),
        retire_suggested=bool(row["retire_suggested"]),
        proposed_at=row["proposed_at"],
        decided_by=row["decided_by"],
        decided_at=row["decided_at"],
        clicks=int(row["clicks"]),
        days=int(row["days"]),
        emails=int(row["emails"]),
        last_used_at=row["last_used_at"],
        applies_to=row["applies_to"],
        runs=int(row["runs"]),
    )


class Lessons:
    """The lessons of the one workspace of its handle (ADR-039)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def facts(self) -> list[MarkFact]:
        """Every mark here, with its email's class, category, rules, sender domain and List-Id."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_FACTS, *self._key)
        return [
            MarkFact(
                message_id=r["message_id"],
                mail_class=str(r["mail_class"]),
                key=key_of(str(r["category"]), r["rule_ids"], str(r["sender"]), r["list_id"]),
                mark=str(r["mark"]),
                marked_by=str(r["marked_by"]),
                marked_at=r["marked_at"],
            )
            for r in rows
        ]

    async def listed(self) -> list[Lesson]:
        """Every lesson here, the newest proposed first."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_LESSONS, *self._key, None)
        return [_lesson(r) for r in rows]

    async def one(self, lesson_id: UUID) -> Lesson | None:
        """One lesson here, or ``None``."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_LESSONS, *self._key, lesson_id)
        return _lesson(rows[0]) if rows else None

    async def evidence(self, lesson_id: UUID, *, limit: int = MAX_EVIDENCE) -> list[EvidenceRow]:
        """The marked emails behind a lesson, the latest marked first."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_EVIDENCE, *self._key, lesson_id, limit)
        return [
            EvidenceRow(
                message_id=r["message_id"],
                received_at=r["received_at"],
                sender=str(r["sender"]),
                subject=str(r["subject"]),
                marked_at=r["marked_at"],
                body_gone=bool(r["body_gone"]),
            )
            for r in rows
        ]

    async def proposed_since(self, since: datetime) -> int:
        """How many lessons were proposed here since ``since`` (the weekly cap counts them)."""
        require_aware(since)
        async with self._scope.connection() as conn:
            return int(await conn.fetchval(_PROPOSED_SINCE, *self._key, since) or 0)

    async def propose(  # the id, the group, its words, when, and the audit entry
        self, lesson_id: UUID, group: Group, text: str, *, at: datetime, audit: AuditBuild
    ) -> bool:
        """Write a candidate lesson for ``group`` with its evidence; False if the group has one already."""
        require_aware(at)
        key = group.key
        async with self._scope.write("a proposed lesson") as conn:
            made = await conn.fetchval(
                _PROPOSE, *self._key, lesson_id, KIND, key.hash, key.category, list(key.rule_ids),
                key.sender_domain, key.list_id, text, at,
            )  # fmt: skip
            if made is None:
                return False
            await conn.fetch(_ADD_EVIDENCE, *self._key, lesson_id, [f.message_id for f in group.evidence])
            await append_in(conn, self._key[0], audit)
        return True

    async def add_evidence(self, lesson_id: UUID, message_ids: Iterable[UUID]) -> int:
        """Add the marks still kept among ``message_ids`` as evidence (once each); how many were new."""
        ids = list(message_ids)
        if not ids:
            return 0
        async with self._scope.write("a lesson's evidence") as conn:
            return len(await conn.fetch(_ADD_EVIDENCE, *self._key, lesson_id, ids))

    async def move(  # noqa: PLR0913  # which lesson, from and to, who, when, new words, the audit entry
        self,
        lesson_id: UUID,
        *,
        to: LessonStatus,
        allowed_from: Sequence[LessonStatus],
        by: str,
        at: datetime,
        text: str | None = None,
        step_up_at: datetime | None = None,
        audits: Sequence[AuditBuild],
    ) -> bool:
        """Move a lesson to ``to`` if it is in ``allowed_from``, writing ``audits`` with it; False if not.

        ``step_up_at``: the passkey moment, when the decision needed one (an untrusted lesson accepted).
        """
        require_aware(at)
        async with self._scope.write("a decision on a lesson") as conn:
            moved = await conn.fetchval(
                _MOVE, *self._key, lesson_id, to, by, at, text, list(allowed_from), step_up_at
            )
            if moved is None:
                return False
            for audit in audits:
                await append_in(conn, self._key[0], audit)
        return True

    async def back_to_candidate(self, lesson_id: UUID, *, at: datetime, audit: AuditBuild) -> bool:
        """An active lesson whose evidence fell below the threshold waits for a person again (audited)."""
        return await self._flag(_BACK_TO_CANDIDATE, lesson_id, at, audit, "a lesson back to candidate")

    async def suggest_retiring(self, lesson_id: UUID, *, at: datetime, audit: AuditBuild) -> bool:
        """Ask a person to retire an active lesson (once; audited)."""
        return await self._flag(_RETIRE, lesson_id, at, audit, "a lesson to retire")

    async def _flag(self, sql: str, lesson_id: UUID, at: datetime, audit: AuditBuild, record: str) -> bool:
        require_aware(at)
        async with self._scope.write(record) as conn:
            done = await conn.fetchval(sql, *self._key, lesson_id, at)
            if done is None:
                return False
            await append_in(conn, self._key[0], audit)
        return True

    async def delete(self, lesson_id: UUID, *, audit: AuditBuild) -> bool:
        """Delete a lesson with its evidence and uses (audited); False if there was none."""
        async with self._scope.write("a deleted lesson") as conn:
            gone = await conn.fetchval(_DELETE, *self._key, lesson_id)
            if gone is None:
                return False
            await append_in(conn, self._key[0], audit)
        return True

    async def record_use(  # noqa: PLR0913  # which lesson, which email, how it went, who, when, audit
        self,
        lesson_id: UUID,
        message_id: UUID,
        outcome: UseOutcome,
        *,
        by: str,
        at: datetime,
        audit: AuditBuild,
    ) -> bool:
        """Record a suggestion taken or turned down, once per lesson and email, and count it (audited).

        Only an active lesson of this workspace and an email of this workspace; False when nothing was
        recorded (not active, unknown, or recorded already).
        """
        require_aware(at)
        accepted = 1 if outcome == "accepted" else 0
        async with self._scope.write("a lesson's suggestion used") as conn:
            used = await conn.fetchval(_USE, *self._key, lesson_id, message_id, outcome, by, at)
            if used is None:
                return False
            await conn.execute(_COUNT_USE, *self._key, lesson_id, accepted, 1 - accepted, at)
            await append_in(conn, self._key[0], audit)
        return True

    async def suggestions(self, message_ids: Sequence[UUID]) -> dict[UUID, Suggestion]:
        """Which of these emails an active lesson matches (L3 only, no ``severe.*`` rule, no holdout)."""
        asked = [m for m in dict.fromkeys(message_ids) if not held_out(m)]
        if not asked:
            return {}
        active = {
            lesson.group_hash: lesson
            for lesson in await self.listed()
            if lesson.status == "active" and lesson.kind == KIND
        }
        if not active:
            return {}
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_KEYS_OF, *self._key, asked)
        out: dict[UUID, Suggestion] = {}
        for r in rows:
            if not may_suggest(str(r["mail_class"]), r["rule_ids"]):
                continue
            key = key_of(str(r["category"]), r["rule_ids"], str(r["sender"]), r["list_id"])
            lesson = active.get(key.hash)
            if lesson is not None:
                out[r["id"]] = Suggestion(lesson.id, lesson.emails)
        return out


__all__ = ["MAX_EVIDENCE", "EvidenceRow", "Lesson", "LessonStatus", "Lessons", "Suggestion", "UseOutcome"]
