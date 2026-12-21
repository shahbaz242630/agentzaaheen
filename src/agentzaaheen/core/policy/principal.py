"""Who is acting: a :class:`Principal`, built by the session gate from the signed-in person (ADR-042 slice 2).

Every policy call takes one instead of assuming the Chairman. A person is a
user of the tenant (a uuid) with the roles their active memberships give them:
tenant-wide (``tenant_role``: owner, admin, member or viewer) and in single
workspaces (``workspace_roles``, ADR-042 slice 4). Rows and audit entries name
them ``user:<uuid>`` and never a name. The three system actors (``ai-operator``,
``agent-auditor``, ``board``) are principals too, with no user id.

``role`` is the role that counts where the request is: tenant-wide outside a
workspace, and inside one (:meth:`Principal.in_workspace`, set by the workspace door)
the higher of the tenant role and that workspace's role. A person who belongs
to some workspaces only has no tenant role; outside their workspaces they may
only manage their own account (the session gate keeps them off every
tenant-wide route), so their ``role`` there is the lowest, ``viewer``. A
workspace they have no role in does not exist for them (:meth:`Principal.sees`).

:func:`principal_of` reads the roles from ``memberships`` each time it is asked:
a disabled user, or one with no active membership at all, is nobody here.

Old rows and audit entries keep the actor ``user:chairman`` for good (the audit
chain hashes them). :func:`display_names` shows them under the owner's name,
through ``users.legacy_actor``; nothing old is ever rewritten.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator

from agentzaaheen.core.policy.access import PEOPLE, Channel, Operation, Role, authorize
from agentzaaheen.core.store import Database, MembershipRow, UserRows

_SYSTEM_ACTORS = {
    Role.AI_OPERATOR: "system:ai-operator",
    Role.AGENT_AUDITOR: "system:agent-auditor",
    Role.BOARD: "system:board",  # ADR-051: never a person's role
}
_PEOPLES_ROLES = frozenset(r.value for r in PEOPLE)
OTHER_USER = "step_up.other_user"  # a step-up signed by someone other than the person acting
# A person as new rows and audit entries name them (``user:chairman`` is only ever read, never written).
_PERSON = re.compile(r"^user:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def is_person(actor: str) -> bool:
    """Whether ``actor`` names a person as new rows do: ``user:<uuid>``."""
    return _PERSON.fullmatch(actor) is not None


def may_on_dashboard(role: Role, operation: Operation, now: datetime) -> bool:
    """Whether ``role`` may do ``operation`` on the dashboard with a passkey signed just now.

    Asked before a signature is checked, so nobody signs for a change their role could never make.
    """
    return authorize(role, operation, Channel.DASHBOARD, step_up_at=now, now=now).allowed


def _higher(*roles: Role | None) -> Role | None:
    """The highest of the people's roles given (None if none is given)."""
    found = [r for r in roles if r is not None]
    return max(found, key=PEOPLE.index) if found else None


class Principal(BaseModel):
    """One person of the tenant and their effective role, or one of the system actors (no user id).

    ``tenant_role`` defaults to ``role`` for a person (a tenant-wide role, as before workspace roles);
    ``None`` means the person belongs to some workspaces only (``workspace_roles``).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Role
    user_id: UUID | None = None
    tenant_role: Role | None = None
    workspace_roles: tuple[tuple[UUID, Role], ...] = ()

    @model_validator(mode="before")
    @classmethod
    def _tenant_role_defaults_to_role(cls, data: Any) -> Any:  # noqa: ANN401  # pydantic hands over raw input
        if isinstance(data, dict) and "tenant_role" not in data and data.get("user_id") is not None:
            return {**data, "tenant_role": data.get("role")}
        return data

    @model_validator(mode="after")
    def _person_has_an_id(self) -> Principal:
        if (self.role in PEOPLE) != (self.user_id is not None):
            raise ValueError("a person has a user id; a system actor has none")
        if self.user_id is None and (self.tenant_role is not None or self.workspace_roles):
            raise ValueError("a system actor has no memberships")
        if self.tenant_role is not None and self.tenant_role not in PEOPLE:
            raise ValueError("a tenant role is a person's role")
        if any(r not in PEOPLE or r is Role.OWNER for _, r in self.workspace_roles):
            raise ValueError("a workspace role is admin, member or viewer")
        return self

    def role_in(self, workspace_id: UUID | None) -> Role | None:
        """This person's role tenant-wide (``None``) or in one workspace (the higher of the two); None: none.

        A system actor has no role in any scope here.
        """
        if self.user_id is None:
            return None
        if workspace_id is None:
            return self.tenant_role
        return _higher(self.tenant_role, dict(self.workspace_roles).get(workspace_id))

    def sees(self, workspace_id: UUID) -> bool:
        """Whether this workspace exists for this principal: a tenant-wide role, or a role in it."""
        return self.user_id is None or self.role_in(workspace_id) is not None

    def in_workspace(self, workspace_id: UUID) -> Principal:
        """This principal inside one workspace: ``role`` becomes their role there (they must have one)."""
        if self.user_id is None:
            return self
        inside = self.role_in(workspace_id)
        if inside is None:
            raise ValueError("no role in that workspace")
        return self.model_copy(update={"role": inside})

    @property
    def actor(self) -> str:
        """How rows and audit entries name this principal: ``user:<uuid>`` or ``system:<role>``."""
        if self.user_id is None:
            return _SYSTEM_ACTORS[self.role]
        return f"user:{self.user_id}"

    @classmethod
    def system(cls, role: Role) -> Principal:
        """One of the system actors (``ai-operator``, ``agent-auditor`` or ``board``)."""
        return cls(role=role)

    def signed_by(self, user_id: UUID | None) -> bool:
        """Whether a passkey step-up signed by ``user_id`` is this principal's own."""
        return self.user_id is not None and self.user_id == user_id


async def principal_of(db: Database, tenant_id: UUID, user_id: UUID) -> Principal | None:
    """The person ``user_id`` with their roles now, or None if disabled, unknown or with no membership."""
    rows = UserRows(db.scoped(tenant_id))
    user = await rows.get(user_id)
    if user is None or user.disabled_at is not None:
        return None
    return principal_from(user_id, await rows.memberships(user_id))


def principal_from(user_id: UUID, memberships: Iterable[MembershipRow]) -> Principal | None:
    """The person ``user_id`` with the roles their active ``memberships`` give, or None if they give none."""
    tenant_role: Role | None = None
    in_workspaces: dict[UUID, Role] = {}
    for m in memberships:
        if m.revoked_at is not None or m.user_id != user_id or m.role not in _PEOPLES_ROLES:
            continue  # a system actor's name (e.g. "board") is never a person's role (ADR-051)
        if m.project_id is None:
            tenant_role = _higher(tenant_role, Role(m.role))
        else:
            in_workspaces[m.project_id] = (
                _higher(in_workspaces.get(m.project_id), Role(m.role)) or Role.VIEWER
            )
    if tenant_role is None and not in_workspaces:
        return None
    return Principal(
        role=tenant_role or Role.VIEWER,
        user_id=user_id,
        tenant_role=tenant_role,
        workspace_roles=tuple(sorted(in_workspaces.items(), key=lambda pair: str(pair[0]))),
    )


async def owner_of(db: Database, tenant_id: UUID) -> Principal | None:
    """The tenant's first active owner (the one from before users existed first), or None if it has none.

    Used where no one signs in: the dashboard started without sign-in, and our server's copy.
    """
    owners = await UserRows(db.scoped(tenant_id)).owners()
    return None if not owners else Principal(role=Role.OWNER, user_id=owners[0].user_id)


async def owner_made(db: Database, tenant_id: UUID, *, at: datetime) -> Principal:
    """The tenant's owner, made now if it has none: who a dashboard with no sign-in acts for.

    A fresh install started without sign-in has no passkey, so nothing made its owner yet; the owner is
    made here as the first passkey would make them (random id, the tenant's owner name).
    """
    return Principal(role=Role.OWNER, user_id=await UserRows(db.scoped(tenant_id)).owner(at))


async def display_names(db: Database, tenant_id: UUID) -> dict[str, str]:
    """Each person's actor (``user:<uuid>``, and ``user:chairman`` for the owner from before) → their name."""
    names: dict[str, str] = {}
    for user in await UserRows(db.scoped(tenant_id)).users():
        names[f"user:{user.user_id}"] = user.display_name
        if user.legacy_actor is not None:
            names[user.legacy_actor] = user.display_name
    return names
