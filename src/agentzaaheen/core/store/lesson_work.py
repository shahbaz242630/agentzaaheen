"""Lessons from agents' corrected work in one workspace (migration 0073; ADR-050 slice 2).

:class:`LessonWork` works in the one workspace of its handle (ADR-039):

- :meth:`~LessonWork.facts`: every decision on an agent's draft (edited, rejected with no replacement,
  approved without an edit) and on a run's result, a chain's or a single agent's scheduled one (sent back
  by the reviewer, set aside, accepted; one fact a run at most), by ids only,
  for the grouping in :mod:`~agentzaaheen.core.store.work_groups`. A person's own reply draft
  is never one; a chat's reply is for ``task:email_reply``;
- :meth:`~LessonWork.propose`, :meth:`~LessonWork.add_evidence`, :meth:`~LessonWork.teach`: candidates from
  a group, the corrections behind them (``lesson_work_evidence``), and a person's own lesson; each change
  writes its audit entry in the same transaction;
- :meth:`~LessonWork.evidence`: the corrections behind a lesson with the words a person needs to judge it
  (the draft before and after an edit, a rejected draft, a reviewer's points). They are customer and model
  words: shown as plain text to owners and admins only, never logged;
- :meth:`~LessonWork.active_for` and :meth:`~LessonWork.give`: the active lessons for one role (or the
  chat's email replies), and which of them a run was given (``lesson_runs``, ``used += 1``, audited);
- :meth:`~LessonWork.uncounted` and :meth:`~LessonWork.count`: how a run that was given lessons went
  (helped or contradicted), counted once per lesson and run.

**What the Board sent back may suggest a lesson; only a person makes it one, and only a person's decision
grades one** (ADR-051 decision 10 and amendment 2):

- a run with a round the Board sent back, or finished itself, is one correction by the reviewer, whoever
  accepted it later. The Board accepting a ready result says nothing: no fact at all;
- a decision by a ``system:`` actor never contradicts a lesson and never counts as "helped". Nor does a person
  accepting the Board's own version of a result: those are not the agent's words.

A result that may hold customer data is never sent to the reviewer, so it has no points; a review that was
skipped gives none here either, whatever its row says.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID

import asyncpg

from agentzaaheen.core.store.audit import append_in
from agentzaaheen.core.store.board_fixes import VERSION_FAILED
from agentzaaheen.core.store.connections import AuditBuild
from agentzaaheen.core.store.db import Connection, Scoped, require_aware
from agentzaaheen.core.store.work_groups import (
    EMAIL_REPLY,
    PERSON_TAUGHT,
    REVIEWER,
    ROLE_PREFIX,
    Outcome,
    WorkFact,
    WorkGroup,
    agent_target,
)

type Effect = Literal["helped", "contradicted"]
type WorkKind = Literal["edit", "reject", "review"]
MAX_WORDS = 1_000  # characters of a draft shown in the evidence
MAX_EVIDENCE = 200  # corrections shown behind one lesson
MAX_ACTIVE = 50  # active lessons read for one role at most (5 are given)
UNKNOWN_PERSON = "unknown"  # who decided, when the record does not say
SENT_BACK_VERDICTS = ("needs_changes", "do_not_use")

# An agent's original draft (never an edit) and what became of it. Who it is for: the chat's reply
# (no run, "via": "chat") is task:email_reply; a run's draft is its agent's role (from the run's start,
# or for a run older than starts its agent). A person's own reply names no run and is not via the chat.
_DRAFT_FACTS = f"""
SELECT a.id, a.target_kind, a.status, a.approved_by, a.approved_at, a.finished_at,
    b.id AS edit_id, b.payload ->> 'edited_by' AS edited_by,  -- an edit's moment: the original's rejection
    CASE WHEN a.run_id IS NULL THEN '{EMAIL_REPLY}'
        ELSE '{ROLE_PREFIX}' || coalesce(s.role_id, g.role_id) END AS applies_to,
    (SELECT l.actor FROM agentzaaheen.audit_log AS l
        WHERE l.tenant_id = a.tenant_id AND l.project_id = a.project_id AND l.target_ref = 'action:' || a.id
            AND l.action IN ('proposal.reject', 'email.proposal_rejected') AND l.outcome = 'allow'
        ORDER BY l.seq DESC LIMIT 1) AS rejected_by
FROM agentzaaheen.actions AS a
LEFT JOIN agentzaaheen.actions AS b
    ON b.tenant_id = a.tenant_id AND b.project_id = a.project_id AND b.replaces_action_id = a.id
LEFT JOIN agentzaaheen.run_starts AS s
    ON s.tenant_id = a.tenant_id AND s.project_id = a.project_id AND s.run_id = a.run_id
LEFT JOIN agentzaaheen.runs AS r
    ON r.tenant_id = a.tenant_id AND r.project_id = a.project_id AND r.id = a.run_id
LEFT JOIN agentzaaheen.agents AS g
    ON g.tenant_id = r.tenant_id AND g.project_id = r.project_id AND g.agent_id::text = r.agent
WHERE a.tenant_id = $1 AND a.project_id = $2 AND a.replaces_action_id IS NULL
    AND (a.run_id IS NOT NULL OR a.payload ->> 'via' = 'chat')
    AND (a.run_id IS NULL OR coalesce(s.role_id, g.role_id) IS NOT NULL)
    AND (b.id IS NOT NULL OR a.status IN ('rejected', 'approved', 'sent', 'failed'))
"""  # noqa: S608  # nosec B608  # our own fixed words joined, never a value
# One row a run (a chain's, or a single agent's scheduled result): its newest round the reviewer wanted
# changed, one with points first (a later "ready" round's remark is no correction), or its newest round when
# there is none; for the agent of that round's task. ``sent_back``: the Board sent any of its rounds back,
# or finished it itself. ``decision`` is a person's only. A run the Board just accepted, or one still
# waiting that the reviewer called ready, is left out: it says nothing.
_RESULT_FACTS = """
SELECT r.* FROM (
    SELECT DISTINCT ON (w.chain_run) w.review_id, w.chain_id, w.agent_id, w.verdict, w.points, w.created_at,
        CASE WHEN w.decided_by LIKE 'system:%' THEN NULL ELSE w.decision END AS decision,
        w.decided_by, w.decided_at, w.sent_back, g.role_id
    FROM (
        SELECT v.tenant_id, v.project_id, v.review_id, v.chain_id, v.agent_id, v.chain_run, v.last_task,
            v.round, v.verdict, v.created_at, v.decision, v.decided_by, v.decided_at,
            CASE WHEN v.skipped IS NULL THEN v.points ELSE '{}' END AS points,  -- e.g. customer data
            coalesce(bool_or(v.decision IN ('sent_back', 'fixed')) OVER (PARTITION BY v.chain_run), false)
                AS sent_back
        FROM agentzaaheen.chain_reviews AS v
        WHERE v.tenant_id = $1 AND v.project_id = $2
    ) AS w
    JOIN agentzaaheen.agent_tasks AS t
        ON t.tenant_id = w.tenant_id AND t.project_id = w.project_id AND t.task_id = w.last_task
    JOIN agentzaaheen.agents AS g
        ON g.tenant_id = t.tenant_id AND g.project_id = t.project_id AND g.agent_id = t.agent_id
    ORDER BY w.chain_run, (w.verdict IN ('needs_changes', 'do_not_use')) IS TRUE DESC,
        cardinality(w.points) > 0 DESC, w.round DESC
) AS r
WHERE r.sent_back OR r.decision IS NOT NULL OR r.verdict IN ('needs_changes', 'do_not_use')
"""
_CHAIN_NAMES = "SELECT chain_id, name FROM agentzaaheen.agent_chains WHERE tenant_id = $1 AND project_id = $2"
_ROLES = "SELECT DISTINCT role_id FROM agentzaaheen.agents WHERE tenant_id = $1 AND project_id = $2"
_PROPOSE = """
INSERT INTO agentzaaheen.lessons (tenant_id, project_id, id, kind, group_hash, applies_to, text, trust,
    status, proposed_at, updated_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, 'candidate', $9, $9)
ON CONFLICT (tenant_id, project_id, kind, group_hash) DO NOTHING
RETURNING id
"""
_TEACH = """
INSERT INTO agentzaaheen.lessons (tenant_id, project_id, id, kind, group_hash, applies_to, text, trust,
    status, proposed_at, decided_by, decided_at, updated_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, 'trusted', 'active', $8, $9, $8, $8)
"""
# Evidence is added only for proposals and reviews of this workspace (the foreign keys hold it too).
_ADD_EVIDENCE = """
INSERT INTO agentzaaheen.lesson_work_evidence (tenant_id, project_id, lesson_id, action_id, review_id, by, at)
SELECT $1, $2, $3, item.action_id, item.review_id, item.by, item.at
FROM unnest($4::uuid[], $5::uuid[], $6::text[], $7::timestamptz[]) AS item (action_id, review_id, by, at)
ON CONFLICT DO NOTHING
RETURNING lesson_id
"""
# A run is one correction: its evidence is one round's review, so a newer round takes an older one's place.
_OTHER_ROUNDS = """
DELETE FROM agentzaaheen.lesson_work_evidence AS w
USING agentzaaheen.chain_reviews AS old, agentzaaheen.chain_reviews AS kept
WHERE w.tenant_id = $1 AND w.project_id = $2 AND w.lesson_id = $3
    AND old.tenant_id = w.tenant_id AND old.project_id = w.project_id AND old.review_id = w.review_id
    AND kept.tenant_id = w.tenant_id AND kept.project_id = w.project_id AND kept.review_id = ANY($4::uuid[])
    AND kept.chain_run = old.chain_run AND kept.review_id <> old.review_id
"""
_EVIDENCE = """
SELECT w.action_id, w.review_id, w.by, w.at,
    left(coalesce(a.payload ->> 'body', a.payload::text), $5) AS before,
    left(coalesce(b.payload ->> 'body', b.payload::text), $5) AS after,
    b.id IS NOT NULL AS edited, v.points, v.verdict, v.decision
FROM agentzaaheen.lesson_work_evidence AS w
LEFT JOIN agentzaaheen.actions AS a
    ON a.tenant_id = w.tenant_id AND a.project_id = w.project_id AND a.id = w.action_id
LEFT JOIN agentzaaheen.actions AS b
    ON b.tenant_id = w.tenant_id AND b.project_id = w.project_id AND b.replaces_action_id = w.action_id
LEFT JOIN agentzaaheen.chain_reviews AS v
    ON v.tenant_id = w.tenant_id AND v.project_id = w.project_id AND v.review_id = w.review_id
WHERE w.tenant_id = $1 AND w.project_id = $2 AND w.lesson_id = $3
ORDER BY w.at DESC, coalesce(w.action_id, w.review_id)
LIMIT $4
"""
_ACTIVE_FOR = """
SELECT id, kind, text, trust, helped, contradicted, coalesce(decided_at, proposed_at) AS since
FROM agentzaaheen.lessons
WHERE tenant_id = $1 AND project_id = $2 AND applies_to = $3 AND status = 'active'
ORDER BY since DESC, id
LIMIT $4
"""
# Given once per lesson and run, only while the lesson is still active; each one given counts a use.
_GIVE = """
INSERT INTO agentzaaheen.lesson_runs (tenant_id, project_id, lesson_id, run_id, at)
SELECT l.tenant_id, l.project_id, l.id, $4, $5
FROM agentzaaheen.lessons AS l
WHERE l.tenant_id = $1 AND l.project_id = $2 AND l.id = $3 AND l.status = 'active'
ON CONFLICT DO NOTHING
RETURNING lesson_id
"""
_USED = """
UPDATE agentzaaheen.lessons SET used = used + 1, updated_at = $4
WHERE tenant_id = $1 AND project_id = $2 AND id = $3
"""
# Runs given lessons and not counted yet, with how their work went so far. A result's decision counts only
# when a person made it, about the agent's words: accepting the Board's own version (one with words that did
# not fail its checks, as ``ChainResult.boards_words`` says) tells nothing about the agent's work.
_UNCOUNTED = f"""
SELECT n.lesson_id, n.run_id,
    count(a.id) FILTER (WHERE a.status = 'rejected' OR b.id IS NOT NULL) AS corrected,
    count(a.id) FILTER (WHERE a.status IN ('approved', 'sent', 'failed')) AS approved,
    count(a.id) FILTER (WHERE a.status = 'proposed' AND b.id IS NULL) AS waiting,
    (SELECT v.decision FROM agentzaaheen.agent_tasks AS t
        JOIN agentzaaheen.chain_reviews AS v
            ON v.tenant_id = t.tenant_id AND v.project_id = t.project_id AND v.last_task = t.task_id
        WHERE t.tenant_id = n.tenant_id AND t.project_id = n.project_id AND t.run_id = n.run_id
            AND v.decision IS NOT NULL AND v.decided_by NOT LIKE 'system:%'
            AND NOT (v.decision = 'accepted' AND EXISTS (SELECT 1 FROM agentzaaheen.board_fixes AS f
                WHERE f.tenant_id = v.tenant_id AND f.project_id = v.project_id AND f.review_id = v.review_id
                    AND f.title IS NOT NULL AND f.refused IS DISTINCT FROM '{VERSION_FAILED}'))
        LIMIT 1) AS decision
FROM agentzaaheen.lesson_runs AS n
LEFT JOIN agentzaaheen.actions AS a
    ON a.tenant_id = n.tenant_id AND a.project_id = n.project_id AND a.run_id = n.run_id
        AND a.replaces_action_id IS NULL
LEFT JOIN agentzaaheen.actions AS b
    ON b.tenant_id = a.tenant_id AND b.project_id = a.project_id AND b.replaces_action_id = a.id
WHERE n.tenant_id = $1 AND n.project_id = $2 AND n.outcome IS NULL
GROUP BY n.tenant_id, n.project_id, n.lesson_id, n.run_id
"""  # noqa: S608  # nosec B608  # our own fixed code joined, never a value
_COUNT = """
UPDATE agentzaaheen.lesson_runs SET outcome = $5, counted_at = $6
WHERE tenant_id = $1 AND project_id = $2 AND lesson_id = $3 AND run_id = $4 AND outcome IS NULL
RETURNING lesson_id
"""
_COUNT_LESSON = """
UPDATE agentzaaheen.lessons
SET helped = helped + $4, contradicted = contradicted + $5, updated_at = $6
WHERE tenant_id = $1 AND project_id = $2 AND id = $3
"""


@dataclass(frozen=True)
class ActiveLesson:
    """An active lesson a role (or the chat's replies) may be given; ``trust`` says whose words it holds."""

    id: UUID
    kind: str
    text: str
    trust: str
    helped: int
    contradicted: int
    since: datetime  # accepted (or taught) at


@dataclass(frozen=True)
class WorkItem:
    """One correction behind a lesson. ``before``, ``after`` and ``points`` are customer or model words."""

    kind: WorkKind
    at: datetime
    by: str
    before: str | None = field(default=None, repr=False)
    after: str | None = field(default=None, repr=False)
    points: tuple[str, ...] = field(default=(), repr=False)
    verdict: str | None = None  # needs_changes, do_not_use or set_aside (results)


@dataclass(frozen=True)
class RunSoFar:
    """How the work of one run that was given one lesson went so far."""

    lesson_id: UUID
    run_id: UUID
    corrected: int  # its drafts edited or turned down
    approved: int  # its drafts approved without an edit
    waiting: int  # its drafts still waiting for a person
    decision: str | None  # a person's on its result (a chain's last step, or a scheduled one's), if any

    @property
    def effect(self) -> Effect | None:
        """Helped or contradicted, once it is known; ``None`` while it is not (or it made nothing)."""
        if self.decision is not None:
            return "helped" if self.decision == "accepted" else "contradicted"
        if self.corrected:
            return "contradicted"
        return "helped" if self.approved and not self.waiting else None


def _draft_fact(row: asyncpg.Record) -> WorkFact:
    action_id, applies_to, target = row["id"], str(row["applies_to"]), str(row["target_kind"])
    if row["edit_id"] is not None:
        outcome, by, at = Outcome.EDITED, row["edited_by"], row["finished_at"]
    elif row["status"] == "rejected":
        outcome, by, at = Outcome.REJECTED, row["rejected_by"], row["finished_at"]
    else:
        approver = row["approved_by"]
        by = None if approver is None else f"user:{approver}"
        outcome, at = Outcome.APPROVED, row["approved_at"]
    return WorkFact(action_id, None, applies_to, target, outcome, by or UNKNOWN_PERSON, at)


def _result_fact(row: asyncpg.Record) -> WorkFact:
    if row["sent_back"]:  # whoever decided the run in the end
        outcome, by, at = Outcome.SENT_BACK, REVIEWER, row["created_at"]
    elif row["decision"] == "accepted":
        outcome, by, at = Outcome.ACCEPTED, str(row["decided_by"]), row["decided_at"]
    elif row["decision"] == "set_aside":
        outcome, by, at = Outcome.SENT_BACK, str(row["decided_by"]), row["decided_at"]
    else:
        outcome, by, at = Outcome.SENT_BACK, REVIEWER, row["created_at"]
    applies_to = f"{ROLE_PREFIX}{row['role_id']}"
    target = agent_target(row["agent_id"]) if row["chain_id"] is None else str(row["chain_id"])
    return WorkFact(None, row["review_id"], applies_to, target, outcome, by, at, tuple(row["points"]))


def _active(r: asyncpg.Record) -> ActiveLesson:
    return ActiveLesson(
        r["id"], str(r["kind"]), str(r["text"]), str(r["trust"]), int(r["helped"]), int(r["contradicted"]),
        r["since"],
    )  # fmt: skip


def _so_far(r: asyncpg.Record) -> RunSoFar:
    return RunSoFar(
        r["lesson_id"], r["run_id"], int(r["corrected"]), int(r["approved"]), int(r["waiting"]), r["decision"]
    )


def review_verdict(decision: str | None, verdict: str | None) -> str | None:
    """What a correction of a result says: a person's set-aside first, else the reviewer's verdict."""
    if decision == "set_aside":
        return "set_aside"
    return verdict if verdict in SENT_BACK_VERDICTS else None


def _work_item(row: asyncpg.Record) -> WorkItem:
    at, by = row["at"], str(row["by"])
    if row["review_id"] is not None:
        # The reviewer's correction shows the reviewer's verdict, also when a person decided the run later.
        verdict = review_verdict(None if by == REVIEWER else row["decision"], row["verdict"])
        return WorkItem("review", at, by, points=tuple(row["points"] or ()), verdict=verdict)
    if row["edited"]:
        return WorkItem("edit", at, by, before=row["before"], after=row["after"])
    return WorkItem("reject", at, by, before=row["before"])


class LessonWork:
    """The lessons from corrected work in the one workspace of its handle (ADR-039)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def facts(self) -> list[WorkFact]:
        """Every decision on an agent's draft or a run's result here (one a run at most), by ids only."""
        async with self._scope.connection() as conn:
            drafts = await conn.fetch(_DRAFT_FACTS, *self._key)
            results = await conn.fetch(_RESULT_FACTS, *self._key)
        return [_draft_fact(r) for r in drafts] + [_result_fact(r) for r in results]

    async def chain_names(self) -> dict[str, str]:
        """Each chain's name (the owner's own words), by its id as text."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_CHAIN_NAMES, *self._key)
        return {str(r["chain_id"]): str(r["name"]) for r in rows}

    async def roles(self) -> list[str]:
        """The role ids of this workspace's agents, in name order."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_ROLES, *self._key)
        return sorted(str(r["role_id"]) for r in rows)

    async def propose(  # noqa: PLR0913  # the id, the group, its words and trust, when, and the audit entry
        self,
        lesson_id: UUID,
        group: WorkGroup,
        text: str,
        *,
        trust: Literal["trusted", "untrusted"],
        at: datetime,
        audit: AuditBuild,
    ) -> bool:
        """Write a candidate for ``group`` with its evidence; False if the group has a lesson already."""
        require_aware(at)
        key = group.key
        async with self._scope.write("a proposed lesson") as conn:
            made = await conn.fetchval(
                _PROPOSE, *self._key, lesson_id, key.kind, key.hash, key.applies_to, text, trust, at
            )
            if made is None:
                return False
            await self._evidence_in(conn, lesson_id, group.evidence)
            await append_in(conn, self._key[0], audit)
        return True

    async def add_evidence(self, lesson_id: UUID, facts: Sequence[WorkFact]) -> int:
        """Add these corrections as evidence (once each, one a run); how many were new."""
        if not facts:
            return 0
        async with self._scope.write("a lesson's evidence") as conn:
            return await self._evidence_in(conn, lesson_id, facts)

    async def _evidence_in(self, conn: Connection, lesson_id: UUID, facts: Sequence[WorkFact]) -> int:
        reviews = [f.review_id for f in facts if f.review_id is not None]
        if reviews:
            await conn.execute(_OTHER_ROUNDS, *self._key, lesson_id, reviews)
        rows = await conn.fetch(
            _ADD_EVIDENCE, *self._key, lesson_id, [f.action_id for f in facts], [f.review_id for f in facts],
            [f.by for f in facts], [f.at for f in facts],
        )  # fmt: skip
        return len(rows)

    async def teach(  # noqa: PLR0913  # the id, its key, who it is for, the words, who and when, the audit
        self,
        lesson_id: UUID,
        group_hash: str,
        applies_to: str,
        text: str,
        *,
        by: str,
        at: datetime,
        audit: AuditBuild,
    ) -> None:
        """Keep a person's own lesson, active at once (trusted: their own words), with its audit entry."""
        require_aware(at)
        async with self._scope.write("a lesson a person taught") as conn:
            await conn.execute(
                _TEACH, *self._key, lesson_id, PERSON_TAUGHT, group_hash, applies_to, text, at, by
            )
            await append_in(conn, self._key[0], audit)

    async def evidence(self, lesson_id: UUID, *, limit: int = MAX_EVIDENCE) -> list[WorkItem]:
        """The corrections behind a lesson, the latest first, with the words a person judges them by."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_EVIDENCE, *self._key, lesson_id, limit, MAX_WORDS)
        return [_work_item(r) for r in rows]

    async def active_for(self, applies_to: str, *, limit: int = MAX_ACTIVE) -> list[ActiveLesson]:
        """The active lessons for ``applies_to`` here, the newest accepted first."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_ACTIVE_FOR, *self._key, applies_to, limit)
        return [_active(r) for r in rows]

    async def give(
        self, run_id: UUID, lesson_ids: Sequence[UUID], *, at: datetime, audits: Sequence[AuditBuild]
    ) -> int:
        """Record each lesson given to ``run_id`` once (``used += 1``) with its audit entry; how many."""
        require_aware(at)
        given = 0
        async with self._scope.write("lessons given to a run") as conn:
            for lesson_id, audit in zip(lesson_ids, audits, strict=True):
                if await conn.fetchval(_GIVE, *self._key, lesson_id, run_id, at) is None:
                    continue
                await conn.execute(_USED, *self._key, lesson_id, at)
                await append_in(conn, self._key[0], audit)
                given += 1
        return given

    async def uncounted(self) -> list[RunSoFar]:
        """Every run given a lesson here whose effect is not counted yet, with how its work went so far."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_UNCOUNTED, *self._key)
        return [_so_far(r) for r in rows]

    async def count(
        self, lesson_id: UUID, run_id: UUID, effect: Effect, *, at: datetime, audit: AuditBuild
    ) -> bool:
        """Count a run's effect on a lesson once (helped or contradicted), audited; False if done before."""
        require_aware(at)
        helped = 1 if effect == "helped" else 0
        async with self._scope.write("a lesson's effect counted") as conn:
            if await conn.fetchval(_COUNT, *self._key, lesson_id, run_id, effect, at) is None:
                return False
            await conn.execute(_COUNT_LESSON, *self._key, lesson_id, helped, 1 - helped, at)
            await append_in(conn, self._key[0], audit)
        return True


__all__ = [
    "MAX_EVIDENCE",
    "MAX_WORDS",
    "UNKNOWN_PERSON",
    "ActiveLesson",
    "Effect",
    "LessonWork",
    "RunSoFar",
    "WorkItem",
    "WorkKind",
    "review_verdict",
]
