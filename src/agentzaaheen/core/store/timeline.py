"""Each workspace's timeline: what changed and when, kept for good (migration 0057, V1 review item 5).

One row per change, never one per check: a site going down or back up, a
hosted backend pausing or breaking, a project's health moving between colours,
and later kinds (such as an agent's finished work) in the same table. The app may only add and read rows.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from agentzaaheen.core.store.db import Scoped, require_aware

SITE_DOWN = "site.down"
SITE_UP = "site.up"
HEALTH_CHANGED = "health.changed"
BACKEND_CHANGED = "backend.changed"  # a hosted backend: never "the site is down"
MAX_CHANGES = 500  # one day's changes shown at most (a flapping site cannot flood a page)

_ADD = """
INSERT INTO agentzaaheen.timeline (tenant_id, project_id, at, kind, from_state, to_state, line)
VALUES ($1, $2, $3, $4, $5, $6, $7)
"""
_BETWEEN = """
SELECT at, kind, from_state, to_state, line FROM agentzaaheen.timeline
WHERE tenant_id = $1 AND project_id = $2 AND at >= $3 AND at < $4
ORDER BY at, seq LIMIT $5
"""
_LAST = """
SELECT at, kind, from_state, to_state, line FROM agentzaaheen.timeline
WHERE tenant_id = $1 AND project_id = $2 AND kind = $3
ORDER BY seq DESC LIMIT 1
"""


@dataclass(frozen=True)
class Change:
    """One change: when, its kind, the state it moved from (``None``: the first one) and to, in words."""

    at: datetime
    kind: str
    from_state: str | None
    to_state: str
    line: str


class Timeline:
    """The timeline of the one workspace of its handle."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def add(self, change: Change) -> None:
        """Keep one change (for good)."""
        require_aware(change.at)
        async with self._scope.write("a timeline change") as conn:
            await conn.execute(
                _ADD, *self._key, change.at, change.kind, change.from_state, change.to_state, change.line
            )

    async def between(self, start: datetime, end: datetime) -> list[Change]:
        """The changes from ``start`` up to (not including) ``end``, oldest first."""
        require_aware(start, end)
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_BETWEEN, *self._key, start, end, MAX_CHANGES)
        return [Change(**dict(row)) for row in rows]

    async def last(self, kind: str) -> Change | None:
        """The newest change of ``kind``, or ``None`` if there has been none."""
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(_LAST, *self._key, kind)
        return None if row is None else Change(**dict(row))
