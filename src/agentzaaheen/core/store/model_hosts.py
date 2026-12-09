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

Customize → Models (slice 4) adds the rest, each with its audit entry in the
same transaction and under one lock per tenant, so two changes never cross:
:meth:`~ModelHostRows.add` (a new host), :meth:`~ModelHostRows.replace` (what
a host *is* never changes in place: changing its trust removes the row and
adds a new one with a new id, and its jobs move with it),
:meth:`~ModelHostRows.remove` (refused while a job still uses the host) and
:meth:`~ModelHostRows.assign` (a job moves to another live host).
:meth:`~ModelHostRows.key_in_place` is the server's one-time step that gives
the model servers on its own machine their key: the sealed key and each
replaced host, under one audit entry.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

import asyncpg

from agentzaaheen.core.store.audit import AuditRow, append_in
from agentzaaheen.core.store.db import Connection, Scoped, require_aware, written
from agentzaaheen.core.store.errors import StoreError, StoreErrorCode
from agentzaaheen.core.store.sealed import SealedRow, put_in

HostKind = Literal["openai_compatible", "anthropic", "openai_cloud", "searxng"]
HostTrust = Literal["private", "cloud"]
HostAuth = Literal["none", "bearer", "bearer_access"]
HostUse = Literal["chat", "embed", "search"]
ModelJob = Literal["level2", "level2b", "embed", "search", "level3", "level4"]
AuditBuild = Callable[[AuditRow | None], AuditRow]  # the policy layer's chain step (``Ledger.chained``)

_HOSTS = """
SELECT host_id, label, kind, base_url, upstream_model, for_chat, for_embed, for_search, trust, auth,
    key_ref, access_ref, context_tokens, embed_dims, verdict, tested_at, answered_model, changed_by,
    changed_at, step_up_at, created_at, removed_at, price_in_usd, price_out_usd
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
    changed_by, changed_at, step_up_at, created_at, removed_at, answered_model, price_in_usd, price_out_usd)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21, $22,
    $23, $24, $25)
ON CONFLICT DO NOTHING
RETURNING host_id
"""
_ASSIGN = """
INSERT INTO agentzaaheen.model_assignments (tenant_id, job, host_id, changed_by, changed_at)
VALUES ($1, $2, $3, $4, $5)
"""
# A job moves to another host (never deleted); moving it to the host it already has writes nothing.
_MOVE_JOB = """
INSERT INTO agentzaaheen.model_assignments (tenant_id, job, host_id, changed_by, changed_at)
VALUES ($1, $2, $3, $4, $5)
ON CONFLICT (tenant_id, job) DO UPDATE
SET host_id = EXCLUDED.host_id, changed_by = EXCLUDED.changed_by, changed_at = EXCLUDED.changed_at
WHERE agentzaaheen.model_assignments.host_id <> EXCLUDED.host_id
RETURNING job
"""
_LIVE = "SELECT 1 FROM agentzaaheen.model_hosts WHERE tenant_id = $1 AND host_id = $2 AND removed_at IS NULL"
_JOBS_OF = "SELECT job FROM agentzaaheen.model_assignments WHERE tenant_id = $1 AND host_id = $2 ORDER BY job"
_MOVE_JOBS = """
UPDATE agentzaaheen.model_assignments SET host_id = $3, changed_by = $4, changed_at = $5
WHERE tenant_id = $1 AND host_id = $2
"""
_REMOVE = """
UPDATE agentzaaheen.model_hosts SET removed_at = $3
WHERE tenant_id = $1 AND host_id = $2 AND removed_at IS NULL
RETURNING host_id
"""
# One change at a time per tenant: the first import, an added, replaced or removed host, a moved job.
_LOCK = "SELECT pg_advisory_xact_lock(hashtextextended('agentzaaheen.model_hosts:' || $1::uuid::text, 0))"
_IMPORT_LOCK = _LOCK
RemoveOutcome = Literal["removed", "assigned", "missing"]


@dataclass(frozen=True)
class ModelHostRow:
    """One model host. ``uses`` is a non-empty set of ``chat``, ``embed`` and ``search``.

    ``key_ref`` and ``access_ref`` name vault slots (``connector/name``), never secrets. The test fields
    are empty until the first test; ``step_up_at`` is empty for a row nobody signed (the importer).
    ``price_in_usd`` / ``price_out_usd`` are the owner's price per million tokens (both or neither, 0055):
    empty for a host that costs nothing per call.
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
    price_in_usd: Decimal | None = None
    price_out_usd: Decimal | None = None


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
        return await self.import_set(((host, jobs),), audit)

    async def import_set(
        self, hosts: Sequence[tuple[ModelHostRow, Sequence[ModelJob]]], audit: AuditBuild
    ) -> bool:
        """:meth:`import_first` for a first set of hosts, each with its own jobs, under one audit entry.

        For an install whose chat, meaning model and search answer at different addresses (our server's
        own loopback ports): all of them are written, or none, and only while the tenant has no host.
        Each host needs its own label (a live label is unique).
        """
        require_aware(*(stamp for host, _ in hosts for stamp in (host.changed_at, host.created_at)))
        async with self._scope.write("the first model host") as conn:
            await conn.execute(_IMPORT_LOCK, self._tenant)
            if await conn.fetchval(_ANY, self._tenant):
                return written(None)
            for host, jobs in hosts:
                await self._insert(conn, host)
                for job in jobs:
                    await conn.execute(
                        _ASSIGN, self._tenant, job, host.host_id, host.changed_by, host.changed_at
                    )
            await append_in(conn, self._tenant, audit)
            return True

    async def add(self, host: ModelHostRow, audit: AuditBuild) -> bool:
        """Write a new host and its audit entry together; False if a live host already has its label."""
        require_aware(host.changed_at, host.created_at, host.tested_at, host.step_up_at)
        async with self._scope.write("a model host added") as conn:
            await conn.execute(_LOCK, self._tenant)
            if not written(await self._insert(conn, host)):
                return False
            await append_in(conn, self._tenant, audit)
            return True

    async def replace(self, old: UUID, new: ModelHostRow, audit: AuditBuild) -> bool:
        """Remove ``old`` and add ``new`` in its place (a new id), its jobs moved over, audited; all or none.

        What a host is never changes in place (0037): a host whose trust changes is a new row, so nothing
        that named the old one (a folder's approval) silently carries over. False if ``old`` is not live.
        """
        require_aware(new.changed_at, new.created_at, new.tested_at, new.step_up_at)
        async with self._scope.write("a model host replaced") as conn:
            await conn.execute(_LOCK, self._tenant)
            if not written(await conn.fetchval(_REMOVE, self._tenant, old, new.changed_at)):
                return False
            if await self._insert(conn, new) is None:  # pragma: no cover  # its label was freed just above
                raise RuntimeError("the replacing model host could not be written")
            await conn.execute(_MOVE_JOBS, self._tenant, old, new.host_id, new.changed_by, new.changed_at)
            await append_in(conn, self._tenant, audit)
            return True

    async def key_in_place(
        self,
        replacements: Sequence[tuple[UUID, ModelHostRow]],
        key: SealedRow | None,
        audit: AuditBuild,
    ) -> bool:
        """Seal ``key`` (if given) and :meth:`replace` each old host with its new row; one audit entry.

        For giving the model servers on this machine our model's key (``tools.import_connector_keys
        --model-key``): the sealed key, every replaced host with its jobs moved over, and the audit entry
        are written together, or none of them. ``key`` must be a slot of this handle's own workspace.
        False (nothing written) if any old host is no longer live.
        """
        require_aware(*(stamp for _, new in replacements for stamp in (new.changed_at, new.created_at)))
        if key is not None and (key.slot.tenant_id, key.slot.project_id) != (
            self._tenant,
            self._scope.require_workspace(),
        ):
            raise StoreError(StoreErrorCode.DENIED, "a key slot of another workspace")
        async with self._scope.write("the local model hosts given their key") as conn:
            await conn.execute(_LOCK, self._tenant)
            for old, _ in replacements:
                if not await conn.fetchval(_LIVE, self._tenant, old):
                    return written(None)
            if key is not None:
                await put_in(conn, key)
            for old, new in replacements:
                await conn.fetchval(_REMOVE, self._tenant, old, new.changed_at)
                if await self._insert(conn, new) is None:  # pragma: no cover  # its label was just freed
                    raise RuntimeError("the replacing model host could not be written")
                await conn.execute(_MOVE_JOBS, self._tenant, old, new.host_id, new.changed_by, new.changed_at)
            await append_in(conn, self._tenant, audit)
            return True

    async def remove(self, host_id: UUID, *, at: datetime, audit: AuditBuild) -> RemoveOutcome:
        """Remove a live host that does no job, audited; ``assigned`` while a job still uses it."""
        require_aware(at)
        async with self._scope.write("a model host removed") as conn:
            await conn.execute(_LOCK, self._tenant)
            if not await conn.fetchval(_LIVE, self._tenant, host_id):
                written(None)
                return "missing"
            if await conn.fetch(_JOBS_OF, self._tenant, host_id):
                written(None)
                return "assigned"
            await conn.fetchval(_REMOVE, self._tenant, host_id, at)
            await append_in(conn, self._tenant, audit)
            return "removed"

    async def assign(  # the job, the host, who, when, the audit step
        self, job: ModelJob, host_id: UUID, *, by: str, at: datetime, audit: AuditBuild
    ) -> bool:
        """Move ``job`` to a live host, audited; False if the host is not live or already does it."""
        require_aware(at)
        async with self._scope.write("a model job moved") as conn:
            await conn.execute(_LOCK, self._tenant)
            if not await conn.fetchval(_LIVE, self._tenant, host_id):
                return written(None)
            if not written(await conn.fetchval(_MOVE_JOB, self._tenant, job, host_id, by, at)):
                return False
            await append_in(conn, self._tenant, audit)
            return True

    async def _insert(self, conn: Connection, host: ModelHostRow) -> UUID | None:
        """Insert one host row; its id, or ``None`` if a live host already has its label."""
        found: UUID | None = await conn.fetchval(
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
            host.answered_model,
            host.price_in_usd,
            host.price_out_usd,
        )
        return found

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
