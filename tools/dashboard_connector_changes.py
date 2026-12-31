"""A connector in use that an update switched off is said in the morning briefing (31 Dec 2026).

Approving a connector on the Customize page approves its files as they are (ADR-030). An update that changes
them leaves it off until it is approved again: safe, but silent, and what it watched is no longer watched.
So each briefing names every such connector that a project uses, for as long as it is off, like a stop
switch. One nobody ever switched by hand is never affected, and one no project uses is not mentioned.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from uuid import UUID

from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.policy import Standing
from agentzaaheen.core.registry import Kind, Registry, State
from agentzaaheen.core.store import AllConnections, Database

Lines = Callable[[], Awaitable[Sequence[str]]]


# Which workspaces have a connection of each connector that is read, or would be: live or failing.
InUse = Callable[[], Awaitable[Mapping[str, frozenset[UUID]]]]


def connections_in_use(database: Callable[[], Awaitable[Database]], tenant: UUID) -> InUse:
    """The workspaces with a live or failing connection of each connector, from the database now."""

    async def in_use() -> dict[str, frozenset[UUID]]:
        rows = await AllConnections((await database()).scoped(tenant)).list_read_all()
        return {
            connector: frozenset(r.project_id for r in rows if r.connector == connector)
            for connector in {row.connector for row in rows}
        }

    return in_use


def changed_connectors(
    standing: Callable[[], Awaitable[Standing]],
    registry: Registry,
    in_use: InUse,
    directory: WorkspaceDirectory,
    listed: Mapping[str, Sequence[str]],
) -> Lines:
    """The briefing's lines. ``listed``: the projects each connector reads from the start's own lists."""
    names = {c.id: c.name for c in registry.connectors}

    async def lines() -> tuple[str, ...]:
        states = (await standing()).states
        changed = sorted(
            i for (kind, i), s in states.items() if kind is Kind.CONNECTOR and s is State.CHANGED
        )
        if not changed:
            return ()
        connected = await in_use()
        out = []
        for connector in changed:
            used = connected.get(connector, frozenset())
            projects = [
                w.name
                for w in directory.all()
                if w.workspace_id in used or w.slug in listed.get(connector, ())
            ]
            if projects:
                out.append(
                    f"Switched off by an update: {names.get(connector, connector)} is not read for "
                    f"{', '.join(projects)} until you approve it again on the Customize page."
                )
        return tuple(out)

    return lines
