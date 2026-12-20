"""Which workspace a shared account's item belongs to, as the owner said (migration 0071).

One Healthchecks project can hold the checks of every product; the app matches most of them by itself
(``core.sdk.shared``). For a check it cannot match, the owner says which project it belongs to; that
answer is one row here, behind the chosen workspace's wall:

- :class:`Assignments` is one workspace's rows (add, clear, list);
- :class:`AllAssignments` is the tenant-wide view, one active workspace at a time: every assignment of
  one connector, and moving an item to another workspace (or to none).

Only the item's key (the vendor's stable id) is kept: never its name. Who may assign, and the passkey,
are the policy layer's (``core.policy.assignments``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from agentzaaheen.core.store.db import Scoped, changed, require_aware, written
from agentzaaheen.core.store.workspaces import WorkspaceRows

_LIST = """
SELECT item_key FROM agentzaaheen.connector_assignments
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3 ORDER BY item_key
"""
_ADD = """
INSERT INTO agentzaaheen.connector_assignments
    (tenant_id, project_id, connector, item_key, assigned_by, assigned_at, step_up_at)
VALUES ($1, $2, $3, $4, $5, $6, $7)
ON CONFLICT (tenant_id, project_id, connector, item_key) DO NOTHING
RETURNING item_key
"""
_CLEAR = """
DELETE FROM agentzaaheen.connector_assignments
WHERE tenant_id = $1 AND project_id = $2 AND connector = $3 AND item_key = $4
"""


@dataclass(frozen=True)
class Assigned:
    """Who assigned an item, when, and the passkey signature that allowed it."""

    by: str
    at: datetime
    step_up_at: datetime


class Assignments:
    """One workspace's assignments (the handle names the workspace)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._workspace = scope.require_workspace()

    async def keys(self, connector: str) -> list[str]:
        """The keys of the items of ``connector`` assigned to this workspace."""
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_LIST, self._scope.tenant_id, self._workspace, connector)
        return [str(row["item_key"]) for row in rows]

    async def add(self, connector: str, key: str, assigned: Assigned) -> bool:
        """Say the item belongs to this workspace. False if it already did.

        An item assigned to another workspace fails as ``store.conflict``: clear it there first.
        """
        require_aware(assigned.at, assigned.step_up_at)
        async with self._scope.write("an assignment") as conn:
            row = await conn.fetchval(
                _ADD,
                self._scope.tenant_id,
                self._workspace,
                connector,
                key,
                assigned.by,
                assigned.at,
                assigned.step_up_at,
            )
            return written(row)

    async def clear(self, connector: str, key: str) -> bool:
        """The item no longer belongs to this workspace by assignment. False if it did not."""
        async with self._scope.write("an assignment cleared") as conn:
            status = await conn.execute(_CLEAR, self._scope.tenant_id, self._workspace, connector, key)
            return changed(status)


class AllAssignments:
    """The tenant-wide view, one active workspace at a time behind each wall."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope

    async def _workspaces(self, *, archived: bool = False) -> list[UUID]:
        rows = WorkspaceRows(self._scope)
        found = await rows.workspaces() + (await rows.archived() if archived else [])
        return sorted(w.workspace_id for w in found)

    async def of(self, connector: str) -> dict[str, UUID]:
        """Every assignment of ``connector`` in the tenant's active workspaces: item key to workspace id."""
        out: dict[str, UUID] = {}
        for workspace_id in await self._workspaces():
            for key in await Assignments(self._scope.within(workspace_id)).keys(connector):
                out[key] = workspace_id
        return out

    async def move(self, connector: str, key: str, to: UUID | None, assigned: Assigned) -> bool:
        """The item belongs to ``to`` from now on (``None``: to no workspace by assignment).

        Cleared from every other workspace first (an archived one's too, so it cannot block the move).
        True if anything changed.
        """
        moved = False
        for workspace_id in await self._workspaces(archived=True):
            if workspace_id != to:
                moved = await Assignments(self._scope.within(workspace_id)).clear(connector, key) or moved
        if to is not None:
            moved = await Assignments(self._scope.within(to)).add(connector, key, assigned) or moved
        return moved
