"""A connector in use that an update switched off is named in the briefing; no other one is."""

from __future__ import annotations

import asyncio
from uuid import UUID

from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.policy import Standing
from agentzaaheen.core.registry import Kind, State
from agentzaaheen.core.store import WorkspaceRow
from tools import dashboard
from tools.dashboard_connector_changes import changed_connectors

ACME = WorkspaceRow(UUID(int=1), "acme", "Acme")
BOLT = WorkspaceRow(UUID(int=2), "bolt", "Café Bolt")
CORD = WorkspaceRow(UUID(int=3), "cord", "Cord")


def said(state: State, *, connected: frozenset[UUID], listed: tuple[str, ...] = ()) -> tuple[str, ...]:
    async def standing() -> Standing:
        return Standing({(Kind.CONNECTOR, "supabase"): state, (Kind.CONNECTOR, "stripe"): State.CHANGED}, ())

    async def in_use() -> dict[str, frozenset[UUID]]:
        return {"supabase": connected}

    lines = changed_connectors(
        standing,
        dashboard.load_plugins(),
        in_use,
        WorkspaceDirectory((ACME, BOLT, CORD)),
        {"supabase": listed},
    )

    async def read() -> tuple[str, ...]:
        return tuple(await lines())

    return asyncio.run(read())


def test_a_changed_connector_in_use_is_named_with_the_projects_that_use_it() -> None:
    (line,) = said(State.CHANGED, connected=frozenset({BOLT.workspace_id}), listed=("acme",))
    assert line == (
        "Switched off by an update: Supabase is not read for Acme, Café Bolt until you approve it again on "
        "the Customize page."
    )


def test_one_that_is_on_or_off_by_hand_or_used_by_nobody_is_not_mentioned() -> None:
    used = frozenset({ACME.workspace_id})
    assert said(State.ON, connected=used) == ()
    assert said(State.OFF, connected=used) == ()
    assert said(State.CHANGED, connected=frozenset()) == ()
