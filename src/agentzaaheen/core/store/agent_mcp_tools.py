"""Custom MCP tools given to agents, and the record of every custom MCP call (migration 0022, F20 3b-1b).

Given tools belong to one workspace (the handle's): which agent, which server,
the exact tool, its level when given (``read`` or ``act``) and the approved
list's fingerprint then. The database refuses a tool its server does not list
under its current approval, a level other than the Chairman's tick, a seventh
tool, and any give without a person and a passkey step-up. A given tool is
never changed: it is taken away (deleted) and given again.

Call records are the tenant's and only ever added. The caller reads its limits
from them: calls sent by one run, calls sent to one server in a day, and the
failures in a row since the server last answered or was last paused.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from agentzaaheen.core.store.db import Scoped, require_aware, written

ToolLevelName = Literal["read", "act"]

_GIVEN = """
SELECT agent_id, server_id, tool, level, fingerprint, given_by, given_at, step_up_at
FROM agentzaaheen.agent_mcp_tools WHERE tenant_id = $1 AND project_id = $2
ORDER BY given_at, server_id, tool
"""
_GIVE = """
INSERT INTO agentzaaheen.agent_mcp_tools (tenant_id, project_id, agent_id, server_id, tool, level,
    fingerprint, given_by, given_at, step_up_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
ON CONFLICT (tenant_id, project_id, agent_id, server_id, tool) DO NOTHING
RETURNING tool
"""
_TAKE = """
DELETE FROM agentzaaheen.agent_mcp_tools
WHERE tenant_id = $1 AND project_id = $2 AND agent_id = $3 AND server_id = $4 AND tool = $5
RETURNING tool
"""
_ADD_CALL = """
INSERT INTO agentzaaheen.custom_mcp_calls (id, tenant_id, server_id, run_id, tool, at, verdict, outcome,
    went_out, paused, sent_bytes, sent_sha256, reply_chars)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13)
RETURNING id
"""
_RUN_CALLS = """
SELECT count(*) FROM agentzaaheen.custom_mcp_calls WHERE tenant_id = $1 AND run_id = $2 AND went_out
"""
_DAY_CALLS = """
SELECT count(*) FROM agentzaaheen.custom_mcp_calls
WHERE tenant_id = $1 AND server_id = $2 AND went_out AND at >= $3 AND at < $4
"""
# Failures in a row: the failed calls after the server last answered (or last paused), and the last pause.
_FAILURES = """
WITH mark AS (
    SELECT max(seq) AS seq FROM agentzaaheen.custom_mcp_calls
    WHERE tenant_id = $1 AND server_id = $2 AND (verdict = 'mcp_call.done' OR paused)
)
SELECT
    (SELECT count(*) FROM agentzaaheen.custom_mcp_calls c, mark
     WHERE c.tenant_id = $1 AND c.server_id = $2 AND c.verdict = 'mcp_call.failed' AND NOT c.paused
       AND (mark.seq IS NULL OR c.seq > mark.seq)) AS failures,
    (SELECT max(at) FROM agentzaaheen.custom_mcp_calls
     WHERE tenant_id = $1 AND server_id = $2 AND paused) AS paused_at
"""


@dataclass(frozen=True)
class GivenMcpTool:
    """One custom MCP tool given to one agent: the level and approved list it was given under."""

    agent_id: UUID
    server_id: UUID
    tool: str
    level: ToolLevelName
    fingerprint: str
    given_by: str
    given_at: datetime
    step_up_at: datetime


@dataclass(frozen=True)
class McpCallRecord:
    """One call through the caller, allowed or not. Never the words: sizes and a hash."""

    id: UUID
    server_id: UUID
    run_id: UUID
    tool: str
    at: datetime
    verdict: str
    outcome: str | None
    went_out: bool  # the call itself was sent
    paused: bool  # this failure paused the server
    sent_bytes: int | None
    sent_sha256: str | None
    reply_chars: int


@dataclass(frozen=True)
class FailureCount:
    """Failed calls in a row since the server last answered or paused, and when it last paused."""

    in_a_row: int
    paused_at: datetime | None


class AgentMcpToolRows:
    """Repository for the custom MCP tools given to the agents of the one workspace of its handle."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def given(self) -> list[GivenMcpTool]:
        """Every tool given to an agent of this workspace, oldest first."""
        async with self._scope.connection() as conn:
            records = await conn.fetch(_GIVEN, *self._key)
        return [GivenMcpTool(**dict(r)) for r in records]

    async def give(self, tool: GivenMcpTool, *, replacing: bool = False) -> bool:
        """Give the tool. ``replacing``: take an older giving of the same tool away first, in one go.

        False if it is already given (and not replaced).
        """
        require_aware(tool.given_at, tool.step_up_at)
        async with self._scope.write("a custom MCP tool given to an agent") as conn:
            if replacing:
                await conn.fetchval(_TAKE, *self._key, tool.agent_id, tool.server_id, tool.tool)
            given = await conn.fetchval(
                _GIVE,
                *self._key,
                tool.agent_id,
                tool.server_id,
                tool.tool,
                tool.level,
                tool.fingerprint,
                tool.given_by,
                tool.given_at,
                tool.step_up_at,
            )
            return written(given)

    async def take(self, agent_id: UUID, server_id: UUID, tool: str) -> bool:
        """Take a tool away from an agent. False if it did not have it."""
        async with self._scope.write("a custom MCP tool taken from an agent") as conn:
            return written(await conn.fetchval(_TAKE, *self._key, agent_id, server_id, tool))


class McpCallRows:
    """Repository for one tenant's custom MCP call records (only ever added)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._tenant = scope.tenant_id

    async def add(self, call: McpCallRecord) -> None:
        """Keep one call's record."""
        require_aware(call.at)
        async with self._scope.write("a custom MCP call record") as conn:
            written(
                await conn.fetchval(
                    _ADD_CALL,
                    call.id,
                    self._tenant,
                    call.server_id,
                    call.run_id,
                    call.tool,
                    call.at,
                    call.verdict,
                    call.outcome,
                    call.went_out,
                    call.paused,
                    call.sent_bytes,
                    call.sent_sha256,
                    call.reply_chars,
                )
            )

    async def sent_by_run(self, run_id: UUID) -> int:
        """How many calls the run has sent, to any server."""
        async with self._scope.connection() as conn:
            return int(await conn.fetchval(_RUN_CALLS, self._tenant, run_id))

    async def sent_to(self, server_id: UUID, since: datetime, until: datetime) -> int:
        """How many calls were sent to the server from ``since`` up to (not including) ``until``."""
        require_aware(since, until)
        async with self._scope.connection() as conn:
            return int(await conn.fetchval(_DAY_CALLS, self._tenant, server_id, since, until))

    async def failures(self, server_id: UUID) -> FailureCount:
        """The server's failed calls in a row (since it last answered or paused), and its last pause."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_FAILURES, self._tenant, server_id)
        if record is None:  # pragma: no cover  # an aggregate always gives one row
            return FailureCount(0, None)
        return FailureCount(int(record["failures"]), record["paused_at"])
