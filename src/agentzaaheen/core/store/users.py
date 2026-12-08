"""The people of a tenant and what each may do: users and memberships (migration 0035, ADR-042 slice 1).

A user is one person of a tenant (a uuid and a display name), never deleted,
only disabled. A membership gives a user a role tenant-wide (``project_id``
None) or in one workspace; ``owner`` is tenant-wide only. Memberships are
revoked, never deleted. The database keeps at least one active owner once a
tenant has had one (checked at commit).

Since slice 2 the code acts as the signed-in person, ``user:<uuid>``. The
owner made by the migration keeps the old actor ``user:chairman`` in ``legacy_actor`` and the
id past approvals already hold (:data:`LEGACY_OWNER_ID`). A fresh install has
no user until its first passkey: :func:`owner_in` makes the owner then, in
the passkey's own transaction.

Names are shown, never logged or audited: rows and audit entries hold only
``user:<uuid>``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

import asyncpg

from agentzaaheen.core.store.audit import AuditRow, append_in
from agentzaaheen.core.store.db import Connection, Scoped, changed, require_aware, written

Role = Literal["owner", "admin", "member", "viewer"]
AuditBuild = Callable[[AuditRow | None], AuditRow]  # the policy layer's chain step (``Ledger.chained``)

# The person who was ``user:chairman`` before users existed:
# uuid5(NAMESPACE_URL, "agentzaaheen:user:chairman"), the id past ``actions.approved_by`` holds
# (a test checks the two agree).
LEGACY_OWNER_ID = UUID("b9e69b9c-33c1-5d78-b573-eb769e1cd17f")
LEGACY_ACTOR = "user:chairman"
IDENTITY = "system:identity"  # who made the owner: the migration, or the first passkey's set-up
DEFAULT_OWNER_NAME = "Chairman"  # as ``tenant_settings.owner_display_name`` when the tenant saved none
OWNER_LINKED = "identity.owner_linked"  # the audit action that says user:chairman is now user:<uuid>

_GET = """
SELECT user_id, display_name, created_by, created_at, disabled_at, legacy_actor
FROM agentzaaheen.users WHERE tenant_id = $1 AND user_id = $2
"""
_LIST = """
SELECT user_id, display_name, created_by, created_at, disabled_at, legacy_actor
FROM agentzaaheen.users WHERE tenant_id = $1 ORDER BY created_at, user_id
"""
_OWNERS = """
SELECT u.user_id, u.display_name, u.created_by, u.created_at, u.disabled_at, u.legacy_actor
FROM agentzaaheen.users u
JOIN agentzaaheen.memberships m ON m.tenant_id = u.tenant_id AND m.user_id = u.user_id
WHERE u.tenant_id = $1 AND m.role = 'owner' AND m.project_id IS NULL AND m.revoked_at IS NULL
    AND u.disabled_at IS NULL
ORDER BY u.legacy_actor IS NULL, u.created_at, u.user_id
"""
_MEMBERSHIPS = """
SELECT user_id, project_id, role, granted_by, granted_at, revoked_at FROM agentzaaheen.memberships
WHERE tenant_id = $1 AND user_id = $2 ORDER BY granted_at, project_id NULLS FIRST
"""
_ACTIVE_MEMBERSHIPS = """
SELECT user_id, project_id, role, granted_by, granted_at, revoked_at FROM agentzaaheen.memberships
WHERE tenant_id = $1 AND revoked_at IS NULL ORDER BY granted_at, user_id, project_id NULLS FIRST
"""
_ADD_USER = """
INSERT INTO agentzaaheen.users (tenant_id, user_id, display_name, created_by, created_at)
VALUES ($1, $2, $3, $4, $5)
"""
_GRANT = """
INSERT INTO agentzaaheen.memberships (tenant_id, user_id, project_id, role, granted_by, granted_at)
VALUES ($1, $2, $3, $4, $5, $6)
"""
_REVOKE = """
UPDATE agentzaaheen.memberships SET revoked_at = $4
WHERE tenant_id = $1 AND user_id = $2 AND project_id IS NOT DISTINCT FROM $3 AND revoked_at IS NULL
"""
_DISABLE = """
UPDATE agentzaaheen.users SET disabled_at = $3 WHERE tenant_id = $1 AND user_id = $2 AND disabled_at IS NULL
"""
# A tenant that has a passkey must have a tenant row (the owner's foreign key). A real install makes it
# at set-up; a database used only for a passkey (tests, a half-made install) gets one named as migration
# 0006 named them.
_ADD_TENANT = (
    "INSERT INTO agentzaaheen.tenants (tenant_id, name) VALUES ($1, 'Tenant') ON CONFLICT DO NOTHING"
)
_OWNER_NAME = "SELECT owner_display_name FROM agentzaaheen.tenant_settings WHERE tenant_id = $1"
# One owner is made at a time per tenant (two first passkeys at once must not make two owners).
_IDENTITY_LOCK = (
    "SELECT pg_advisory_xact_lock(hashtextextended('agentzaaheen.identity:' || $1::uuid::text, 0))"
)
_LEGACY = "SELECT user_id FROM agentzaaheen.users WHERE tenant_id = $1 AND legacy_actor IS NOT NULL"
_LINKED = "SELECT EXISTS (SELECT 1 FROM agentzaaheen.audit_log WHERE tenant_id = $1 AND action = $2)"


@dataclass(frozen=True)
class UserRow:
    """One person of a tenant. ``legacy_actor`` is ``user:chairman`` for the owner made by migration 0035."""

    user_id: UUID
    display_name: str
    created_by: str
    created_at: datetime
    disabled_at: datetime | None = None
    legacy_actor: str | None = None


@dataclass(frozen=True)
class MembershipRow:
    """One role a user has: tenant-wide when ``project_id`` is None, else in that workspace."""

    user_id: UUID
    project_id: UUID | None
    role: Role
    granted_by: str
    granted_at: datetime
    revoked_at: datetime | None = None


def _user(record: asyncpg.Record) -> UserRow:
    return UserRow(**dict(record))


async def _add_owner_in(  # noqa: PLR0913  # the connection, tenant, who, their name, by whom, when
    conn: Connection, tenant_id: UUID, user_id: UUID, display_name: str, *, by: str, at: datetime
) -> None:
    await conn.execute(_ADD_USER, tenant_id, user_id, display_name, by, at)
    await conn.execute(_GRANT, tenant_id, user_id, None, "owner", by, at)


async def owner_in(conn: Connection, tenant_id: UUID, at: datetime, new_id: UUID | None = None) -> UUID:
    """The tenant's owner, inside the caller's transaction; made first if it has none (a fresh install).

    The first passkey belongs to that person. A new owner gets ``new_id`` (the id its passkey was made
    for) or a random one, no ``legacy_actor`` (nothing old names them), and the tenant's owner name (or
    "Chairman"), so the owner, the membership and the passkey commit together or not at all.
    """
    require_aware(at)
    await conn.execute(_IDENTITY_LOCK, tenant_id)
    found = await conn.fetchrow(_OWNERS, tenant_id)
    if found is not None:
        owner: UUID = found["user_id"]
        return owner
    await conn.execute(_ADD_TENANT, tenant_id)
    name = await conn.fetchval(_OWNER_NAME, tenant_id)
    user_id = new_id or uuid4()
    await _add_owner_in(conn, tenant_id, user_id, name or DEFAULT_OWNER_NAME, by=IDENTITY, at=at)
    return user_id


async def owners_in(conn: Connection, tenant_id: UUID) -> list[UUID]:
    """The tenant's active owners' ids, inside the caller's transaction (the old owner first)."""
    return [r["user_id"] for r in await conn.fetch(_OWNERS, tenant_id)]


class UserRows:
    """Repository for a tenant's users and memberships (tenant-level, behind the tenant wall)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._tenant = scope.tenant_id

    async def get(self, user_id: UUID) -> UserRow | None:
        """One user, or None if this tenant has no such user."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_GET, self._tenant, user_id)
        return None if record is None else _user(record)

    async def users(self) -> list[UserRow]:
        """Every user of the tenant, disabled ones too, oldest first."""
        async with self._scope.connection() as conn:
            return [_user(r) for r in await conn.fetch(_LIST, self._tenant)]

    async def owners(self) -> list[UserRow]:
        """The tenant's active owners (membership not revoked, user not disabled); the old owner first."""
        async with self._scope.connection() as conn:
            return [_user(r) for r in await conn.fetch(_OWNERS, self._tenant)]

    async def memberships(self, user_id: UUID) -> list[MembershipRow]:
        """Every membership of one user, revoked ones too, oldest first."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_MEMBERSHIPS, self._tenant, user_id)
        return [MembershipRow(**dict(r)) for r in rows]

    async def owner(self, at: datetime) -> UUID:
        """The tenant's owner, made now if it has none (as a fresh install's first passkey would)."""
        async with self._scope.write("the tenant's owner") as conn:
            return await owner_in(conn, self._tenant, at)

    async def add_owner(self, user_id: UUID, display_name: str, *, by: str, at: datetime) -> None:
        """Add a user who owns the whole tenant: the user and the membership, both or neither."""
        require_aware(at)
        async with self._scope.write("an owner") as conn:
            await _add_owner_in(conn, self._tenant, user_id, display_name, by=by, at=at)

    async def revoke(self, user_id: UUID, project_id: UUID | None, *, at: datetime) -> bool:
        """Revoke a user's active membership in one scope. False if none was active.

        Revoking the tenant's last active owner is refused when the change commits.
        """
        require_aware(at)
        async with self._scope.write("a membership's revocation") as conn:
            return changed(await conn.execute(_REVOKE, self._tenant, user_id, project_id, at))

    async def disable(self, user_id: UUID, *, at: datetime) -> bool:
        """Disable a user for good. False if unknown or already disabled.

        Disabling the tenant's last active owner is refused when the change commits.
        """
        require_aware(at)
        async with self._scope.write("a user's disabling") as conn:
            return changed(await conn.execute(_DISABLE, self._tenant, user_id, at))

    async def active_memberships(self) -> list[MembershipRow]:
        """Every active membership of the tenant, oldest first (for the Members page)."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_ACTIVE_MEMBERSHIPS, self._tenant)
        return [MembershipRow(**dict(r)) for r in rows]

    async def change(  # noqa: PLR0913  # who, where, to what, by whom, when, and its audit entry
        self,
        user_id: UUID,
        project_id: UUID | None,
        role: Role | None,
        *,
        by: str,
        at: datetime,
        audit: AuditBuild,
    ) -> bool:
        """Give ``user_id`` the role ``role`` in one scope (None: take their role there away), all or nothing.

        Their active membership in that scope, if any, is revoked and a new one granted, with its audit
        entry, in one transaction. False if nothing was there to take away. Taking away the tenant's last
        active owner is refused when the change commits (``StoreError`` REJECTED).
        """
        require_aware(at)
        async with self._scope.write("a person's role") as conn:
            status = await conn.execute(_REVOKE, self._tenant, user_id, project_id, at)
            if role is None and not changed(status):
                return False
            if role is not None:
                await conn.execute(_GRANT, self._tenant, user_id, project_id, role, by, at)
            await append_in(conn, self._tenant, audit)
            return True

    async def disable_with(self, user_id: UUID, *, at: datetime, audit: AuditBuild) -> bool:
        """Disable a user for good with its audit entry, in one transaction. False if unknown or disabled.

        Disabling the tenant's last active owner is refused when the change commits.
        """
        require_aware(at)
        async with self._scope.write("a user's disabling") as conn:
            if not changed(await conn.execute(_DISABLE, self._tenant, user_id, at)):
                return False
            await append_in(conn, self._tenant, audit)
            return True

    async def link_legacy_owner(self, audit: AuditBuild) -> UUID | None:
        """Write the one audit entry that says ``user:chairman`` is now ``user:<uuid>``; once per tenant.

        Returns the owner's id if the entry was written now, or None when the tenant has no owner from
        before users existed (a fresh install) or the entry is already in its audit log. Checked and
        written under one lock, so two start-ups at once write it once.
        """
        async with self._scope.write("the owner's link to user:chairman") as conn:
            await conn.execute(_IDENTITY_LOCK, self._tenant)
            user_id = await conn.fetchval(_LEGACY, self._tenant)
            if user_id is None or await conn.fetchval(_LINKED, self._tenant, OWNER_LINKED):
                written(None)
                return None
            await append_in(conn, self._tenant, audit)
            linked: UUID = user_id
            return linked
