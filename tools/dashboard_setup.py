"""A project's approved setup, as the dashboard uses it (migration 0078).

Split from ``tools.dashboard``. :class:`LaptopSetups` opens the control that
approves one (``core.policy.project_setup``), and answers the two things read
from an approved setup: the brief each of the project's agents starts from
(``tools.dashboard_ask``) and the documents read into its knowledge
(``tools.dashboard_knowledge``). A project set up on its page therefore needs
no hand-written brief file and no entry in a list; those are only used while
nothing was approved.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from agentzaaheen.core.policy.project_setup import SetupControl
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import ProjectSetup, ProjectSetups, StoreError, WorkspaceRow
from tools.dashboard_board import LaptopBoardApprovals
from tools.dashboard_switches import LaptopSwitches
from tools.laptop_db import LAPTOP_TENANT


class LaptopSetups:
    """Projects' setups in the dashboard's database (opened on first use)."""

    def __init__(
        self, switches: LaptopSwitches, library: RoleLibrary, *, clock: Callable[[], datetime]
    ) -> None:
        self._switches = switches
        self._library = library
        self._board = LaptopBoardApprovals(switches, clock=clock)
        self._clock = clock
        self._log = get_logger("agentzaaheen.setup")

    async def control(self) -> SetupControl:
        """The rules for approving a setup, over each part's own control."""
        return SetupControl(
            await self._switches.database(),
            LAPTOP_TENANT,
            agents=await self._switches.agent_control(),
            schedules=await self._switches.agent_schedule_control(),
            board=await self._board.control(),
            role_ids=frozenset(pack.id for pack in self._library.offered),
            passkeys=self._switches,
            clock=self._clock,
        )

    async def _approved(self, workspace: WorkspaceRow) -> ProjectSetup | None:
        scope = (await self._switches.database()).scoped(LAPTOP_TENANT, workspace.workspace_id)
        try:
            return await ProjectSetups(scope).get()
        except StoreError as exc:
            say(self._log, "project_setup_unread", workspace=workspace.slug, code=exc.code.value)
            raise

    async def brief(self, workspace: WorkspaceRow) -> str | None:
        """The approved brief, or ``None`` when no setup was approved."""
        kept = await self._approved(workspace)
        return None if kept is None else kept.brief

    async def documents(self, workspace: WorkspaceRow) -> tuple[str, ...] | None:
        """The approved documents (maybe none), or ``None`` when no setup was approved."""
        kept = await self._approved(workspace)
        return None if kept is None else kept.documents
