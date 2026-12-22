"""Audit rows: append under a per-tenant lock, read back in order. Never update or delete.

The store does not compute hashes (that is the policy layer's job, and the store
may not import it). It only guarantees order: :func:`AuditRows.append` takes a
transaction-scoped lock for the tenant, hands the caller the current head, and
inserts the row the caller built from it. The database also refuses any row that
does not link to the previous one, and any UPDATE, DELETE or TRUNCATE.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import asyncpg

from agentzaaheen.core.store.db import Connection, Scoped, require_aware

PAGE_SIZE = 1000

_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended('agentzaaheen.audit:' || $1::uuid::text, 0))"
_HEAD = """
SELECT tenant_id, seq, at, actor, action, outcome, reason_code, correlation_id, project_id, target_ref,
    details, prev_hash, hash
FROM agentzaaheen.audit_log WHERE tenant_id = $1 ORDER BY seq DESC LIMIT 1
"""
_PAGE = """
SELECT tenant_id, seq, at, actor, action, outcome, reason_code, correlation_id, project_id, target_ref,
    details, prev_hash, hash
FROM agentzaaheen.audit_log WHERE tenant_id = $1 AND seq > $2 ORDER BY seq LIMIT $3
"""
# Runs the runner did not start because they were not meant to (F11): counted for the daily summary.
_SKIPPED = """
SELECT reason_code, details->>'role' AS role FROM agentzaaheen.audit_log
WHERE tenant_id = $1 AND project_id = $2 AND action = 'run.start' AND outcome = 'deny'
    AND reason_code = ANY($3::text[]) AND at >= $4 AND at < $5
ORDER BY seq
LIMIT $6
"""
# How many entries of these actions one workspace has since a moment, by reason (the Board's digest).
_REASONS = """
SELECT reason_code, count(*) AS entries FROM agentzaaheen.audit_log
WHERE tenant_id = $1 AND project_id = $2 AND action = ANY($3::text[]) AND at >= $4
GROUP BY reason_code ORDER BY entries DESC, reason_code
"""
# The newest entry of one action in one workspace (the customer-name check's last fill, G24).
_NEWEST = """
SELECT tenant_id, seq, at, actor, action, outcome, reason_code, correlation_id, project_id, target_ref,
    details, prev_hash, hash
FROM agentzaaheen.audit_log WHERE tenant_id = $1 AND project_id = $2 AND action = $3
ORDER BY at DESC, seq DESC LIMIT 1
"""
_INSERT = """
INSERT INTO agentzaaheen.audit_log (tenant_id, seq, at, actor, action, outcome, reason_code, correlation_id,
    project_id, target_ref, details, prev_hash, hash)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
"""


@dataclass(frozen=True)
class AuditRow:
    """One stored audit row, exactly as the table holds it."""

    tenant_id: UUID
    seq: int
    at: datetime
    actor: str
    action: str
    outcome: str
    reason_code: str
    correlation_id: UUID
    project_id: UUID | None
    target_ref: str | None
    details: dict[str, str | int | bool | None]
    prev_hash: str
    hash: str


def _row(record: asyncpg.Record | None) -> AuditRow | None:
    return None if record is None else AuditRow(**dict(record))


def _values(row: AuditRow) -> tuple[object, ...]:
    return (
        row.tenant_id, row.seq, row.at, row.actor, row.action, row.outcome, row.reason_code,
        row.correlation_id, row.project_id, row.target_ref, row.details, row.prev_hash, row.hash,
    )  # fmt: skip


async def append_in(
    conn: Connection, tenant_id: UUID, build: Callable[[AuditRow | None], AuditRow]
) -> AuditRow:
    """:meth:`AuditRows.append` inside a transaction the caller holds, so the entry commits with its change.

    For a store module whose change and its audit entry must land together or not at all
    (a connector's key, connection and audit entry, F21).
    """
    await conn.execute(_LOCK, tenant_id)
    head = _row(await conn.fetchrow(_HEAD, tenant_id))
    row = build(head)
    if row.tenant_id != tenant_id:
        raise ValueError("an audit row must belong to the tenant whose chain was locked")
    require_aware(row.at)
    await conn.execute(_INSERT, *_values(row))
    return row


class AuditRows:
    """Repository for the append-only audit table."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._tenant = scope.tenant_id

    async def append(self, build: Callable[[AuditRow | None], AuditRow]) -> AuditRow:
        """Lock the tenant's chain, pass the head to ``build``, insert what it returns."""
        async with self._scope.write("an audit log entry") as conn:
            return await append_in(conn, self._tenant, build)

    async def head(self) -> AuditRow | None:
        """The newest row of a tenant's chain, or None if it is empty."""
        async with self._scope.connection() as conn:
            return _row(await conn.fetchrow(_HEAD, self._tenant))

    async def skipped_runs(  # which workspace, which reasons, the window, how many
        self, project_id: UUID, reasons: Sequence[str], start: datetime, end: datetime, *, limit: int = 5000
    ) -> list[tuple[str, str | None]]:
        """``(reason, role)`` of each run not started for one of ``reasons`` in ``[start, end)``."""
        require_aware(start, end)
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_SKIPPED, self._tenant, project_id, list(reasons), start, end, limit)
        return [(r["reason_code"], r["role"]) for r in rows]

    async def reasons(
        self, project_id: UUID, actions: Sequence[str], since: datetime
    ) -> list[tuple[str, int]]:
        """``(reason, how many)`` of one workspace's entries of ``actions`` since ``since``, most first."""
        require_aware(since)
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_REASONS, self._tenant, project_id, list(actions), since)
        return [(r["reason_code"], int(r["entries"])) for r in rows]

    async def newest(self, project_id: UUID, action: str) -> AuditRow | None:
        """The newest entry of ``action`` in one workspace, or ``None`` if there is none."""
        async with self._scope.connection() as conn:
            return _row(await conn.fetchrow(_NEWEST, self._tenant, project_id, action))

    async def all_rows(self) -> list[AuditRow]:
        """Every row of a tenant's chain, oldest first, read page by page."""
        rows: list[AuditRow] = []
        async with self._scope.connection() as conn:
            while True:
                after = rows[-1].seq if rows else 0
                page = await conn.fetch(_PAGE, self._tenant, after, PAGE_SIZE)
                rows.extend(AuditRow(**dict(record)) for record in page)
                if len(page) < PAGE_SIZE:
                    return rows
