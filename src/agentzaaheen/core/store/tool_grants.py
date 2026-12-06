"""Built-in tools an agent may use only after a person's yes (migration 0044, ADR-045 slice E4).

:class:`ToolGrantRows` works in the one workspace of its handle (ADR-039):
which agent may use which built-in tool (only ``email.draft`` today), who said
yes and when their passkey signed it. The database refuses any other tool,
an agent of another workspace, and a grant without a person and a step-up.
A grant is never changed: it is taken away (deleted) and given again.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from agentzaaheen.core.store.db import Scoped, require_aware, written

GRANTABLE_TOOLS: frozenset[str] = frozenset({"email.draft"})

_GRANTED = """
SELECT agent_id, tool, given_by, given_at, step_up_at
FROM agentzaaheen.agent_tool_grants WHERE tenant_id = $1 AND project_id = $2
ORDER BY given_at, agent_id, tool
"""
_GIVE = """
INSERT INTO agentzaaheen.agent_tool_grants (tenant_id, project_id, agent_id, tool, given_by, given_at,
    step_up_at)
VALUES ($1, $2, $3, $4, $5, $6, $7)
ON CONFLICT (tenant_id, project_id, agent_id, tool) DO NOTHING
RETURNING tool
"""
_TAKE = """
DELETE FROM agentzaaheen.agent_tool_grants
WHERE tenant_id = $1 AND project_id = $2 AND agent_id = $3 AND tool = $4
RETURNING tool
"""


@dataclass(frozen=True)
class ToolGrant:
    """One built-in tool one agent may use: who said yes, when, and when their passkey signed it."""

    agent_id: UUID
    tool: str
    given_by: str
    given_at: datetime
    step_up_at: datetime


def _tool(tool: str) -> str:
    if tool not in GRANTABLE_TOOLS:
        raise ValueError("only a grantable built-in tool")
    return tool


class ToolGrantRows:
    """Repository for the built-in tool grants of the agents of the one workspace of its handle."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def granted(self) -> list[ToolGrant]:
        """Every grant to an agent of this workspace, oldest first."""
        async with self._scope.connection() as conn:
            records = await conn.fetch(_GRANTED, *self._key)
        return [ToolGrant(**dict(r)) for r in records]

    async def give(self, grant: ToolGrant) -> bool:
        """Keep the grant. False if the agent already had it."""
        require_aware(grant.given_at, grant.step_up_at)
        values = (grant.agent_id, _tool(grant.tool), grant.given_by, grant.given_at, grant.step_up_at)
        async with self._scope.write("a built-in tool granted to an agent") as conn:
            return written(await conn.fetchval(_GIVE, *self._key, *values))

    async def take(self, agent_id: UUID, tool: str) -> bool:
        """Take a grant away. False if the agent did not have it."""
        async with self._scope.write("a built-in tool taken from an agent") as conn:
            return written(await conn.fetchval(_TAKE, *self._key, agent_id, _tool(tool)))


__all__ = ["GRANTABLE_TOOLS", "ToolGrant", "ToolGrantRows"]
