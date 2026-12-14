"""The chat's setup helper on this laptop (ADR-SEC-021): its kinds, over the dashboard's own doors.

The kinds are made before the database opens and before the project list and
the Connect catalogue exist, so the doors are bound as each part is ready
(:meth:`LaptopSetupDoors.bind_switches`, :meth:`LaptopSetupDoors.bind`). Until
then the kinds offer nothing: the chat simply has no setup tools yet.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime

from agentzaaheen.core.api.connections import offered
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.policy import AgentControl, WorkspaceControl
from agentzaaheen.core.policy.chat_allow import ActionKind
from agentzaaheen.core.policy.chat_setup import ChatSetup
from agentzaaheen.core.registry.connectors import ConnectSpec
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.store import WorkspaceRow
from tools.dashboard_switches import LaptopSwitches

Catalogue = Callable[[], Mapping[str, ConnectSpec]]


class LaptopSetupDoors:
    """What the setup kinds read and change, bound late (see the module text)."""

    def __init__(self, library: RoleLibrary) -> None:
        self._library = library
        self._switches: LaptopSwitches | None = None
        self._directory: WorkspaceDirectory | None = None
        self._catalogue: Catalogue | None = None

    def bind_switches(self, switches: LaptopSwitches) -> None:
        """Use these switches' agents and projects (the laptop database)."""
        self._switches = switches

    def bind(self, directory: WorkspaceDirectory, catalogue: Catalogue | None) -> None:
        """Use the dashboard's own project list, and the Connect screen's catalogue (``None``: no Connect)."""
        self._directory = directory
        self._catalogue = catalogue

    def workspaces(self) -> Sequence[WorkspaceRow]:
        """The active projects (none until bound)."""
        return () if self._directory is None else self._directory.all()

    def library(self) -> RoleLibrary:
        """The role library."""
        return self._library

    def connectors(self, slug: str) -> Sequence[tuple[str, str]]:
        """The services the Connect screen offers this project, as its wizard lists them."""
        if self._catalogue is None:
            return ()
        return [
            (c, spec.display_name) for c, spec in sorted(self._catalogue().items()) if offered(spec, slug)
        ]

    async def agent_control(self) -> AgentControl:
        """The agents' rules (the Agents tab's)."""
        return await self._ready().agent_control()

    async def workspace_control(self) -> WorkspaceControl:
        """The projects' rules (the Add a project form's)."""
        return await self._ready().workspace_control()

    async def refresh(self) -> None:
        """Read the active projects again, as adding one on its page does."""
        if self._directory is not None:
            self._directory.replace(await (await self.workspace_control()).active())

    def _ready(self) -> LaptopSwitches:
        if self._switches is None:
            raise RuntimeError("the chat's setup helper needs the laptop database")
        return self._switches


def setup_kinds(
    library: RoleLibrary, clock: Callable[[], datetime]
) -> tuple[LaptopSetupDoors, tuple[ActionKind, ...]]:
    """The setup helper's kinds and the doors to bind once each part of the dashboard is ready."""
    doors = LaptopSetupDoors(library)
    return doors, ChatSetup(doors, clock).kinds()
