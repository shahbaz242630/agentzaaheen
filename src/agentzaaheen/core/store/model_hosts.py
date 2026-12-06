"""The tenant's model hosts and which host does which job (migration 0037, ADR-046 slice 1).

A host is one place a model (or a search engine) answers: its short label,
how it is spoken to, its address (scheme, host and port only), the name the
host knows the model by, what it is used for, whether customer data may go
there, and which vault slots hold its key and token (by name: the store never
sees a secret). Hosts are removed, never deleted. An assignment says which
host does one job.

The first writer is :meth:`ModelHostRows.import_first`, which writes a
tenant's first host, its jobs and the audit entry together, and only while the
tenant has no host at all, so a second start writes nothing. The Test (slice
3) writes its findings with :meth:`ModelHostRows.record_test`: the only
columns the app may change on a host (0037, 0043).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

import asyncpg

from agentzaaheen.core.store.audit import AuditRow, append_in
from agentzaaheen.core.store.db import Scoped, require_aware, written

HostKind = Literal["openai_compatible", "anthropic", "openai_cloud", "searxng"]
HostTrust = Literal["private", "cloud"]
HostAuth = Literal["none", "bearer", "bearer_access"]
HostUse = Literal["chat", "embed", "search"]
ModelJob = Literal["level2", "level2b", "embed", "search", "level3", "level4"]
AuditBuild = Callable[[AuditRow | None], AuditRow]  # the policy layer's chain step (``Ledger.chained``)

_HOSTS = """
SELECT host_id, label, kind, base_url, upstream_model, for_chat, for_embed, for_search, trust, auth,
    key_ref, access_ref, context_tokens, embed_dims, verdict, tested_at, answered_model, changed_by,
    changed_at, step_up_at, created_at, removed_at
FROM agentzaaheen.model_hosts WHERE tenant_id = $1 ORDER BY created_at, host_id
"""
# The test's findings: the only columns the app may change on a host that is not removed (0037, 0043).
_RECORD_TEST = """
UPDATE agentzaaheen.model_hosts
SET context_tokens = $3, embed_dims = $4, verdict = $5, tested_at = $6, answered_model = $7
WHERE tenant_id = $1 AND host_id = $2 AND removed_at IS NULL
RETURNING host_id
"""
_ASSIGNMENTS = "SELECT job, host_id FROM agentzaaheen.model_assignments WHERE tenant_id = $1 ORDER BY job"
_ANY = "SELECT EXISTS (SELECT 1 FROM agentzaaheen.model_hosts WHERE tenant_id = $1)"
_ADD = """
INSERT INTO agentzaaheen.model_hosts (tenant_id, host_id, label, kind, base_url, upstream_model, for_chat,
    for_embed, for_search, trust, auth, key_ref, access_ref, context_tokens, embed_dims, verdict, tested_at,
    changed_by, changed_at, step_up_at, created_at, removed_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21, $22)
"""
_ASSIGN = """
INSERT INTO agentzaaheen.model_assignments (tenant_id, job, host_id, changed_by, changed_at)
VALUES ($1, $2, $3, $4, $5)
"""
# One first import at a time per tenant (two start-ups at once must not write two hosts).
_IMPORT_LOCK = (
    "SELECT pg_advisory_xact_lock(hashtextextended('agentzaaheen.model_hosts:' || $1::uuid::text, 0))"
)


@dataclass(frozen=True)
class ModelHostRow:
    """One model host. ``uses`` is a non-empty set of ``chat``, ``embed`` and ``search``.

    ``key_ref`` and ``access_ref`` name vault slots (``connector/name``), never secrets. The test fields
    are empty until the first test; ``step_up_at`` is empty for a row nobody signed (the importer).
    """

    host_id: UUID
    label: str
    kind: HostKind
    base_url: str
    upstream_model: str
    uses: frozenset[HostUse]
    trust: HostTrust
    auth: HostAuth
    changed_by: str
    changed_at: datetime
    created_at: datetime
    key_ref: str | None = None
    access_ref: str | None = None
    context_tokens: int | None = None
    embed_dims: int | None = None
    verdict: str | None = None
    tested_at: datetime | None = None
    answered_model: str | None = None
    step_up_at: datetime | None = None
    removed_at: datetime | None = None


@dataclass(frozen=True)
class HostFindings:
    """What one test of a host found: written over the last test's findings, all together.

    ``verdict`` is ``model_host.passed`` or ``model_host.refused_<reason>``; ``answered_model`` is the
    name the host gave the model that answered (its own words, never logged).
    """

    verdict: str
    tested_at: datetime
    context_tokens: int | None = None
    embed_dims: int | None = None
    answered_model: str | None = None


def _host(record: asyncpg.Record) -> ModelHostRow:
    values = dict(record)
    uses = frozenset(use for use in ("chat", "embed", "search") if values.pop(f"for_{use}"))
    return ModelHostRow(uses=uses, **values)  # type: ignore[arg-type]  # the database checks the uses


class ModelHostRows:
    """Repository for a tenant's model hosts and their jobs (tenant-level, behind the tenant wall)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._tenant = scope.tenant_id

    async def hosts(self) -> list[ModelHostRow]:
        """Every host of the tenant, removed ones too, oldest first."""
        async with self._scope.connection() as conn:
            return [_host(r) for r in await conn.fetch(_HOSTS, self._tenant)]

    async def assignments(self) -> dict[ModelJob, UUID]:
        """Which host does each job that has one."""
        async with self._scope.connection() as conn:
            return {r["job"]: r["host_id"] for r in await conn.fetch(_ASSIGNMENTS, self._tenant)}

    async def import_first(self, host: ModelHostRow, jobs: Sequence[ModelJob], audit: AuditBuild) -> bool:
        """Write the tenant's first host, its jobs and the audit entry, all or none. False if it has one.

        Checked and written under one lock, so two start-ups at once write it once. A tenant that has any
        host, removed ones too, is never imported into again.
        """
        require_aware(host.changed_at, host.created_at)
        async with self._scope.write("the first model host") as conn:
            await conn.execute(_IMPORT_LOCK, self._tenant)
            if await conn.fetchval(_ANY, self._tenant):
                return written(None)
            await conn.execute(
                _ADD,
                self._tenant,
                host.host_id,
                host.label,
                host.kind,
                host.base_url,
                host.upstream_model,
                "chat" in host.uses,
                "embed" in host.uses,
                "search" in host.uses,
                host.trust,
                host.auth,
                host.key_ref,
                host.access_ref,
                host.context_tokens,
                host.embed_dims,
                host.verdict,
                host.tested_at,
                host.changed_by,
                host.changed_at,
                host.step_up_at,
                host.created_at,
                host.removed_at,
            )
            for job in jobs:
                await conn.execute(_ASSIGN, self._tenant, job, host.host_id, host.changed_by, host.changed_at)
            await append_in(conn, self._tenant, audit)
            return True

    async def record_test(self, host_id: UUID, found: HostFindings) -> bool:
        """Write one test's findings onto a host that is not removed; False if there is no such host."""
        require_aware(found.tested_at)
        async with self._scope.write("a model host's test") as conn:
            return written(
                await conn.fetchval(
                    _RECORD_TEST,
                    self._tenant,
                    host_id,
                    found.context_tokens,
                    found.embed_dims,
                    found.verdict,
                    found.tested_at,
                    found.answered_model,
                )
            )
