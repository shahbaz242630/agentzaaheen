"""The team's findings in one workspace, newest first, for an agent to read (agent quality #4).

Each finding comes with the role of the agent whose run wrote it (``None`` when
no agent's run wrote it, or that agent was removed). Only what a summary needs
is read: when, which role, kind, severity, status, title and the body. A
finding that may hold customer details (``customer-pii``) is never read here,
and the handle's workspace wall keeps every other workspace's findings out.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from agentzaaheen.core.store.db import Scoped, require_aware

MAX_TEAM_FINDINGS = 50
_ROLE = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_MAX_ROLE = 64

_RECENT = """
SELECT f.created_at, f.kind, f.severity, f.status, f.title, f.body, a.role_id
FROM agentzaaheen.findings f
LEFT JOIN agentzaaheen.runs r
    ON r.tenant_id = f.tenant_id AND r.project_id = f.project_id AND r.id = f.run_id
LEFT JOIN agentzaaheen.agents a
    ON a.tenant_id = f.tenant_id AND a.project_id = f.project_id AND a.agent_id::text = r.agent
WHERE f.tenant_id = $1 AND f.project_id = $2 AND f.created_at >= $3 AND f.data_class <> 'customer-pii'
    AND ($4::text IS NULL OR a.role_id = $4)
ORDER BY f.created_at DESC, f.id
LIMIT $5
"""


@dataclass(frozen=True)
class TeamFinding:
    """One finding as a team summary reads it. ``title`` and ``body`` are an agent's (untrusted) words."""

    created_at: datetime
    role: str | None
    kind: str
    severity: str
    status: str
    title: str
    body: str


class TeamFindings:
    """The findings of the one workspace of its handle."""

    def __init__(self, scope: Scoped) -> None:
        self._key = (scope.tenant_id, scope.require_workspace())
        self._scope = scope

    async def since(self, since: datetime, *, role: str | None = None, limit: int = 20) -> list[TeamFinding]:
        """Findings made at or after ``since``, newest first, at most ``limit``; only ``role``'s if named."""
        require_aware(since)
        if not 1 <= limit <= MAX_TEAM_FINDINGS:
            raise ValueError(f"list 1 to {MAX_TEAM_FINDINGS} findings")
        if role is not None and (len(role) > _MAX_ROLE or _ROLE.fullmatch(role) is None):
            raise ValueError("a role is named by its id, like head-of-operations")
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_RECENT, *self._key, since, role, limit)
        return [
            TeamFinding(
                created_at=row["created_at"],
                role=row["role_id"],
                kind=row["kind"],
                severity=row["severity"],
                status=row["status"],
                title=row["title"],
                body=row["body"],
            )
            for row in rows
        ]
