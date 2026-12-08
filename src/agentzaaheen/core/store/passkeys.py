"""Passkey rows: the public half of each person's passkeys (ADR-SEC-007, ADR-042).

Only public data is kept: credential id, public key, signature counter, the
host name it was made for (``rp_id``), whose it is (``user_id``, migration
0035), its name and when it was last used (migration 0038). A person may keep
up to 10 active passkeys, one per device; the database refuses an 11th and
refuses to revoke a person's last one (checked at commit). A passkey is found
by its credential id, which the browser's answer names.

Revoked passkeys stay on record; nothing is ever deleted. Recovery (the
start-up code at the host's terminal) adds a new passkey for an owner and, by
default, revokes that owner's others, with its audit entry, in one
transaction.

On a fresh install the first passkey makes the owner, in the same transaction
(:func:`~agentzaaheen.core.store.users.owner_in`): the owner, the membership
and the passkey are saved together or not at all. It is added only while the
tenant has no active passkey, checked under the identity lock, so two first
set-ups at once cannot both win.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from agentzaaheen.core.store.audit import AuditRow, append_in
from agentzaaheen.core.store.db import Connection, Scoped, require_aware, written
from agentzaaheen.core.store.users import owner_in, owners_in

MAX_ACTIVE = 10  # active passkeys per person (the database checks it too)
DEFAULT_NAME = "Passkey"  # what passkeys kept before migration 0038 are called

_NEWEST = """
SELECT credential_id, public_key, sign_count, created_by, created_at, last_used_at, rp_id, user_id, name
FROM agentzaaheen.passkeys WHERE tenant_id = $1 AND revoked_at IS NULL
ORDER BY created_at DESC, credential_id LIMIT 1
"""
_OF_USER = """
SELECT credential_id, public_key, sign_count, created_by, created_at, last_used_at, rp_id, user_id, name
FROM agentzaaheen.passkeys WHERE tenant_id = $1 AND user_id = $2 AND revoked_at IS NULL
ORDER BY created_at, credential_id
"""
_BY_CREDENTIAL = """
SELECT credential_id, public_key, sign_count, created_by, created_at, last_used_at, rp_id, user_id, name
FROM agentzaaheen.passkeys WHERE tenant_id = $1 AND credential_id = $2 AND revoked_at IS NULL
"""
_ANY_ACTIVE = """
SELECT EXISTS (SELECT 1 FROM agentzaaheen.passkeys WHERE tenant_id = $1 AND revoked_at IS NULL)
"""
_ADD = """
INSERT INTO agentzaaheen.passkeys (tenant_id, credential_id, public_key, sign_count, created_by, created_at,
    rp_id, user_id, name)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
ON CONFLICT DO NOTHING
RETURNING credential_id
"""
_LOCK_PERSON = "SELECT agentzaaheen.passkeys_lock_person($1, $2)"
_REVOKE_OTHERS = """
UPDATE agentzaaheen.passkeys SET revoked_at = $3 WHERE tenant_id = $1 AND user_id = $2 AND revoked_at IS NULL
RETURNING credential_id
"""
_REVOKE_ONE = """
UPDATE agentzaaheen.passkeys SET revoked_at = $4
WHERE tenant_id = $1 AND user_id = $2 AND credential_id = $3 AND revoked_at IS NULL
RETURNING credential_id
"""
_RENAME = """
UPDATE agentzaaheen.passkeys SET name = $4
WHERE tenant_id = $1 AND user_id = $2 AND credential_id = $3 AND revoked_at IS NULL
RETURNING credential_id
"""
_USED = """
UPDATE agentzaaheen.passkeys SET sign_count = $3, last_used_at = $4
WHERE tenant_id = $1 AND credential_id = $2 AND revoked_at IS NULL AND sign_count <= $3
RETURNING credential_id
"""

# The audit entry a recovery writes in its own transaction, once it knows whose passkey it is and how
# many of their passkeys it revoked: (owner, revoked) -> the chain step (``Ledger.chained``).
RecoveryAudit = Callable[[UUID, int], Callable[[AuditRow | None], AuditRow]]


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
    name: str = DEFAULT_NAME


@dataclass(frozen=True)
class Recovered:
    """A recovery that went in: whose new passkey it is, and how many of their old ones were revoked."""

    user_id: UUID
    revoked: int


async def add_passkey_in(conn: Connection, tenant_id: UUID, row: PasskeyRow, user_id: UUID) -> object:
    """Add ``row`` for ``user_id`` in the caller's transaction; its credential id, or None if already kept.

    Used by the store's own writes and by accepting an invite (the person, their membership and their
    first passkey in one transaction).
    """
    require_aware(row.created_at)
    return await conn.fetchval(
        _ADD,
        tenant_id,
        row.credential_id,
        row.public_key,
        row.sign_count,
        row.created_by or f"user:{user_id}",  # empty: the person it belongs to added it
        row.created_at,
        row.rp_id,
        user_id,
        row.name,
    )


class PasskeyRows:
    """Repository for passkeys."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._tenant = scope.tenant_id

    async def active(self) -> PasskeyRow | None:
        """The tenant's newest active passkey (anyone's), or None if it has none."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_NEWEST, self._tenant)
        return None if record is None else PasskeyRow(**dict(record))

    async def of_user(self, user_id: UUID) -> list[PasskeyRow]:
        """One person's active passkeys, oldest first."""
        async with self._scope.connection() as conn:
            return [PasskeyRow(**dict(r)) for r in await conn.fetch(_OF_USER, self._tenant, user_id)]

    async def by_credential(self, credential_id: bytes) -> PasskeyRow | None:
        """The active passkey with this credential id, whoever's it is; None if unknown or revoked."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_BY_CREDENTIAL, self._tenant, credential_id)
        return None if record is None else PasskeyRow(**dict(record))

    async def _add_in(self, conn: Connection, row: PasskeyRow, user_id: UUID) -> object:
        return await add_passkey_in(conn, self._tenant, row, user_id)

    async def add_first(self, row: PasskeyRow, new_owner: UUID | None = None) -> bool:
        """Store the tenant's first passkey, for its owner (made now, as ``new_owner``, on a fresh install).

        False if any passkey is active. All or nothing: when no passkey goes in, an owner made for it does
        not stay either. The owner is found or made under the identity lock, so of two first set-ups at
        once the second sees the first one's passkey and is refused.
        """
        require_aware(row.created_at)
        try:
            async with self._scope.write("the owner's first passkey") as conn:
                owner = await owner_in(conn, self._tenant, row.created_at, new_owner)
                if await conn.fetchval(_ANY_ACTIVE, self._tenant):
                    raise _RollbackError
                # Only a revoked passkey's very credential conflicts here, and no device makes one again.
                if not written(await self._add_in(conn, row, owner)):  # pragma: no cover
                    raise _RollbackError
        except _RollbackError:
            return False
        return True

    async def add(self, row: PasskeyRow, user_id: UUID) -> bool:
        """Add another passkey for ``user_id``. False if that credential is already kept.

        An 11th active passkey is refused by the database (``StoreError`` REJECTED).
        """
        require_aware(row.created_at)
        async with self._scope.write("another passkey") as conn:
            return written(await self._add_in(conn, row, user_id))

    async def recover(
        self, row: PasskeyRow, owner: UUID | None, *, revoke_others: bool, audit: RecoveryAudit
    ) -> Recovered | None:
        """Add ``row`` for an owner and, with ``revoke_others``, revoke their other passkeys, all or nothing.

        ``owner`` must be one of the tenant's active owners; None means its first owner (one is made if
        the tenant has none yet). The audit entry is written in the same transaction. None if ``owner``
        is not an active owner or the new passkey was not added (e.g. the very same credential again).
        """
        require_aware(row.created_at)
        try:
            async with self._scope.write("a recovered owner's passkey") as conn:
                owners = await owners_in(conn, self._tenant)
                if owner is None:
                    owner = owners[0] if owners else await owner_in(conn, self._tenant, row.created_at)
                elif owner not in owners:
                    raise _RollbackError
                await conn.execute(_LOCK_PERSON, self._tenant, owner)
                revoked = (
                    await conn.fetch(_REVOKE_OTHERS, self._tenant, owner, row.created_at)
                    if revoke_others
                    else []
                )
                if await self._add_in(conn, row, owner) is None:
                    raise _RollbackError
                await append_in(conn, self._tenant, audit(owner, len(revoked)))
        except _RollbackError:
            return None
        return Recovered(owner, len(revoked))

    async def revoke(self, credential_id: bytes, user_id: UUID, at: datetime) -> bool:
        """Revoke one of ``user_id``'s own active passkeys. False if it is not theirs or not active.

        Revoking a person's last active passkey is refused when the change commits (``StoreError``).
        """
        require_aware(at)
        async with self._scope.write("a passkey's revocation") as conn:
            await conn.execute(_LOCK_PERSON, self._tenant, user_id)
            return written(await conn.fetchval(_REVOKE_ONE, self._tenant, user_id, credential_id, at))

    async def rename(self, credential_id: bytes, user_id: UUID, name: str) -> bool:
        """Rename one of ``user_id``'s own active passkeys. False if it is not theirs or not active."""
        async with self._scope.write("a passkey's name") as conn:
            return written(await conn.fetchval(_RENAME, self._tenant, user_id, credential_id, name))

    async def record_use(self, credential_id: bytes, sign_count: int, at: datetime) -> bool:
        """Move the counter forward after a verified use. False if unknown, revoked or going backwards."""
        require_aware(at)
        async with self._scope.write("a passkey's use counter") as conn:
            return written(await conn.fetchval(_USED, self._tenant, credential_id, sign_count, at))


class _RollbackError(Exception):
    """Undo a half-done write (nothing is revoked or added; an owner made for it goes too)."""
