"""The connectors a workspace connected itself: status, settings, probe and read results (migration 0033).

F21 slice 2 (ADR-SEC-015 draft). A customer connects a service to one of their
projects from the dashboard; this module keeps what is **not secret** about each
connection. The key is never here: it is sealed in ``sealed_secrets``
(:mod:`agentzaaheen.core.store.sealed`) under the same workspace and connector.

- :class:`Connections` works in the one workspace of its handle: connect or
  rotate (:meth:`Connections.upsert`), change the status, write down a probe or
  a read, list and get.
- :meth:`Connections.connect_sealed` and :meth:`Connections.take_away` (F21
  slice 4) write the sealed key (or delete it), the connection's change and
  the audit entry in one transaction: all of it, or none.
- :class:`AllConnections` lists every live connection of a tenant, one
  workspace at a time behind each wall (for the connector manager). Only active
  workspaces are read: an archived one has no keys left.

A workspace has at most one connection per connector that is not ``removed``.
A removed one is kept as history and never changes again; connecting the same
connector after that starts a new row.

Probe and read results are short reason codes (``probe.read_ok``), never a
vendor's words. Log lines name only the kind of record, never a setting.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, get_args
from uuid import UUID, uuid4

import asyncpg

from agentzaaheen.core.store.audit import AuditRow, append_in
from agentzaaheen.core.store.db import Connection, Scoped, require_aware, written
from agentzaaheen.core.store.errors import StoreError, StoreErrorCode
from agentzaaheen.core.store.sealed import SealedRow, SlotKey, delete_in, put_in
from agentzaaheen.core.store.workspaces import WorkspaceRows

ConnectionStatus = Literal["live", "failing", "refused_now_writes", "disconnected", "removed"]
STATUSES: frozenset[str] = frozenset(get_args(ConnectionStatus))
Connected = Literal["connected", "rotated"]
TakenAway = Literal["disconnected", "removed"]
AuditBuild = Callable[[AuditRow | None], AuditRow]  # the policy layer's chain step (``Ledger.chained``)
# One more write in the same transaction (an OAuth connection's mailbox row, ADR-045): all of it, or none.
InTransaction = Callable[[Connection], Awaitable[None]]

MAX_SETTINGS_BYTES = 4096  # the database refuses a bigger settings object too
MAX_PROBE_CODES = 8
MAX_CODE_CHARS = 64

_CONNECTOR = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_CODE = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_]+)*$")
_ACTOR = re.compile(r"^(user|system):[A-Za-z0-9_.-]{1,64}$")


@dataclass(frozen=True)
class ConnectionRow:
    """One connection of a workspace to a connector. Nothing secret: the key is in ``sealed_secrets``."""

    id: UUID
    tenant_id: UUID
    project_id: UUID
    connector: str
    status: ConnectionStatus
    settings: dict[str, Any]
    connected_by: str
    connected_at: datetime
    rotated_at: datetime | None
    status_by: str
    status_at: datetime
    last_probe_at: datetime
    last_probe_codes: tuple[str, ...]
    last_read_at: datetime | None
    last_read_code: str | None
    created_at: datetime
    updated_at: datetime


_COLUMNS = (
    "SELECT id, tenant_id, project_id, connector, status, settings, connected_by, connected_at, rotated_at,"
    " status_by, status_at, last_probe_at, last_probe_codes, last_read_at, last_read_code, created_at,"
    " updated_at FROM agentzaaheen.workspace_connectors WHERE tenant_id = $1 AND project_id = $2"
)
_GET = _COLUMNS + " AND connector = $3 AND status <> 'removed'"
_LIST = _COLUMNS + " AND ($3 OR status <> 'removed') ORDER BY connector, created_at, id"
_LIVE = _COLUMNS + " AND status = 'live' ORDER BY connector"
_TO_READ = _COLUMNS + " AND status IN ('live', 'failing') ORDER BY connector"
# A new connection, or a new key for the one there is. A key replaced on a working (or failing)
# connection is a rotation: who connected it and when stay, its reads stay. A connection that was
# disconnected starts again: connected anew, no rotation, no read yet.
_UPSERT = """
INSERT INTO agentzaaheen.workspace_connectors AS c (id, tenant_id, project_id, connector, status, settings,
    connected_by, connected_at, status_by, status_at, last_probe_at, last_probe_codes)
VALUES ($3, $1, $2, $4, 'live', $5, $6, $7, $6, $7, $8, $9)
ON CONFLICT (tenant_id, project_id, connector) WHERE status <> 'removed' DO UPDATE SET
    status = 'live',
    settings = EXCLUDED.settings,
    connected_by = CASE WHEN c.status = 'disconnected' THEN EXCLUDED.connected_by ELSE c.connected_by END,
    connected_at = CASE WHEN c.status = 'disconnected' THEN EXCLUDED.connected_at ELSE c.connected_at END,
    rotated_at = CASE WHEN c.status = 'disconnected' THEN NULL ELSE EXCLUDED.connected_at END,
    last_read_at = CASE WHEN c.status = 'disconnected' THEN NULL ELSE c.last_read_at END,
    last_read_code = CASE WHEN c.status = 'disconnected' THEN NULL ELSE c.last_read_code END,
    status_by = EXCLUDED.status_by,
    status_at = EXCLUDED.status_at,
    last_probe_at = EXCLUDED.last_probe_at,
    last_probe_codes = EXCLUDED.last_probe_codes,
    updated_at = now()
RETURNING rotated_at IS NOT NULL
"""
# Back to live only from failing (reads work again): any other way back is a new connect with its probes.
_STATUS = """
UPDATE agentzaaheen.workspace_connectors SET status = $4, status_by = $5, status_at = $6, updated_at = now()
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3 AND status <> 'removed' AND status <> $4
    AND ($4 <> 'live' OR status = 'failing')
RETURNING id
"""
_PROBE = """
UPDATE agentzaaheen.workspace_connectors SET last_probe_at = $4, last_probe_codes = $5, updated_at = now()
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3 AND status <> 'removed'
RETURNING id
"""
_READ = """
UPDATE agentzaaheen.workspace_connectors SET last_read_at = $4, last_read_code = $5, updated_at = now()
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3 AND status <> 'removed'
RETURNING id
"""


def check_connector(connector: str) -> str:
    """A connector id as the registry names it (``stripe``); anything else is refused."""
    if not _CONNECTOR.fullmatch(connector):
        raise ValueError("a connector id is lower-case letters, digits, '-' or '_', at most 64")
    return connector


def check_actor(actor: str) -> str:
    """Who did it: ``user:<id>`` or ``system:<name>``."""
    if not _ACTOR.fullmatch(actor):
        raise ValueError("who did it is 'user:<id>' or 'system:<name>'")
    return actor


def check_code(code: str) -> str:
    """A short reason code (``probe.read_ok``), never a vendor's message."""
    if len(code) > MAX_CODE_CHARS or not _CODE.fullmatch(code):
        raise ValueError(f"a result is a short reason code (a.b_c), at most {MAX_CODE_CHARS} characters")
    return code


def check_codes(codes: Sequence[str]) -> list[str]:
    """One to :data:`MAX_PROBE_CODES` reason codes, in the order the probes ran."""
    if isinstance(codes, str):
        raise TypeError("probe results are a list of codes, not one string")
    out = [check_code(code) for code in codes]
    if not 1 <= len(out) <= MAX_PROBE_CODES:
        raise ValueError(f"a probe gives 1 to {MAX_PROBE_CODES} result codes")
    return out


def check_settings(settings: Mapping[str, Any]) -> dict[str, Any]:
    """Non-secret settings as a JSON object of at most :data:`MAX_SETTINGS_BYTES` bytes."""
    if not isinstance(settings, Mapping) or not all(isinstance(key, str) for key in settings):
        raise TypeError("settings are a JSON object with text keys")
    out = dict(settings)
    try:
        # Measured as the database prints it (", " and ": "), so what passes here passes there too.
        size = len(json.dumps(out, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise ValueError("settings must be plain JSON values") from exc
    if size > MAX_SETTINGS_BYTES:
        raise ValueError(f"settings are at most {MAX_SETTINGS_BYTES} bytes")
    return out


def check_status(status: str) -> ConnectionStatus:
    """One of :data:`STATUSES`."""
    if status not in STATUSES:
        raise ValueError(f"a connection's status is one of {sorted(STATUSES)}")
    return status  # type: ignore[return-value]  # checked against the Literal's values just above


def _row(record: asyncpg.Record) -> ConnectionRow:
    fields = dict(record)
    fields["last_probe_codes"] = tuple(fields["last_probe_codes"])
    return ConnectionRow(**fields)


class Connections:
    """Repository for the connections of the one workspace of its handle (ADR-039).

    The tenant and workspace come from the handle; a tenant-only handle is refused.
    """

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def upsert(  # noqa: PLR0913  # one connect: every fact of it, named
        self,
        connector: str,
        *,
        settings: Mapping[str, Any],
        probe_codes: Sequence[str],
        probed_at: datetime,
        by: str,
        at: datetime,
    ) -> Connected:
        """Connect ``connector`` (status ``live``), or give the connection there is a new key.

        Call it only once the key passed its probes and was sealed. Returns ``"rotated"``
        when a working, failing or refused connection got a new key (who connected it and
        when are kept), ``"connected"`` for a new one or one that had been disconnected.
        """
        require_aware(probed_at, at)
        values = (
            check_connector(connector),
            check_settings(settings),
            check_actor(by),
            at,
            probed_at,
            check_codes(probe_codes),
        )
        async with self._scope.write("a connector connection") as conn:
            rotated = await conn.fetchval(_UPSERT, *self._key, uuid4(), *values)
        return "rotated" if rotated else "connected"

    async def connect_sealed(  # noqa: PLR0913  # one connect: the sealed key and every fact of it
        self,
        connector: str,
        *,
        key: SealedRow,
        settings: Mapping[str, Any],
        probe_codes: Sequence[str],
        probed_at: datetime,
        by: str,
        at: datetime,
        audit: AuditBuild,
        more_keys: Sequence[SealedRow] = (),
        then: InTransaction | None = None,
    ) -> Connected:
        """Seal the key, connect (or rotate) and write the audit entry: all three, or none (F21 slice 4).

        ``key`` must be this connector's slot in this workspace. On a rotation the new
        ciphertext replaces the old one in the same transaction as the connection's update,
        so readers see the old key or the new one, never neither. ``more_keys`` (an OAuth
        connection's client secret beside its refresh token) are sealed in the same
        transaction, each also this connector's slot here; ``then`` runs last, inside it too.
        """
        require_aware(probed_at, at)
        for sealed in (key, *more_keys):
            if (
                sealed.slot.tenant_id,
                sealed.slot.project_id,
            ) != self._key or sealed.slot.connector != connector:
                raise StoreError(StoreErrorCode.DENIED, "a key slot of another workspace or connector")
        values = (
            check_connector(connector),
            check_settings(settings),
            check_actor(by),
            at,
            probed_at,
            check_codes(probe_codes),
        )
        async with self._scope.write("a connector connection with its sealed key") as conn:
            for sealed in (key, *more_keys):
                await put_in(conn, sealed)
            rotated = await conn.fetchval(_UPSERT, *self._key, uuid4(), *values)
            await append_in(conn, self._key[0], audit)
            if then is not None:
                await then(conn)
        return "rotated" if rotated else "connected"

    async def connect_plain(  # noqa: PLR0913  # one connect: every fact of it, named
        self,
        connector: str,
        *,
        settings: Mapping[str, Any],
        probe_codes: Sequence[str],
        probed_at: datetime,
        by: str,
        at: datetime,
        audit: AuditBuild,
    ) -> Connected:
        """Connect a service that needs no key, and write the audit entry: both, or neither (F21).

        As :meth:`connect_sealed` with nothing sealed: a connector with ``key_format: none`` (uptime)
        has no key, only its settings.
        """
        require_aware(probed_at, at)
        values = (
            check_connector(connector),
            check_settings(settings),
            check_actor(by),
            at,
            probed_at,
            check_codes(probe_codes),
        )
        async with self._scope.write("a connector connection with no key") as conn:
            rotated = await conn.fetchval(_UPSERT, *self._key, uuid4(), *values)
            await append_in(conn, self._key[0], audit)
        return "rotated" if rotated else "connected"

    async def take_away(  # noqa: PLR0913  # what, where its key is, who, when and the audit step
        self, connector: str, status: TakenAway, *, slot: SlotKey, by: str, at: datetime, audit: AuditBuild
    ) -> bool:
        """Disconnect or remove: the status, the key's deletion and the audit entry, all or none.

        False (and nothing written) if there is no such connection or it is already there.
        """
        return await self.change(connector, status, slots=(slot,), by=by, at=at, audit=audit)

    async def change(  # noqa: PLR0913  # what, its new status, its keys, who, when, the audit step
        self,
        connector: str,
        status: ConnectionStatus,
        *,
        slots: Sequence[SlotKey],
        by: str,
        at: datetime,
        audit: AuditBuild,
        read_code: str | None = None,
        then: InTransaction | None = None,
    ) -> bool:
        """A status change, the deletion of ``slots`` and the audit entry, all or none (F21, ADR-045).

        ``read_code`` also writes down why (an OAuth connection that needs reconnecting). Each slot
        must be this connector's in this workspace. False (nothing written) if there is no such
        connection, it is already there, or it may not move there (see :meth:`set_status`).
        ``then`` runs last inside the same transaction (a mailbox's sender stopped with its reader).
        """
        require_aware(at)
        for slot in slots:
            if (slot.tenant_id, slot.project_id) != self._key or slot.connector != connector:
                raise StoreError(StoreErrorCode.DENIED, "a key slot of another workspace or connector")
        values = (check_connector(connector), check_status(status), check_actor(by), at)
        code = None if read_code is None else check_code(read_code)
        async with self._scope.write("a connector taken away") as conn:
            if not written(await conn.fetchval(_STATUS, *self._key, *values)):
                return False
            for slot in slots:
                await delete_in(conn, slot)
            if code is not None:
                await conn.fetchval(_READ, *self._key, connector, at, code)
            await append_in(conn, self._key[0], audit)
            if then is not None:
                await then(conn)
        return True

    async def set_status(self, connector: str, status: str, *, by: str, at: datetime) -> bool:
        """Move the connection to ``status``. False if there is none, it is already there, or it may not.

        ``live`` is allowed only from ``failing`` (its reads work again): a disconnected or
        refused connection goes live again only through :meth:`upsert`, with fresh probes.
        ``removed`` is final.
        """
        require_aware(at)
        values = (check_connector(connector), check_status(status), check_actor(by), at)
        async with self._scope.write("a connector connection's status") as conn:
            return written(await conn.fetchval(_STATUS, *self._key, *values))

    async def record_probe(self, connector: str, codes: Sequence[str], *, at: datetime) -> bool:
        """Write down what the newest probes said (the daily recheck). False if there is no connection."""
        require_aware(at)
        values = (check_connector(connector), at, check_codes(codes))
        async with self._scope.write("a connector probe result") as conn:
            return written(await conn.fetchval(_PROBE, *self._key, *values))

    async def record_read(self, connector: str, code: str, *, at: datetime) -> bool:
        """Write down how the newest read went. False if there is no connection."""
        require_aware(at)
        values = (check_connector(connector), at, check_code(code))
        async with self._scope.write("a connector read result") as conn:
            return written(await conn.fetchval(_READ, *self._key, *values))

    async def get(self, connector: str) -> ConnectionRow | None:
        """The connection to ``connector`` that is not removed, or None."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_GET, *self._key, check_connector(connector))
        return None if record is None else _row(record)

    async def list_for_workspace(self, *, include_removed: bool = False) -> list[ConnectionRow]:
        """Every connection of the workspace, by connector; removed ones only if asked."""
        async with self._scope.connection() as conn:
            records = await conn.fetch(_LIST, *self._key, include_removed)
        return [_row(record) for record in records]


class AllConnections:
    """The tenant-wide read of live connections, one active workspace at a time behind each wall."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope

    async def list_live_all(self) -> list[ConnectionRow]:
        """Every live connection of the tenant's active workspaces, by workspace id then connector."""
        return await self._all(_LIVE)

    async def list_read_all(self) -> list[ConnectionRow]:
        """The same, with the failing ones: a connection whose reads fail is still tried, and still in use."""
        return await self._all(_TO_READ)

    async def _all(self, query: str) -> list[ConnectionRow]:
        ids = sorted(w.workspace_id for w in await WorkspaceRows(self._scope).workspaces())
        out: list[ConnectionRow] = []
        for workspace_id in ids:
            where = self._scope.within(workspace_id)
            async with where.connection() as conn:
                records = await conn.fetch(query, where.tenant_id, workspace_id)
            out.extend(_row(record) for record in records)
        return out
