"""Invites: how an owner or admin brings another person in (migration 0049, ADR-042 slice 4).

An invite gives one role (admin, member or viewer) tenant-wide (``project_id``
None) or in one workspace, lapses 72 hours after it was made, and works once.
Only the SHA-256 of its 32-byte token is kept; the token itself lives only in
the link the inviter shares, and never reaches a log, an audit entry or this
table.

Accepting (:meth:`InviteRows.accept`) adds the person, their membership and
their first passkey, marks the invite used and writes its audit entry, all in
one transaction, under a row lock on the invite: of two accepts at once exactly
one goes in, and a half-done accept leaves nothing behind. An invite that is
used, revoked, lapsed, unknown, or for a workspace no longer active is refused
the same way (None), so the answer never says which.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

import asyncpg

from agentzaaheen.core.store.audit import AuditRow, append_in
from agentzaaheen.core.store.db import Scoped, changed, require_aware, written
from agentzaaheen.core.store.passkeys import PasskeyRow, add_passkey_in

InviteRole = Literal["admin", "member", "viewer"]
AuditBuild = Callable[[AuditRow | None], AuditRow]  # the policy layer's chain step (``Ledger.chained``)

_ADD = """
INSERT INTO agentzaaheen.invites (tenant_id, invite_id, role, project_id, token_sha256, created_by,
    created_at, expires_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
"""
_PENDING = """
SELECT invite_id, role, project_id, token_sha256, created_by, created_at, expires_at, used_at, used_by,
    revoked_at, revoked_by
FROM agentzaaheen.invites
WHERE tenant_id = $1 AND used_at IS NULL AND revoked_at IS NULL AND expires_at > $2
ORDER BY created_at, invite_id
"""
_GET = """
SELECT invite_id, role, project_id, token_sha256, created_by, created_at, expires_at, used_at, used_by,
    revoked_at, revoked_by
FROM agentzaaheen.invites WHERE tenant_id = $1 AND invite_id = $2
"""
_BY_HASH = """
SELECT invite_id, role, project_id, token_sha256, created_by, created_at, expires_at, used_at, used_by,
    revoked_at, revoked_by
FROM agentzaaheen.invites WHERE tenant_id = $1 AND token_sha256 = $2
"""
_LOCK = """
SELECT invite_id, role, project_id, token_sha256, created_by, created_at, expires_at, used_at, used_by,
    revoked_at, revoked_by
FROM agentzaaheen.invites WHERE tenant_id = $1 AND token_sha256 = $2 FOR UPDATE
"""
_REVOKE = """
UPDATE agentzaaheen.invites SET revoked_at = $3, revoked_by = $4
WHERE tenant_id = $1 AND invite_id = $2 AND used_at IS NULL AND revoked_at IS NULL
"""
_USE = """
UPDATE agentzaaheen.invites SET used_at = $3, used_by = $4
WHERE tenant_id = $1 AND invite_id = $2 AND used_at IS NULL AND revoked_at IS NULL AND expires_at > $3
RETURNING invite_id
"""
_ACTIVE_WORKSPACE = """
SELECT EXISTS (SELECT 1 FROM agentzaaheen.workspaces
    WHERE tenant_id = $1 AND workspace_id = $2 AND state = 'active')
"""
_ADD_USER = """
INSERT INTO agentzaaheen.users (tenant_id, user_id, display_name, created_by, created_at)
VALUES ($1, $2, $3, $4, $5)
"""
_GRANT = """
INSERT INTO agentzaaheen.memberships (tenant_id, user_id, project_id, role, granted_by, granted_at)
VALUES ($1, $2, $3, $4, $5, $6)
"""


@dataclass(frozen=True)
class InviteRow:
    """One invite: what it gives and where, who made it, and how it ended (used, revoked or neither)."""

    invite_id: UUID
    role: InviteRole
    project_id: UUID | None
    token_sha256: bytes
    created_by: str
    created_at: datetime
    expires_at: datetime
    used_at: datetime | None = None
    used_by: str | None = None
    revoked_at: datetime | None = None
    revoked_by: str | None = None

    def pending(self, at: datetime) -> bool:
        """Whether it can still be accepted at ``at`` (not used, not revoked, not lapsed)."""
        return self.used_at is None and self.revoked_at is None and at < self.expires_at


@dataclass(frozen=True)
class Joiner:
    """The person an accepted invite adds: their new id, their name, and the passkey made on their device."""

    user_id: UUID
    display_name: str
    passkey: PasskeyRow


def _row(record: asyncpg.Record) -> InviteRow:
    values = dict(record)
    values["token_sha256"] = bytes(values["token_sha256"])
    return InviteRow(**values)


class InviteRows:
    """Repository for a tenant's invites (tenant-level, behind the tenant wall)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._tenant = scope.tenant_id

    async def add(self, row: InviteRow) -> None:
        """Keep a new invite (only the token's hash)."""
        require_aware(row.created_at, row.expires_at)
        async with self._scope.write("an invite") as conn:
            await conn.execute(
                _ADD,
                self._tenant,
                row.invite_id,
                row.role,
                row.project_id,
                row.token_sha256,
                row.created_by,
                row.created_at,
                row.expires_at,
            )

    async def pending(self, at: datetime) -> list[InviteRow]:
        """The invites that can still be accepted at ``at``, oldest first."""
        require_aware(at)
        async with self._scope.connection() as conn:
            return [_row(r) for r in await conn.fetch(_PENDING, self._tenant, at)]

    async def get(self, invite_id: UUID) -> InviteRow | None:
        """One invite, whatever its state, or None."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_GET, self._tenant, invite_id)
        return None if record is None else _row(record)

    async def by_token(self, token_sha256: bytes) -> InviteRow | None:
        """The invite a token's hash names, whatever its state, or None."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_BY_HASH, self._tenant, token_sha256)
        return None if record is None else _row(record)

    async def revoke(self, invite_id: UUID, *, by: str, at: datetime, audit: AuditBuild) -> bool:
        """Revoke a pending invite, with its audit entry. False if it was already used or revoked."""
        require_aware(at)
        async with self._scope.write("an invite's revocation") as conn:
            if not changed(await conn.execute(_REVOKE, self._tenant, invite_id, at, by)):
                return False
            await append_in(conn, self._tenant, audit)
            return True

    async def accept(
        self, token_sha256: bytes, joiner: Joiner, *, at: datetime, audit: Callable[[InviteRow], AuditBuild]
    ) -> InviteRow | None:
        """Use the invite: add the person, their membership and passkey, mark it used, audit; all or nothing.

        The invite is locked first, so two accepts of one invite cannot both go in. None (and nothing
        written) if it is unknown, used, revoked or lapsed, its workspace is no longer active, or the passkey
        is already kept.
        """
        require_aware(at, joiner.passkey.created_at)
        actor = f"user:{joiner.user_id}"
        try:
            async with self._scope.write("an accepted invite") as conn:
                record = await conn.fetchrow(_LOCK, self._tenant, token_sha256)
                invite = None if record is None else _row(record)
                if invite is None or not invite.pending(at):
                    raise _RollbackError
                if invite.project_id is not None and not await conn.fetchval(
                    _ACTIVE_WORKSPACE, self._tenant, invite.project_id
                ):
                    raise _RollbackError
                await conn.execute(
                    _ADD_USER, self._tenant, joiner.user_id, joiner.display_name, invite.created_by, at
                )
                await conn.execute(
                    _GRANT,
                    self._tenant,
                    joiner.user_id,
                    invite.project_id,
                    invite.role,
                    invite.created_by,
                    at,
                )
                if await add_passkey_in(conn, self._tenant, joiner.passkey, joiner.user_id) is None:
                    raise _RollbackError
                if not written(await conn.fetchval(_USE, self._tenant, invite.invite_id, at, actor)):
                    raise _RollbackError  # pragma: no cover  # locked and checked just above
                await append_in(conn, self._tenant, audit(invite))
        except _RollbackError:
            return None
        return invite


class _RollbackError(Exception):
    """Undo a half-done accept: no person, membership or passkey stays, and the invite stays pending."""
