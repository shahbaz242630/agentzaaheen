"""Custom plugin rows: uploaded for review, removed (migration 0024; ADR-041 slice 4a).

The store keeps what it is told under the database's rules: one live row per
name; what was uploaded never changes; a removed row never changes again.
Whether a plugin may be uploaded at all (its zip, its name) and who may
upload or remove one is the policy layer's job. ``review`` is the reviewed
plugin as plain JSON (the registry's ``PluginUpload``); the list of live
plugins leaves out each file's text, which only the one plugin's review needs.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import asyncpg

from agentzaaheen.core.store.db import Scoped, require_aware, written

MAX_PLUGINS = 20  # per tenant, live ones

# The list: everything but the files' text (``review`` without "files", plus each file without "text").
_LIVE = """
SELECT id, name, layout, fingerprint, size, status, added_by, added_at,
    (review - 'files') || jsonb_build_object('files', COALESCE(
        (SELECT jsonb_agg(f - 'text') FROM jsonb_array_elements(review -> 'files') AS f),
        '[]'::jsonb)) AS review
FROM agentzaaheen.custom_plugins
WHERE tenant_id = $1 AND status <> 'removed' ORDER BY added_at, id LIMIT 20
"""
_GET = """
SELECT id, name, layout, fingerprint, size, status, added_by, added_at, review
FROM agentzaaheen.custom_plugins
WHERE tenant_id = $1 AND name = $2 AND status <> 'removed'
"""
_COUNT = "SELECT count(*) FROM agentzaaheen.custom_plugins WHERE tenant_id = $1 AND status <> 'removed'"
_ADD = """
INSERT INTO agentzaaheen.custom_plugins
    (id, tenant_id, name, layout, fingerprint, size, review, status, added_by, added_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, 'requested', $8, $9)
ON CONFLICT (tenant_id, name) WHERE status <> 'removed' DO NOTHING
RETURNING id
"""
_REMOVE = """
UPDATE agentzaaheen.custom_plugins SET status = 'removed', removed_by = $3, removed_at = $4
WHERE tenant_id = $1 AND name = $2 AND status <> 'removed'
RETURNING id
"""


@dataclass(frozen=True)
class NewPlugin:
    """A plugin to keep: its review (plain JSON) and the columns taken from it."""

    id: UUID
    name: str
    layout: str
    fingerprint: str
    size: int
    review: dict[str, Any]


@dataclass(frozen=True)
class CustomPluginRow:
    """One uploaded plugin that is not removed. ``review`` may leave out the files' text (the list)."""

    id: UUID
    name: str
    layout: str
    fingerprint: str
    size: int
    status: str
    added_by: str
    added_at: datetime
    review: dict[str, Any]


def _row(record: asyncpg.Record) -> CustomPluginRow:
    return CustomPluginRow(
        id=record["id"],
        name=record["name"],
        layout=record["layout"],
        fingerprint=record["fingerprint"],
        size=record["size"],
        status=record["status"],
        added_by=record["added_by"],
        added_at=record["added_at"],
        review=dict(record["review"]),
    )


class CustomPluginRows:
    """Repository for one tenant's uploaded plugins."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._tenant = scope.tenant_id

    async def live(self) -> list[CustomPluginRow]:
        """Every plugin not removed, oldest first, without the files' text."""
        async with self._scope.connection() as conn:
            records = await conn.fetch(_LIVE, self._tenant)
        return [_row(r) for r in records]

    async def get(self, name: str) -> CustomPluginRow | None:
        """The live plugin called ``name`` with its whole review, or None."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_GET, self._tenant, name)
        return None if record is None else _row(record)

    async def add(self, plugin: NewPlugin, *, added_by: str, added_at: datetime) -> bool:
        """Keep an uploaded plugin as a request. False if a live one has that name, or the list is full."""
        require_aware(added_at)
        async with self._scope.write("a custom plugin uploaded") as conn:
            if await conn.fetchval(_COUNT, self._tenant) >= MAX_PLUGINS:
                return False
            return written(
                await conn.fetchval(
                    _ADD,
                    plugin.id,
                    self._tenant,
                    plugin.name,
                    plugin.layout,
                    plugin.fingerprint,
                    plugin.size,
                    plugin.review,
                    added_by,
                    added_at,
                )
            )

    async def remove(self, name: str, *, by: str, at: datetime) -> bool:
        """Mark the live plugin ``name`` removed (the row is kept). False if there is none."""
        require_aware(at)
        async with self._scope.write("a custom plugin removed") as conn:
            return written(await conn.fetchval(_REMOVE, self._tenant, name, by, at))
