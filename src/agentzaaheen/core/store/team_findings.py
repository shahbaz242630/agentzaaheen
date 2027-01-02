"""The team's findings in one workspace, newest first, for an agent to read (agent quality #4).

Each finding comes with the role of the agent whose run wrote it (``None`` when
no agent's run wrote it, or that agent was removed). Only what a summary needs
is read: when, which role, kind, severity, status, title, the body and what it
rests on (the tools that answered its run and its links, written by code). A
finding that may hold customer details (``customer-pii``, or its run was shown
customers' words on the message board) is never read here, only counted,
and the handle's workspace wall keeps every other workspace's findings out.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime

from agentzaaheen.core.store.db import Scoped, require_aware

MAX_TEAM_FINDINGS = 50
_ROLE = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_MAX_ROLE = 64

_RECENT = """
SELECT f.created_at, f.kind, f.severity, f.status, f.title, f.body, f.evidence, a.role_id
"""
_FROM = """
FROM agentzaaheen.findings f
LEFT JOIN agentzaaheen.runs r
    ON r.tenant_id = f.tenant_id AND r.project_id = f.project_id AND r.id = f.run_id
LEFT JOIN agentzaaheen.agents a
    ON a.tenant_id = f.tenant_id AND a.project_id = f.project_id AND a.agent_id::text = r.agent
WHERE f.tenant_id = $1 AND f.project_id = $2 AND f.created_at >= $3
    AND ($4::text IS NULL OR a.role_id = $4) AND
"""
# It may hold customer words: marked so, or its run was shown some (its board notes are customer side then).
_CUSTOMER_SIDE = """(f.data_class = 'customer-pii' OR EXISTS (
    SELECT 1 FROM agentzaaheen.board_messages m
    WHERE m.tenant_id = f.tenant_id AND m.project_id = f.project_id AND m.run_id = f.run_id
        AND m.customer_side))"""
_NEWEST_FIRST = """
ORDER BY f.created_at DESC, f.id
LIMIT $5
"""

_SHOWN = f"{_RECENT}{_FROM}NOT {_CUSTOMER_SIDE}{_NEWEST_FIRST}"
_HELD_BACK = f"SELECT count(*){_FROM}{_CUSTOMER_SIDE}"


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
    tools: tuple[str, ...] = ()  # the tools that answered its run, as code recorded them
    links: tuple[str, ...] = ()  # the links it cites, each seen in one of those answers


_NOTED = (
    "agent_run:",
    "tool_failed:",
    "tool_no_outage:",
    "figures:",
    "unseen:",
    "kept:",
    "team:",
    "calls:",
)


def _rests_on(evidence: object) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(tools, links) of a finding's kept evidence; an entry of another shape is left out."""
    kept = json.loads(evidence) if isinstance(evidence, str) else evidence
    entries = [e for e in kept if isinstance(e, dict)] if isinstance(kept, list) else []
    metrics = [m for e in entries if isinstance(m := e.get("metric_id"), str)]
    # A built-in check names what it measured; an asked agent's run names itself, which backs nothing.
    # What code noted of its calls backs nothing either (``core.policy.data_sources.RUN_MARKS``).
    ours = (
        "agent_run:",
        "tool_failed:",
        "tool_no_outage:",
        "figures:",
        "unseen:",
        "kept:",
        "team:",
        "calls:",
    )
    behind = [m for m in metrics if not m.startswith(ours)]
    tools = [m.removeprefix("tool:") for m in behind]
    links = [u for e in entries if isinstance(u := e.get("url"), str)]
    return tuple(dict.fromkeys(tools)), tuple(dict.fromkeys(links))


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
            rows = await conn.fetch(_SHOWN, *self._key, since, role, limit)
        found = []
        for row in rows:
            tools, links = _rests_on(row["evidence"])
            found.append(
                TeamFinding(
                    created_at=row["created_at"],
                    role=row["role_id"],
                    kind=row["kind"],
                    severity=row["severity"],
                    status=row["status"],
                    title=row["title"],
                    body=row["body"],
                    tools=tools,
                    links=links,
                )
            )
        return found

    async def held_back(self, since: datetime, *, role: str | None = None) -> int:
        """How many findings (only ``role``'s if named) are not shown because they may hold customer words."""
        require_aware(since)
        async with self._scope.connection() as conn:
            return int(await conn.fetchval(_HELD_BACK, *self._key, since, role))
