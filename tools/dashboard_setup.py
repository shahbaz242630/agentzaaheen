"""A project's approved setup, as the dashboard uses it (migration 0078).

Split from ``tools.dashboard``. :class:`LaptopSetups` opens the control that
approves one (``core.policy.project_setup``), and answers the two things read
from an approved setup: the brief each of the project's agents starts from
(``tools.dashboard_ask``) and the documents read into its knowledge
(``tools.dashboard_knowledge``). A project set up on its page therefore needs
no hand-written brief file and no entry in a list; those are only used while
nothing was approved.

It also says what a new setup has to fit in with (:meth:`LaptopSetups.around`):
when anything already starts by itself in any project of this install, since
they share one local model, and which roles have nothing connected to work on.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
from uuid import UUID

from agentzaaheen.core.api.project_setup import Around, Need, need_of
from agentzaaheen.core.policy.project_setup import SetupControl
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.runner.brief import ProjectBrief
from agentzaaheen.core.scheduler.start_times import Start, chain_starts
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import (
    AgentChains,
    AgentRows,
    AgentSchedules,
    ProjectSetup,
    ProjectSetups,
    StoreError,
    WorkspaceRow,
)
from tools.dashboard_board import LaptopBoardApprovals
from tools.dashboard_switches import LaptopSwitches
from tools.laptop_db import LAPTOP_TENANT

_MAILBOXES = frozenset({"gmail", "outlook"})
_READS = frozenset({"live", "failing"})  # a connection that is read, or is tried again


class LaptopSetups:
    """Projects' setups in the dashboard's database (opened on first use)."""

    def __init__(  # noqa: PLR0913  # the database, the roles, the time, the projects and their connections
        self,
        switches: LaptopSwitches,
        library: RoleLibrary,
        *,
        clock: Callable[[], datetime],
        workspaces: Callable[[], Sequence[WorkspaceRow]] = tuple,
        statuses: Callable[[WorkspaceRow], Awaitable[Mapping[str, str]]] | None = None,
        payments: Callable[[WorkspaceRow], Awaitable[bool | None]] | None = None,
    ) -> None:
        self._switches = switches
        self._library = library
        self._board = LaptopBoardApprovals(switches, clock=clock)
        self._clock = clock
        self._workspaces = workspaces  # every active project of the install
        self._statuses = statuses  # one workspace's connections: connector to status
        self._payments = payments  # whether it has a payment service (None: could not be checked)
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

    async def brief(self, workspace: WorkspaceRow) -> ProjectBrief | None:
        """The approved brief, or ``None`` when no setup was approved."""
        kept = await self._approved(workspace)
        return None if kept is None else ProjectBrief(kept.brief, kept.planned, kept.unclear)

    async def documents(self, workspace: WorkspaceRow) -> tuple[str, ...] | None:
        """The approved documents (maybe none), or ``None`` when no setup was approved."""
        kept = await self._approved(workspace)
        return None if kept is None else kept.documents

    async def around(self, workspace: WorkspaceRow) -> Around:
        """What setting ``workspace`` up has to fit in with."""
        starts: dict[UUID, list[Start]] = {}
        for one in self._workspaces():
            found = await self._starts(one, setting_up=one.workspace_id == workspace.workspace_id)
            if found:
                starts[one.workspace_id] = found
        return Around(starts, await self._unserved(workspace))

    async def _starts(self, workspace: WorkspaceRow, *, setting_up: bool) -> list[Start]:
        """When things start by themselves in one project: times and days only leave its wall."""
        scope = (await self._switches.database()).scoped(LAPTOP_TENANT, workspace.workspace_id)
        rows = AgentRows(scope)
        settings = await rows.settings()
        # Nothing starts in a project that is off, except in this one: approving its setup switches it on.
        if not setting_up and (settings is None or not settings.enabled):
            return []
        on = {agent.agent_id for agent in await rows.agents() if agent.enabled}
        schedules = await AgentSchedules(scope).scheduled()
        starts = [Start(s.schedule_time, s.schedule_days) for s in schedules if s.agent_id in on]
        for chain in await AgentChains(scope).scheduled():
            if chain.schedule_time is not None and chain.schedule_days is not None:
                starts += chain_starts(chain.schedule_time, chain.schedule_days, len(chain.steps))
        return starts

    async def _unserved(self, workspace: WorkspaceRow) -> dict[str, Need]:
        """The roles with nothing connected here to work on. What could not be checked is not named."""
        missing: set[Need] = set()
        if self._statuses is not None:
            statuses = await self._statuses(workspace)
            if not any(statuses.get(connector) in _READS for connector in _MAILBOXES):
                missing.add("mailbox")
        if self._payments is not None and await self._payments(workspace) is False:
            missing.add("payments")
        needs = {pack.id: need_of(pack.tools) for pack in self._library.offered}
        return {role: need for role, need in needs.items() if need is not None and need in missing}
