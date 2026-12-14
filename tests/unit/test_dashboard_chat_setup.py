"""The chat's setup helper on the laptop (ADR-SEC-021): its doors are bound late, and offer nothing before."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.policy.chat_setup import AGENT_ADD, CONNECT_OPEN, PROJECT_CREATE
from agentzaaheen.core.registry.connectors import ConnectSpec
from agentzaaheen.core.registry.roles import load_roles
from agentzaaheen.core.store import WorkspaceRow
from tests.unit.test_registry_roles import pack
from tools.dashboard_chat_setup import LaptopSetupDoors, setup_kinds
from tools.dashboard_switches import LaptopSwitches

NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
SHOP = WorkspaceRow(workspace_id=UUID("00000000-0000-4000-8000-0000000064c1"), slug="shop", name="Shop")
NEW = WorkspaceRow(
    workspace_id=UUID("00000000-0000-4000-8000-0000000064c2"), slug="new-site", name="New site"
)


@dataclass
class _Projects:
    rows: list[WorkspaceRow] = field(default_factory=lambda: [SHOP, NEW])

    async def active(self) -> list[WorkspaceRow]:
        return self.rows


@dataclass
class _Switches:
    projects: _Projects = field(default_factory=_Projects)

    async def agent_control(self) -> str:
        return "agents"

    async def workspace_control(self) -> _Projects:
        return self.projects


def _spec(name: str, applies_to: object) -> ConnectSpec:
    return cast(ConnectSpec, SimpleNamespace(display_name=name, applies_to=applies_to))


def test_the_kinds_are_the_setup_helpers(tmp_path: Path) -> None:
    pack(tmp_path, "monitoring")
    doors, kinds = setup_kinds(load_roles(tmp_path), lambda: NOW)
    assert [k.kind for k in kinds] == [PROJECT_CREATE, AGENT_ADD, CONNECT_OPEN]
    assert [p.id for p in doors.library().packs] == ["monitoring"]


def test_unbound_doors_offer_nothing_and_refuse_to_change_anything(tmp_path: Path) -> None:
    doors = LaptopSetupDoors(load_roles(tmp_path))
    assert doors.workspaces() == ()
    assert doors.connectors("shop") == ()
    asyncio.run(doors.refresh())  # nothing to refresh yet
    with pytest.raises(RuntimeError, match="laptop database"):
        asyncio.run(doors.agent_control())


def test_bound_doors_read_the_dashboards_own_lists(tmp_path: Path) -> None:
    doors = LaptopSetupDoors(load_roles(tmp_path))
    switches = _Switches()
    directory = WorkspaceDirectory([SHOP])
    catalogue: Mapping[str, ConnectSpec] = {
        "paddle": _spec("Paddle", ("shop",)),
        "github": _spec("GitHub", "any"),
        "stripe": _spec("Stripe", ("blog",)),
    }
    doors.bind_switches(cast(LaptopSwitches, switches))
    doors.bind(directory, lambda: catalogue)
    assert doors.workspaces() == (SHOP,)
    assert doors.connectors("shop") == [("github", "GitHub"), ("paddle", "Paddle")]

    async def body() -> tuple[Any, Any]:
        await doors.refresh()  # a project was just added in the chat: the list is read again
        return await doors.agent_control(), await doors.workspace_control()

    agents, projects = asyncio.run(body())
    assert (agents, projects) == ("agents", switches.projects)
    assert directory.find("new-site") == NEW
