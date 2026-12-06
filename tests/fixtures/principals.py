"""Who acts in tests (ADR-042 slice 2): one made-up person per role, and the two system actors.

The ids are made up for tests and name nobody real. ``OWNER`` stands in for the
single owner every test used to call the Chairman.
"""

from __future__ import annotations

from collections.abc import Awaitable
from uuid import UUID

from agentzaaheen.core.api.principal import act_as
from agentzaaheen.core.policy import Principal, Role

OWNER_ID = UUID("0f0f0f0f-0000-4000-8000-000000000001")
OWNER = Principal(role=Role.OWNER, user_id=OWNER_ID)
ADMIN = Principal(role=Role.ADMIN, user_id=UUID("0f0f0f0f-0000-4000-8000-000000000002"))
MEMBER = Principal(role=Role.MEMBER, user_id=UUID("0f0f0f0f-0000-4000-8000-000000000003"))
VIEWER = Principal(role=Role.VIEWER, user_id=UUID("0f0f0f0f-0000-4000-8000-000000000004"))
AI_OPERATOR = Principal.system(Role.AI_OPERATOR)
AUDITOR = Principal.system(Role.AGENT_AUDITOR)


async def as_owner() -> Principal:
    """``create_app(owner=...)`` for an app with no sign-in: every request acts for ``OWNER``."""
    return OWNER


async def acting_as[T](principal: Principal, call: Awaitable[T]) -> T:
    """Await a dashboard part's ``call`` as if inside a request that acts for ``principal``."""
    act_as(principal)
    return await call
