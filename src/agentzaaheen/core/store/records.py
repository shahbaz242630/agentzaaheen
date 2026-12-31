"""Save and load the SDK records: Event, Finding, Action and RunRecord (CONTRACTS §1-4).

Records go in and come out as the SDK's own pydantic models, so every rule the
model enforces is checked again when a row is read back. Every query works
inside one tenant's workspace (ADR-039): a row from another workspace or
tenant is simply not found.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

import asyncpg
from pydantic import BaseModel

from agentzaaheen.core.sdk import Action, ActionStatus, Event, Finding, RunRecord
from agentzaaheen.core.store.board import INSERT_MESSAGE, THREAD_CLOSED, BoardMessage, message_values
from agentzaaheen.core.store.bookmarks import MAX_BOOKMARKS, MOVE_BOOKMARK
from agentzaaheen.core.store.db import Connection, Scoped, require_aware, written

MAX_PAGE = 500
MAX_ACTIONS_LISTED = 200
MAX_AGENT_RUNS = 20

_EVENT_COLUMNS = (
    "id", "tenant_id", "project_id", "type", "source", "vendor_event_id", "idempotency_key",
    "occurred_at", "received_at", "schema_version", "payload", "trust", "data_class", "subject_ref",
)  # fmt: skip
_RUN_COLUMNS = (
    "id", "tenant_id", "project_id", "agent", "agent_version", "trigger_event_ids", "prompt_hash", "model",
    "data_class_max", "trust", "steps", "tokens_in", "tokens_out", "cost_minor_units", "started_at",
    "duration_ms", "outcome", "error_code",
)  # fmt: skip
_FINDING_COLUMNS = (
    "id", "tenant_id", "project_id", "run_id", "kind", "severity", "title", "body", "evidence",
    "metric_refs", "trust", "data_class", "status",
)  # fmt: skip
_ACTION_COLUMNS = (
    "id", "tenant_id", "project_id", "run_id", "tool", "level", "payload", "target_kind", "target_ref",
    "data_classes", "leak_check_passed", "idempotency_key", "status", "approved_by", "approved_at", "tainted",
    "finished_at", "outcome",
)  # fmt: skip

_INSERT_EVENT = """
INSERT INTO agentzaaheen.events (id, tenant_id, project_id, type, source, vendor_event_id, idempotency_key,
    occurred_at, received_at, schema_version, payload, trust, data_class, subject_ref)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
ON CONFLICT (tenant_id, idempotency_key) DO NOTHING
RETURNING id
"""
_SELECT_EVENT = """
SELECT id, tenant_id, project_id, type, source, vendor_event_id, idempotency_key, occurred_at, received_at,
    schema_version, payload, trust, data_class, subject_ref
FROM agentzaaheen.events WHERE tenant_id = $1 AND project_id = $2 AND id = $3
"""
_RECENT_EVENTS = """
SELECT id, tenant_id, project_id, type, source, vendor_event_id, idempotency_key, occurred_at, received_at,
    schema_version, payload, trust, data_class, subject_ref
FROM agentzaaheen.events WHERE tenant_id = $1 AND project_id = $2
ORDER BY received_at DESC, id LIMIT $3
"""
_INSERT_RUN = """
INSERT INTO agentzaaheen.runs (id, tenant_id, project_id, agent, agent_version, trigger_event_ids,
    prompt_hash,
    model, data_class_max, trust, steps, tokens_in, tokens_out, cost_minor_units, started_at, duration_ms,
    outcome, error_code)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18)
"""
_SELECT_RUN = """
SELECT id, tenant_id, project_id, agent, agent_version, trigger_event_ids, prompt_hash, model, data_class_max,
    trust, steps, tokens_in, tokens_out, cost_minor_units, started_at, duration_ms, outcome, error_code
FROM agentzaaheen.runs WHERE tenant_id = $1 AND project_id = $2 AND id = $3
"""
_AGENT_RUNS = """
SELECT id, started_at, outcome, error_code
FROM agentzaaheen.runs WHERE tenant_id = $1 AND project_id = $2 AND agent = $3
ORDER BY started_at DESC, id LIMIT $4
"""
_RUNS_BY_ID = """
SELECT id, started_at, outcome, error_code
FROM agentzaaheen.runs WHERE tenant_id = $1 AND project_id = $2 AND id = ANY($3::uuid[])
"""
_RUN_FINDINGS = """
SELECT id, tenant_id, project_id, run_id, kind, severity, title, body, evidence, metric_refs, trust,
    data_class, status
FROM agentzaaheen.findings WHERE tenant_id = $1 AND project_id = $2 AND run_id = ANY($3::uuid[])
ORDER BY created_at, id
"""
_INSERT_FINDING = """
INSERT INTO agentzaaheen.findings (id, tenant_id, project_id, run_id, kind, severity, title, body, evidence,
    metric_refs, trust, data_class, status)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
"""
_SELECT_FINDING = """
SELECT id, tenant_id, project_id, run_id, kind, severity, title, body, evidence, metric_refs, trust,
    data_class, status
FROM agentzaaheen.findings WHERE tenant_id = $1 AND project_id = $2 AND id = $3
"""
_INSERT_ACTION = """
INSERT INTO agentzaaheen.actions (id, tenant_id, project_id, run_id, tool, level, payload, target_kind,
    target_ref,
    data_classes, leak_check_passed, idempotency_key, status, approved_by, approved_at, tainted, finished_at,
    outcome)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18)
ON CONFLICT (tenant_id, idempotency_key) DO NOTHING
RETURNING id
"""
# An edit: the new proposal names the one it replaced (0073), written with that one's rejection.
_INSERT_REPLACEMENT = """
INSERT INTO agentzaaheen.actions (id, tenant_id, project_id, run_id, tool, level, payload, target_kind,
    target_ref,
    data_classes, leak_check_passed, idempotency_key, status, approved_by, approved_at, tainted, finished_at,
    outcome, replaces_action_id)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19)
"""
_SELECT_ACTION = """
SELECT id, tenant_id, project_id, run_id, tool, level, payload, target_kind, target_ref,
    data_classes, leak_check_passed, idempotency_key, status, approved_by, approved_at, tainted, finished_at,
    outcome, created_at
FROM agentzaaheen.actions WHERE tenant_id = $1 AND project_id = $2 AND id = $3
"""
_SELECT_ACTIONS = """
SELECT id, tenant_id, project_id, run_id, tool, level, payload, target_kind, target_ref,
    data_classes, leak_check_passed, idempotency_key, status, approved_by, approved_at, tainted, finished_at,
    outcome, created_at
FROM agentzaaheen.actions WHERE tenant_id = $1 AND project_id = $2 AND status = ANY($3::text[])
    AND ($5::text IS NULL OR target_kind = $5) AND ($6::text IS NULL OR target_kind <> $6)
ORDER BY created_at DESC, id LIMIT $4
"""
# How many proposals of one target kind wait for a person (ADR-045 E4: "N drafts waiting"): a count only.
_COUNT_PROPOSED = """
SELECT count(*) FROM agentzaaheen.actions
WHERE tenant_id = $1 AND project_id = $2 AND status = 'proposed' AND target_kind = $3
"""
# The same for every other kind, as the proposals page lists them (only what an agent's run proposed).
_COUNT_WAITING = """
SELECT count(*) FROM agentzaaheen.actions
WHERE tenant_id = $1 AND project_id = $2 AND status = 'proposed' AND target_kind IS DISTINCT FROM $3
    AND run_id IS NOT NULL
"""
# A decision moves one proposal only from the state it must be in: a second decision finds nothing to move.
_APPROVE_ACTION = """
UPDATE agentzaaheen.actions SET status = 'approved', approved_by = $4, approved_at = $5
WHERE tenant_id = $1 AND project_id = $2 AND id = $3 AND status = 'proposed' AND leak_check_passed
RETURNING id, tenant_id, project_id, run_id, tool, level, payload, target_kind, target_ref,
    data_classes, leak_check_passed, idempotency_key, status, approved_by, approved_at, tainted, finished_at,
    outcome, created_at
"""
_REJECT_ACTION = """
UPDATE agentzaaheen.actions SET status = 'rejected', finished_at = $4
WHERE tenant_id = $1 AND project_id = $2 AND id = $3 AND status = 'proposed'
RETURNING id, tenant_id, project_id, run_id, tool, level, payload, target_kind, target_ref,
    data_classes, leak_check_passed, idempotency_key, status, approved_by, approved_at, tainted, finished_at,
    outcome, created_at
"""
_FINISH_ACTION = """
UPDATE agentzaaheen.actions SET status = $4, finished_at = $5, outcome = $6
WHERE tenant_id = $1 AND project_id = $2 AND id = $3 AND status = 'approved'
RETURNING id, tenant_id, project_id, run_id, tool, level, payload, target_kind, target_ref,
    data_classes, leak_check_passed, idempotency_key, status, approved_by, approved_at, tainted, finished_at,
    outcome, created_at
"""


def _plain(value: Any) -> Any:  # noqa: ANN401  # any field value
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, tuple | list):
        return [_plain(item) for item in value]
    return value


def _values(record: BaseModel, columns: Sequence[str], json_columns: frozenset[str]) -> list[Any]:
    """Column values in order. JSON columns use the model's JSON form; the rest stay typed."""
    typed = record.model_dump()
    as_json = record.model_dump(mode="json", include=set(json_columns))
    return [as_json[c] if c in json_columns else _plain(typed[c]) for c in columns]


def _agent_id(agent: str) -> UUID:
    """The agent a run's bookmarks belong to: only an agent run (its id) has bookmarks."""
    try:
        return UUID(agent)
    except ValueError:
        raise ValueError("only a run by an agent id can move bookmarks") from None


def _load[M: BaseModel](model: type[M], row: asyncpg.Record | None) -> M | None:
    return None if row is None else model.model_validate(dict(row))


@dataclass(frozen=True)
class AgentRun:
    """One run of an agent and what it found (the Agents tab's answers, F20 3c)."""

    run_id: UUID
    started_at: datetime
    outcome: str
    error_code: str | None
    findings: tuple[Finding, ...]


_SAVEPOINT = "SAVEPOINT board_message"
_BACK_TO_SAVEPOINT = "ROLLBACK TO SAVEPOINT board_message"
_RELEASE_SAVEPOINT = "RELEASE SAVEPOINT board_message"


class Records:
    """Repository for the four SDK record types, in the one workspace of its handle.

    A record that names another workspace or tenant is refused by the database
    wall when it is saved; ids looked up elsewhere are simply not found.
    """

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def add_event(self, event: Event) -> bool:
        """Store an event once. Returns False if its idempotency key was already stored."""
        values = _values(event, _EVENT_COLUMNS, frozenset({"payload"}))
        async with self._scope.write("an event") as conn:
            return written(await conn.fetchval(_INSERT_EVENT, *values))

    async def get_event(self, event_id: UUID) -> Event | None:
        """One event, or None if it does not exist in this workspace."""
        async with self._scope.connection() as conn:
            return _load(Event, await conn.fetchrow(_SELECT_EVENT, *self._key, event_id))

    async def recent_events(self, limit: int = 50) -> list[Event]:
        """Newest events in this workspace, at most ``MAX_PAGE``."""
        bounded = max(1, min(limit, MAX_PAGE))
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_RECENT_EVENTS, *self._key, bounded)
        return [Event.model_validate(dict(row)) for row in rows]

    async def add_run(self, run: RunRecord) -> None:
        """Store one run record."""
        require_aware(run.started_at)
        values = _values(run, _RUN_COLUMNS, frozenset({"model"}))
        async with self._scope.write("an agent run") as conn:
            await conn.execute(_INSERT_RUN, *values)

    async def end_run(  # noqa: PLR0913  # the run, then each kind of thing it leaves
        self,
        run: RunRecord,
        findings: Sequence[Finding],
        bookmarks: Mapping[str, str] | None = None,
        *,
        moved_at: datetime | None = None,
        proposals: Sequence[Action] = (),
        messages: Sequence[BoardMessage] = (),
    ) -> frozenset[UUID]:
        """Store a run's end, its findings, its proposals, then its moved bookmarks: all of it, or none (F11).

        ``messages`` are the run's message-board posts (F14), already through the leak check:
        saved after the run, so each names a run that exists. An answer whose thread closed while
        the run worked (10 messages or 24 hours, F14 slice 2a) is not kept, and the rest still is:
        the ids not kept are returned.

        Proposals (draft and act calls the gate turned into actions, F20 3b-1a) are saved here, with
        the run they came from, because an action must name a run that exists.

        A bookmark (``bookmarks``, moved at ``moved_at``) is written after the findings in the same
        transaction, so it never moves past a finding that was not saved.
        """
        require_aware(run.started_at)
        if (
            any(f.run_id != run.id for f in findings)
            or any(a.run_id != run.id for a in proposals)
            or any(m.run_id != run.id for m in messages)
        ):
            raise ValueError("every finding, proposal and message must name the run it came from")
        moves = dict(bookmarks or {})
        if len(moves) > MAX_BOOKMARKS:
            raise ValueError(f"at most {MAX_BOOKMARKS} bookmarks")
        if moves and moved_at is None:
            raise ValueError("say when the bookmarks moved")
        agent_id = _agent_id(run.agent) if moves else None
        if moved_at is not None:
            require_aware(moved_at)
        values = _values(run, _RUN_COLUMNS, frozenset({"model"}))
        rows = [_values(f, _FINDING_COLUMNS, frozenset({"evidence", "metric_refs"})) for f in findings]
        actions = [_values(a, _ACTION_COLUMNS, frozenset({"payload"})) for a in proposals]
        async with self._scope.write("an agent run's end, its findings and its bookmarks") as conn:
            await conn.execute(_INSERT_RUN, *values)
            for row in rows:
                await conn.execute(_INSERT_FINDING, *row)
            for action in actions:
                await conn.fetchval(_INSERT_ACTION, *action)
            closed: set[UUID] = set()
            for message in messages:
                await conn.execute(_SAVEPOINT)  # a closed thread drops only this message, not the run's end
                try:
                    await conn.execute(INSERT_MESSAGE, *message_values(message))
                except asyncpg.CheckViolationError as exc:
                    if exc.constraint_name != THREAD_CLOSED:
                        raise
                    await conn.execute(_BACK_TO_SAVEPOINT)
                    closed.add(message.id)
                else:
                    await conn.execute(_RELEASE_SAVEPOINT)
            for name, value in sorted(moves.items()):
                await conn.execute(MOVE_BOOKMARK, *self._key, agent_id, name, value, run.id, moved_at)
        return frozenset(closed)

    async def get_run(self, run_id: UUID | None) -> RunRecord | None:
        """One run record, or None (``None`` asked: a person's own reply draft names no run)."""
        if run_id is None:
            return None
        async with self._scope.connection() as conn:
            return _load(RunRecord, await conn.fetchrow(_SELECT_RUN, *self._key, run_id))

    async def agent_runs(self, agent: str, *, limit: int = 5) -> list[AgentRun]:
        """An agent's newest runs (``agent`` as the run names it: its id), each with its findings."""
        if not 1 <= limit <= MAX_AGENT_RUNS:
            raise ValueError(f"list 1 to {MAX_AGENT_RUNS} runs")
        async with self._scope.connection() as conn:
            runs = await conn.fetch(_AGENT_RUNS, *self._key, agent, limit)
            return await self._with_findings(conn, runs)

    async def runs_by_id(self, run_ids: Sequence[UUID]) -> list[AgentRun]:
        """These runs (a task's, F11), each with its findings; one not found is left out."""
        if len(run_ids) > MAX_AGENT_RUNS:
            raise ValueError(f"list 1 to {MAX_AGENT_RUNS} runs")
        if not run_ids:
            return []
        async with self._scope.connection() as conn:
            runs = await conn.fetch(_RUNS_BY_ID, *self._key, list(run_ids))
            return await self._with_findings(conn, runs)

    async def _with_findings(self, conn: Connection, runs: Sequence[asyncpg.Record]) -> list[AgentRun]:
        rows = await conn.fetch(_RUN_FINDINGS, *self._key, [r["id"] for r in runs]) if runs else []
        found: dict[UUID, list[Finding]] = {}
        for row in rows:
            finding = _load(Finding, row)
            if finding is not None and finding.run_id is not None:
                found.setdefault(finding.run_id, []).append(finding)
        return [
            AgentRun(r["id"], r["started_at"], r["outcome"], r["error_code"], tuple(found.get(r["id"], ())))
            for r in runs
        ]

    async def add_finding(self, finding: Finding) -> None:
        """Store one finding."""
        values = _values(finding, _FINDING_COLUMNS, frozenset({"evidence", "metric_refs"}))
        async with self._scope.write("a finding") as conn:
            await conn.execute(_INSERT_FINDING, *values)

    async def get_finding(self, finding_id: UUID) -> Finding | None:
        """One finding, or None."""
        async with self._scope.connection() as conn:
            return _load(Finding, await conn.fetchrow(_SELECT_FINDING, *self._key, finding_id))

    async def add_action(self, action: Action) -> bool:
        """Store a proposed action once. Returns False if its idempotency key was already stored."""
        values = _values(action, _ACTION_COLUMNS, frozenset({"payload"}))
        async with self._scope.write("a proposed action") as conn:
            return written(await conn.fetchval(_INSERT_ACTION, *values))

    async def replace_action(self, action: Action, replaced: UUID, *, at: datetime) -> bool:
        """Keep ``action`` in place of ``replaced`` (an edit, 0073): the old one is rejected, both or neither.

        False when ``replaced`` is no longer waiting (decided, or replaced already): nothing is kept.
        """
        require_aware(at)
        values = _values(action, _ACTION_COLUMNS, frozenset({"payload"}))
        async with self._scope.write("a proposal replaced by an edit") as conn:
            if await conn.fetchval(_REJECT_ACTION, *self._key, replaced, at) is None:
                return written(None)
            await conn.execute(_INSERT_REPLACEMENT, *values, replaced)
        return True

    async def get_action(self, action_id: UUID) -> Action | None:
        """One action, or None."""
        async with self._scope.connection() as conn:
            return _load(Action, await conn.fetchrow(_SELECT_ACTION, *self._key, action_id))

    async def actions(
        self,
        statuses: Sequence[ActionStatus],
        *,
        limit: int = 50,
        kind: str | None = None,
        not_kind: str | None = None,
    ) -> list[Action]:
        """This workspace's actions in these states, newest first.

        ``kind``: only proposals with this target kind; ``not_kind``: none with this one.
        """
        if not 1 <= limit <= MAX_ACTIONS_LISTED:
            raise ValueError(f"list 1 to {MAX_ACTIONS_LISTED} actions")
        wanted = [s.value for s in statuses]
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_SELECT_ACTIONS, *self._key, wanted, limit, kind, not_kind)
        return [a for a in (_load(Action, r) for r in rows) if a is not None]

    async def count_proposed(self, kind: str) -> int:
        """How many proposals with target kind ``kind`` are still waiting for a person."""
        async with self._scope.connection() as conn:
            return int(await conn.fetchval(_COUNT_PROPOSED, *self._key, kind) or 0)

    async def count_waiting(self, *, not_kind: str) -> int:
        """How many proposals of agents wait for a person, whatever their number, all kinds but one."""
        async with self._scope.connection() as conn:
            return int(await conn.fetchval(_COUNT_WAITING, *self._key, not_kind) or 0)

    async def approve_action(self, action_id: UUID, *, by: UUID, at: datetime) -> Action | None:
        """Proposed -> approved, only if it is still proposed and passed the leak check; else None."""
        require_aware(at)
        async with self._scope.write("a proposal approved") as conn:
            return _load(Action, await conn.fetchrow(_APPROVE_ACTION, *self._key, action_id, by, at))

    async def reject_action(self, action_id: UUID, *, at: datetime) -> Action | None:
        """Proposed -> rejected, only if it is still proposed; else None."""
        require_aware(at)
        async with self._scope.write("a proposal rejected") as conn:
            return _load(Action, await conn.fetchrow(_REJECT_ACTION, *self._key, action_id, at))

    async def finish_action(
        self, action_id: UUID, *, sent: bool, outcome: str, at: datetime
    ) -> Action | None:
        """Approved -> sent (or failed), only from approved: an action finishes once. Else None."""
        require_aware(at)
        status = ActionStatus.SENT if sent else ActionStatus.FAILED
        async with self._scope.write("an approved proposal's outcome") as conn:
            row = await conn.fetchrow(_FINISH_ACTION, *self._key, action_id, status.value, at, outcome)
            return _load(Action, row)
