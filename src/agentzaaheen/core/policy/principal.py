"""Who is acting: a :class:`Principal`, built by the session gate from the signed-in person (ADR-042 slice 2).

Every policy call takes one instead of assuming the Chairman. A person is a
user of the tenant (a uuid) with the role their active tenant-wide membership
gives them (owner, admin, member or viewer); rows and audit entries name them
``user:<uuid>`` and never a name. The two system actors (``ai-operator``,
``agent-auditor``) are principals too, with no user id.

:func:`principal_of` reads the role from ``memberships`` each time it is asked:
a disabled user, or one with no active tenant-wide membership, is nobody here.
Workspace roles come with ADR-042 slice 4.

Old rows and audit entries keep the actor ``user:chairman`` for good (the audit
chain hashes them). :func:`display_names` shows them under the owner's name,
through ``users.legacy_actor``; nothing old is ever rewritten.
"""

from __future__ import annotations

import re
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator

from agentzaaheen.core.policy.access import PEOPLE, Channel, Operation, Role, authorize
from agentzaaheen.core.store import Database, UserRows

_SYSTEM_ACTORS = {Role.AI_OPERATOR: "system:ai-operator", Role.AGENT_AUDITOR: "system:agent-auditor"}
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


class Principal(BaseModel):
    """One person of the tenant and their effective role, or one of the system actors (no user id)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: Role
    user_id: UUID | None = None

    @model_validator(mode="after")
    def _person_has_an_id(self) -> Principal:
        if (self.role in PEOPLE) != (self.user_id is not None):
            raise ValueError("a person has a user id; a system actor has none")
        return self

    @property
    def actor(self) -> str:
        """How rows and audit entries name this principal: ``user:<uuid>`` or ``system:<role>``."""
        if self.user_id is None:
            return _SYSTEM_ACTORS[self.role]
        return f"user:{self.user_id}"

    @classmethod
    def system(cls, role: Role) -> Principal:
        """One of the system actors (``ai-operator`` or ``agent-auditor``)."""
        return cls(role=role)

    def signed_by(self, user_id: UUID | None) -> bool:
        """Whether a passkey step-up signed by ``user_id`` is this principal's own."""
        return self.user_id is not None and self.user_id == user_id


async def principal_of(db: Database, tenant_id: UUID, user_id: UUID) -> Principal | None:
    """The person ``user_id`` with their role now, or None if disabled, unknown or with no tenant role."""
    rows = UserRows(db.scoped(tenant_id))
    user = await rows.get(user_id)
    if user is None or user.disabled_at is not None:
        return None
    roles = [
        Role(m.role) for m in await rows.memberships(user_id) if m.project_id is None and not m.revoked_at
    ]
    if not roles:
        return None
    return Principal(role=max(roles, key=PEOPLE.index), user_id=user_id)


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
