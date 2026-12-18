"""Agent chains: an owner's ordered list of a project's agents (migration 0064, ADR-049 slice b).

A chain is ``on`` (Run now may start it), ``paused`` (the brake: nothing new
starts and a run under way stops at its next hand-over) or ``removed`` (for
good: the row stays as history and the database refuses any change to it).
Its name and task are the owner's own words, shown back to people with a role
in the workspace and given to its first step; never written to a log. The app
never deletes a chain; deleting a workspace for good removes them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

import asyncpg

from agentzaaheen.core.store.db import Scoped, require_aware

MAX_CHAINS = 50  # chains listed at most per workspace
MIN_STEPS = 2
MAX_STEPS = 5
MAX_NAME = 80
MAX_TASK = 2_000


class ChainState(StrEnum):
    """Where a chain is."""

    ON = "on"
    PAUSED = "paused"
    REMOVED = "removed"


@dataclass(frozen=True)
class AgentChain:
    """One chain: its words, its agents in order, and who last changed it."""

    chain_id: UUID
    name: str
    task: str
    steps: tuple[UUID, ...]
    state: ChainState
    created_by: str
    created_at: datetime
    state_changed_by: str
    state_changed_at: datetime
    step_up_at: datetime


_COLUMNS = """chain_id, name, task, steps, state, created_by, created_at, state_changed_by, state_changed_at,
    step_up_at"""
_ADD = """
INSERT INTO agentzaaheen.agent_chains
    (tenant_id, project_id, chain_id, name, task, steps, state, created_by, created_at, state_changed_by,
    state_changed_at, step_up_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $8, $9, $10)
"""
_ONE = f"""
SELECT {_COLUMNS} FROM agentzaaheen.agent_chains
WHERE tenant_id = $1 AND project_id = $2 AND chain_id = $3
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_LISTED = f"""
SELECT {_COLUMNS} FROM agentzaaheen.agent_chains
WHERE tenant_id = $1 AND project_id = $2 AND state <> 'removed'
ORDER BY created_at, chain_id LIMIT $3
"""  # noqa: S608  # nosec B608  # our own fixed SQL pieces joined, never a value
_EDIT = """
UPDATE agentzaaheen.agent_chains SET name = $4, task = $5, steps = $6, step_up_at = $7
WHERE tenant_id = $1 AND project_id = $2 AND chain_id = $3 AND state <> 'removed'
"""
# A state moves only from the one given ($4): a pause and a resume at the same moment cannot both win.
_MOVE = """
UPDATE agentzaaheen.agent_chains
SET state = $5, state_changed_by = $6, state_changed_at = $7, step_up_at = COALESCE($8, step_up_at)
WHERE tenant_id = $1 AND project_id = $2 AND chain_id = $3 AND state = $4
"""


def _chain(row: asyncpg.Record) -> AgentChain:
    values = dict(row)
    return AgentChain(**{**values, "steps": tuple(values["steps"]), "state": ChainState(values["state"])})


class AgentChains:
    """The chains of the one workspace of its handle."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def add(self, chain: AgentChain) -> None:
        """Keep a new chain (its maker and state change are the same person and moment)."""
        require_aware(chain.created_at, chain.step_up_at)
        async with self._scope.write("an agent chain") as conn:
            await conn.execute(
                _ADD,
                *self._key,
                chain.chain_id,
                chain.name,
                chain.task,
                list(chain.steps),
                chain.state.value,
                chain.created_by,
                chain.created_at,
                chain.step_up_at,
            )

    async def get(self, chain_id: UUID) -> AgentChain | None:
        """One chain of this workspace (a removed one too), or ``None``."""
        async with self._scope.connection() as conn:
            row = await conn.fetchrow(_ONE, *self._key, chain_id)
        return None if row is None else _chain(row)

    async def listed(self, *, limit: int = MAX_CHAINS) -> list[AgentChain]:
        """The workspace's chains that are not removed, oldest first."""
        if not 1 <= limit <= MAX_CHAINS:
            raise ValueError(f"list 1 to {MAX_CHAINS} chains")
        async with self._scope.connection() as conn:
            return [_chain(row) for row in await conn.fetch(_LISTED, *self._key, limit)]

    async def edit(
        self, chain_id: UUID, *, name: str, task: str, steps: tuple[UUID, ...], step_up_at: datetime
    ) -> bool:
        """Change a chain's name, task and steps; ``False`` when it is gone or removed."""
        require_aware(step_up_at)
        async with self._scope.write("an agent chain changed") as conn:
            done = await conn.execute(_EDIT, *self._key, chain_id, name, task, list(steps), step_up_at)
        return done.split()[-1] == "1"

    async def move(  # noqa: PLR0913  # which chain, from where to where, who, when, and the passkey time
        self,
        chain_id: UUID,
        was: ChainState,
        to: ChainState,
        *,
        by: str,
        now: datetime,
        step_up_at: datetime | None = None,
    ) -> bool:
        """Move a chain from ``was`` to ``to``; ``False`` when it was not in ``was`` (or is gone)."""
        require_aware(now, step_up_at)
        async with self._scope.write("an agent chain's state") as conn:
            done = await conn.execute(_MOVE, *self._key, chain_id, was.value, to.value, by, now, step_up_at)
        return done.split()[-1] == "1"
