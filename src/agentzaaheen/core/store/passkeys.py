"""Passkey rows: the public half of the owner's passkey (ADR-SEC-007).

Only public data is kept: credential id, public key, signature counter, the
host name it was made for (``rp_id``) and whose it is (``user_id``, migration
0035). At most one passkey is active per tenant (a unique index in the
database). The first is added only while none is active; a lost one is
replaced by revoking it and adding the new one in one transaction, so the old
row stays on record, and the new one belongs to the same person.

Each passkey belongs to the tenant's owner (one owner per tenant until ADR-042
slice 3). On a fresh install the first passkey makes that owner, in the same
transaction (:func:`~agentzaaheen.core.store.users.owner_in`): the owner, the
membership and the passkey are saved together or not at all.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from agentzaaheen.core.store.db import Connection, Scoped, require_aware, written
from agentzaaheen.core.store.users import owner_in

_ACTIVE = """
SELECT credential_id, public_key, sign_count, created_by, created_at, last_used_at, rp_id, user_id
FROM agentzaaheen.passkeys WHERE tenant_id = $1 AND revoked_at IS NULL
"""
_ADD = """
INSERT INTO agentzaaheen.passkeys (tenant_id, credential_id, public_key, sign_count, created_by, created_at,
    rp_id, user_id)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
ON CONFLICT DO NOTHING
RETURNING credential_id
"""
_REVOKE = """
UPDATE agentzaaheen.passkeys SET revoked_at = $2 WHERE tenant_id = $1 AND revoked_at IS NULL
RETURNING user_id
"""
_USED = """
UPDATE agentzaaheen.passkeys SET sign_count = $3, last_used_at = $4
WHERE tenant_id = $1 AND credential_id = $2 AND revoked_at IS NULL AND sign_count <= $3
RETURNING credential_id
"""


@dataclass(frozen=True)
class PasskeyRow:
    """One stored passkey (public data only).

    ``rp_id`` is the host name it was made at; ``user_id`` whose it is, filled in by the store when saved.
    ``created_by`` left empty means the person it belongs to added it: the store writes ``user:<their id>``.
    """

    credential_id: bytes
    public_key: bytes
    sign_count: int
    created_by: str
    created_at: datetime
    last_used_at: datetime | None = None
    rp_id: str = "localhost"
    user_id: UUID | None = None


class PasskeyRows:
    """Repository for passkeys."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._tenant = scope.tenant_id

    async def active(self) -> PasskeyRow | None:
        """The tenant's one active passkey, or None."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_ACTIVE, self._tenant)
        return None if record is None else PasskeyRow(**dict(record))

    async def _add_in(self, conn: Connection, row: PasskeyRow, user_id: UUID) -> object:
        return await conn.fetchval(
            _ADD,
            self._tenant,
            row.credential_id,
            row.public_key,
            row.sign_count,
            row.created_by or f"user:{user_id}",  # empty: the person it belongs to added it
            row.created_at,
            row.rp_id,
            user_id,
        )

    async def add_first(self, row: PasskeyRow) -> bool:
        """Store the first passkey, for the owner (made now on a fresh install). False if one is active.

        All or nothing: when no passkey goes in, an owner made for it does not stay either.
        """
        require_aware(row.created_at)
        try:
            async with self._scope.write("the owner's first passkey") as conn:
                owner = await owner_in(conn, self._tenant, row.created_at)
                if not written(await self._add_in(conn, row, owner)):
                    raise _RollbackError
        except _RollbackError:
            return False
        return True

    async def replace(self, row: PasskeyRow) -> bool:
        """Revoke the active passkey and add ``row`` for the same person, all or nothing.

        False if the new one was not added.
        """
        require_aware(row.created_at)
        try:
            async with self._scope.write("a replacement passkey") as conn:
                revoked = await conn.fetch(_REVOKE, self._tenant, row.created_at)
                owner = (
                    revoked[0]["user_id"] if revoked else await owner_in(conn, self._tenant, row.created_at)
                )
                added = await self._add_in(conn, row, owner)
                if added is None:  # e.g. the very same credential again
                    raise _RollbackError
        except _RollbackError:
            return False
        return True

    async def record_use(self, credential_id: bytes, sign_count: int, at: datetime) -> bool:
        """Move the counter forward after a verified use. False if unknown, revoked or going backwards."""
        require_aware(at)
        async with self._scope.write("a passkey's use counter") as conn:
            return written(await conn.fetchval(_USED, self._tenant, credential_id, sign_count, at))


class _RollbackError(Exception):
    """Undo a half-done write (the old passkey stays active; an owner made for it goes too)."""
