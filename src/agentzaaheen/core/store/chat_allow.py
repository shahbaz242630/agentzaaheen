"""The chat's standing "Always allow" grants (migration 0060, ADR-SEC-019).

:class:`ChatAllowRows` works in the one workspace of its handle (ADR-039) and
one chat there: the project's own (``board=False``) or the Board's (``True``,
kept in Agent Zaaheen's own workspace). A grant lets one person's chat run one
kind of action on one exact target without asking again, until it expires or
is revoked. Giving one and revoking one each commit with their audit entry, in
one transaction. The app never changes or deletes a grant: it revokes it once.

The target is the action's own argument from a closed list (our own words in
step 2); log lines name only the kind of record.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import asyncpg

from agentzaaheen.core.store.audit import append_in
from agentzaaheen.core.store.connections import AuditBuild
from agentzaaheen.core.store.db import Scoped, require_aware, written

EXPIRED_BY = "system:expired"  # who revokes a grant that ran out when the same one is given again

_COLUMNS = "grant_id, person, kind, target, ask_id, granted_at, step_up_at, expires_at"
_LIVE = f"""
SELECT {_COLUMNS} FROM agentzaaheen.chat_allow_grants
WHERE tenant_id = $1 AND project_id = $2 AND for_board = $3 AND person = $4 AND kind = $5 AND target = $6
    AND revoked_at IS NULL AND expires_at > $7
"""  # noqa: S608  # fixed column names, values as parameters
_LISTED = f"""
SELECT {_COLUMNS} FROM agentzaaheen.chat_allow_grants
WHERE tenant_id = $1 AND project_id = $2 AND for_board = $3 AND revoked_at IS NULL AND expires_at > $4
ORDER BY granted_at DESC, grant_id
"""  # noqa: S608  # fixed column names, values as parameters
_EXPIRE = """
UPDATE agentzaaheen.chat_allow_grants SET revoked_at = $7, revoked_by = $8
WHERE tenant_id = $1 AND project_id = $2 AND for_board = $3 AND person = $4 AND kind = $5 AND target = $6
    AND revoked_at IS NULL AND expires_at <= $7
"""
_GIVE = """
INSERT INTO agentzaaheen.chat_allow_grants (tenant_id, project_id, grant_id, for_board, person, kind, target,
    ask_id, granted_at, step_up_at, expires_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
ON CONFLICT (tenant_id, project_id, for_board, person, kind, target) WHERE revoked_at IS NULL DO NOTHING
RETURNING grant_id
"""
_REVOKE = """
UPDATE agentzaaheen.chat_allow_grants SET revoked_at = $5, revoked_by = $6
WHERE tenant_id = $1 AND project_id = $2 AND for_board = $3 AND grant_id = $4 AND revoked_at IS NULL
RETURNING grant_id
"""


@dataclass(frozen=True)
class AllowGrant:
    """One standing grant: whose, which kind and target, from which ask, and when it was signed and ends."""

    grant_id: UUID
    person: str
    kind: str
    target: str
    ask_id: UUID
    granted_at: datetime
    step_up_at: datetime
    expires_at: datetime

    def __post_init__(self) -> None:
        require_aware(self.granted_at, self.step_up_at, self.expires_at)


def _grant(record: asyncpg.Record) -> AllowGrant:
    return AllowGrant(**dict(record))


class ChatAllowRows:
    """The standing grants of one chat in the one workspace of its handle (ADR-039)."""

    def __init__(self, scope: Scoped, *, board: bool) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace(), board)

    async def live(self, person: str, kind: str, target: str, now: datetime) -> AllowGrant | None:
        """The person's grant for exactly this kind and target that has not ended by ``now``, if any."""
        require_aware(now)
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_LIVE, *self._key, person, kind, target, now)
        return None if record is None else _grant(record)

    async def listed(self, now: datetime) -> list[AllowGrant]:
        """Every grant of this chat that has not ended by ``now``, newest first."""
        require_aware(now)
        async with self._scope.connection() as conn:
            records = await conn.fetch(_LISTED, *self._key, now)
        return [_grant(r) for r in records]

    async def give(self, grant: AllowGrant, *, audit: AuditBuild) -> bool:
        """Keep ``grant`` with its audit entry in one transaction. False (nothing written) if one is live.

        A grant for the same person, kind and target that has run out is revoked first (``system:expired``).
        """
        same = (grant.person, grant.kind, grant.target)
        values = (grant.grant_id, *self._key[2:], *same, grant.ask_id, grant.granted_at)
        async with self._scope.write("a chat action always allowed") as conn:
            await conn.execute(_EXPIRE, *self._key, *same, grant.granted_at, EXPIRED_BY)
            kept = await conn.fetchval(_GIVE, *self._key[:2], *values, grant.step_up_at, grant.expires_at)
            if not written(kept):
                return False
            await append_in(conn, self._key[0], audit)
        return True

    async def revoke(self, grant_id: UUID, *, by: str, at: datetime, audit: AuditBuild) -> bool:
        """Revoke a live grant with its audit entry in one transaction. False if none was live."""
        require_aware(at)
        async with self._scope.write("a chat action's always allow revoked") as conn:
            if not written(await conn.fetchval(_REVOKE, *self._key, grant_id, at, by)):
                return False
            await append_in(conn, self._key[0], audit)
        return True


__all__ = ["EXPIRED_BY", "AllowGrant", "ChatAllowRows"]
