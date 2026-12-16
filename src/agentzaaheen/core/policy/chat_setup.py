"""The setup helper: the chat makes a project, adds an agent, opens Connect (ADR-SEC-021, ADR-048 step 3).

Three kinds for the chat's Deny / Allow once / Always allow (``policy.chat_allow``),
each behind the same lock as its own page:

- ``project.create`` (tool ``create_project``): a new project with the name the
  model proposes, checked as the Add a project form checks it. Its operation is
  ``ADD_WORKSPACE`` (an admin's, tenant-wide, no passkey: a new project has no
  agents, is switched off and has no cap). Undo: archive it from its page.
  Never "Always allow".
- ``agent.add`` (tool ``add_agent``): one starter role from the library, in one
  project, added **and switched on** (the Chairman, 14 Dec): ``ASSIGN_AGENT``
  and ``RESUME`` together, so Allow once takes the person's passkey, and the
  agent is added and switched on in one transaction, or not at all
  (:meth:`~agentzaaheen.core.policy.agents.AgentControl.give_on`). The card
  names the role, the project and the monthly cap that applies. Never "Always
  allow".
- ``connect.open`` (tool ``open_connect_screen``): changes nothing. The chat
  shows a card that opens the Connect screen for one service in one project;
  the key or sign-in is entered there, with the person's passkey, never in the
  chat.

The model only ever picks from closed choices made for the person acting, in
the chat they are in (SP-2): in a project's chat, only that project; in the
Board's, only the projects this person sees and may change. Roles already in a
project are not offered. Each choice is checked again when asked and when
answered (the walls and the role at that moment), and the change itself checks
once more. Card words are our own templates; a project's name is the only text
from the model that reaches a card, and only after the form's own check.

There is no ``agent.schedule``: agents have no time of day to run at yet (they
run when given a task, or with the morning's jobs), and the helper does not
invent one.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Protocol

from agentzaaheen.core.policy.access import Channel, Operation, Role
from agentzaaheen.core.policy.agents import AgentControl, AgentVerdict
from agentzaaheen.core.policy.chat_allow import TENANT_WIDE, ActFailed, ActionKind, Level, TenantWide
from agentzaaheen.core.policy.principal import Principal, may_on_dashboard
from agentzaaheen.core.policy.workspaces import MAX_NAME, LifecycleVerdict, WorkspaceControl
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import WorkspaceRow

PROJECT_CREATE = "project.create"
AGENT_ADD = "agent.add"
CONNECT_OPEN = "connect.open"
SEP = "/"  # a target naming a project and one thing in it: ``<project>/<role>``, ``<project>/<connector>``
MAX_LISTED = 12  # more choices than this are described in the prompt instead of listed one by one

CONNECT_ASKED = (
    "Nothing was done. The person now sees a card that opens the Connect screen, where they type any key "
    "or sign in themselves, never in this chat. Tell them to use it."
)

_CREATE_FAILED = {
    LifecycleVerdict.NAME_TAKEN: "A project with that address already exists (or did), so nothing was made.",
    LifecycleVerdict.BAD_NAME: "That name can't be used for a project, so nothing was made.",
    LifecycleVerdict.NOT_ALLOWED: "Your role can't add projects, so nothing was made.",
}
_ADD_FAILED = {
    AgentVerdict.ALREADY_GIVEN: "That project already has this agent, so nothing changed.",
    AgentVerdict.UNKNOWN_ROLE: "That role is no longer in the library, so nothing changed.",
    AgentVerdict.NOT_ALLOWED: "Your role can't add and switch on agents there, so nothing changed.",
    AgentVerdict.NEEDS_PASSKEY: "Switching an agent on needs Windows Hello, so nothing changed.",
}


class SetupDoors(Protocol):
    """What the setup kinds need, read fresh at every use (``tools.dashboard_chat_setup`` in real use)."""

    def workspaces(self) -> Sequence[WorkspaceRow]:
        """The active projects the dashboard serves (the server's own list)."""
        ...

    def library(self) -> RoleLibrary:
        """The role library: the starter roles an agent may be made from."""
        ...

    def connectors(self, slug: str) -> Sequence[tuple[str, str]]:
        """The services the Connect screen offers this project: ``(connector id, display name)``."""
        ...

    async def agent_control(self) -> AgentControl:
        """The agents' rules (the Agents tab's)."""
        ...

    async def workspace_control(self) -> WorkspaceControl:
        """The projects' rules (the Add a project form's)."""
        ...

    async def refresh(self) -> None:
        """Read the active projects again (a project was just added)."""
        ...


def split_target(target: str) -> tuple[str, str]:
    """``(project, thing)`` from a ``<project>/<thing>`` target (``("", "")`` if it is not one)."""
    project, sep, thing = target.partition(SEP)
    return (project, thing) if sep and project and thing else ("", "")


def project_name(target: str) -> str | None:
    """The proposed project name, cleaned as the form cleans it; ``None`` if the form would refuse it."""
    clean = " ".join(target.split())
    if not clean or len(clean) > MAX_NAME or not clean.isprintable() or SEP in clean:
        return None
    return clean


def usd(minor: int) -> str:
    """An amount in cents as the cards say it: ``USD 1,250.00``."""
    return f"USD {minor / 100:,.2f}"


def may(role: Role | None, now: datetime, *operations: Operation) -> bool:
    """Whether ``role`` may do every operation on the dashboard, with a passkey signed now where needed."""
    return role is not None and all(may_on_dashboard(role, op, now) for op in operations)


class ChatSetup:
    """The setup helper's kinds over the dashboard's own doors (built once; every read is fresh)."""

    def __init__(self, doors: SetupDoors, clock: Callable[[], datetime]) -> None:
        self._doors = doors
        self._clock = clock
        self._log = get_logger("agentzaaheen.chat_setup")

    def kinds(self) -> tuple[ActionKind, ...]:
        """``project.create``, ``agent.add`` and ``connect.open``."""
        return (
            ActionKind(
                kind=PROJECT_CREATE,
                tool="create_project",
                level=Level.DRAFT,
                operation=Operation.ADD_WORKSPACE,
                choices=(),
                description=(
                    "Create a new project with this name (it starts with no agents, switched off, with no "
                    "monthly cap). Undo: archive it from its page."
                ),
                says='Create the project "{target}".',
                always=False,
                offer=self._offer_project,
                accepts=lambda target: project_name(target) is not None,
                hint="the new project's name (1 to 80 characters, no '/')",
                scope=self._tenant,
                card=self._card_project,
                act=self._create_project,
            ),
            ActionKind(
                kind=AGENT_ADD,
                tool="add_agent",
                level=Level.DRAFT,
                operation=Operation.ASSIGN_AGENT,
                also=(Operation.RESUME,),
                choices=(),
                description=(
                    "Add one starter-role agent to a project and switch it on (the person confirms with "
                    "Windows Hello; the card shows the monthly cap). The arg is <project>/<role>."
                ),
                says="Add and switch on the agent {target}.",
                always=False,
                hint="<project>/<role>, e.g. shop/researcher (in a project's chat, the role alone)",
                example=("add a researcher agent to Shop", "Shop/researcher"),
                offer=self._offer_agents,
                scope=self.project_of,
                card=self._card_agent,
                act=self._add_agent,
            ),
            ActionKind(
                kind=CONNECT_OPEN,
                tool="open_connect_screen",
                level=Level.LINK,
                operation=Operation.CONNECT_CONNECTOR,
                choices=(),
                description=(
                    "Show the person a card that opens the Connect screen for one service in one project, "
                    "where they type the key or sign in themselves (never in this chat). It changes "
                    "nothing. The arg is <project>/<service>."
                ),
                says="Open the Connect screen for {target}.",
                always=False,
                hint="<project>/<service>, e.g. shop/github (in a project's chat, the service alone)",
                offer=self._offer_connect,
                scope=self.project_of,
                card=self._card_connect,
                asked=CONNECT_ASKED,
            ),
        )

    # ---- which projects, for whom

    def projects(self, principal: Principal, chat: str | None) -> list[WorkspaceRow]:
        """The projects this chat may name: its own (a project's chat), or every one this person sees."""
        return [
            w
            for w in self._doors.workspaces()
            if (chat is None or w.slug == chat) and principal.sees(w.workspace_id)
        ]

    async def _tenant(self, principal: Principal, _chat: str | None, target: str) -> TenantWide | None:
        """Adding a project is tenant-wide: the person's tenant role counts, wherever they ask."""
        if principal.tenant_role is None or project_name(target) is None:
            return None
        return TENANT_WIDE

    async def project_of(self, principal: Principal, chat: str | None, target: str) -> WorkspaceRow | None:
        """The project a target names, if this chat may name it and its person sees it."""
        slug, _ = split_target(target)
        return next((w for w in self.projects(principal, chat) if w.slug == slug), None)

    # ---- the closed choices, made for the person acting in this chat

    async def _offer_project(self, principal: Principal, _chat: str | None) -> tuple[str, ...] | None:
        offered = may(principal.tenant_role, self._clock(), Operation.ADD_WORKSPACE)
        say(self._log, "chat_setup_offered", kind=PROJECT_CREATE, count=int(offered))
        return () if offered else None

    async def _offer_agents(self, principal: Principal, chat: str | None) -> tuple[str, ...] | None:
        packs = self._doors.library().packs
        control = await self._doors.agent_control()
        choices: list[str] = []
        for workspace in self.projects(principal, chat):
            role = principal.role_in(workspace.workspace_id)
            if not may(role, self._clock(), Operation.ASSIGN_AGENT, Operation.RESUME):
                continue
            given = await control.given(workspace.workspace_id)
            choices += [f"{workspace.slug}{SEP}{p.id}" for p in packs if p.id not in given]
        say(self._log, "chat_setup_offered", kind=AGENT_ADD, count=len(choices))
        return tuple(choices) or None

    async def _offer_connect(self, principal: Principal, chat: str | None) -> tuple[str, ...] | None:
        choices = [
            f"{workspace.slug}{SEP}{connector}"
            for workspace in self.projects(principal, chat)
            if may(principal.role_in(workspace.workspace_id), self._clock(), Operation.CONNECT_CONNECTOR)
            for connector, _ in self._doors.connectors(workspace.slug)
        ]
        say(self._log, "chat_setup_offered", kind=CONNECT_OPEN, count=len(choices))
        return tuple(choices) or None

    # ---- the cards, in our own words

    async def _card_project(self, _chat: str | None, target: str) -> str:
        name = project_name(target) or ""
        return (
            f'Create a new project named "{name}". It starts with no agents, switched off, with no monthly '
            "cap, so nothing in it runs or spends. To undo, archive it from its page."
        )

    async def _card_agent(self, _chat: str | None, target: str) -> str:
        slug, role_id = split_target(target)
        workspace = next((w for w in self._doors.workspaces() if w.slug == slug), None)
        pack = self._doors.library().get(role_id)
        if workspace is None or pack is None:
            return "Add an agent to a project and switch it on."
        view = await (await self._doors.agent_control()).view(workspace.workspace_id)
        cap = (
            f"{workspace.name}'s monthly cap is {usd(view.cap_minor)} "
            f"({usd(view.spent_minor)} spent this month)"
            if view.cap_minor is not None
            else f"{workspace.name} has no monthly cap yet, so nothing in it can spend"
        )
        return (
            f"Add the {pack.title} agent to {workspace.name} and switch it on. Monthly cap: {cap}; the "
            "agent starts with no cap of its own, so it spends nothing until you give it one on the Agents "
            "tab. Allowing needs Windows Hello. To undo, switch it off on the Agents tab."
        )

    async def _card_connect(self, _chat: str | None, target: str) -> str:
        slug, connector = split_target(target)
        workspace = next((w for w in self._doors.workspaces() if w.slug == slug), None)
        shown = dict(self._doors.connectors(slug)).get(connector, connector)
        project = workspace.name if workspace is not None else slug
        return (
            f"Open the Connect screen for {shown} in {project}. You type any key or sign in there, with "
            "Windows Hello; the chat never sees it."
        )

    # ---- the changes, each checked again by its own page's rules

    async def _create_project(
        self, principal: Principal, _chat: str | None, target: str, _signed: datetime | None
    ) -> str:
        name = project_name(target)
        if name is None or principal.tenant_role is None:
            raise ActFailed(_CREATE_FAILED[LifecycleVerdict.NOT_ALLOWED])
        tenant_wide = principal.model_copy(update={"role": principal.tenant_role})
        control = await self._doors.workspace_control()
        added = await control.add(name, github=None, principal=tenant_wide, channel=Channel.DASHBOARD)
        if added.workspace is None:
            raise ActFailed(_CREATE_FAILED.get(added.verdict, "The project was not made."))
        await self._doors.refresh()
        return (
            f'Created the project "{added.workspace.name}" (address {added.workspace.slug}). It is in the '
            "Projects list, with no agents yet. To undo, archive it from its page."
        )

    async def _add_agent(
        self, principal: Principal, chat: str | None, target: str, signed: datetime | None
    ) -> str:
        workspace = await self.project_of(principal, chat, target)
        _, role_id = split_target(target)
        pack = self._doors.library().get(role_id)
        if workspace is None:  # outside this person's walls now, or not this chat's project
            raise ActFailed(_ADD_FAILED[AgentVerdict.NOT_ALLOWED])
        if pack is None:
            raise ActFailed(_ADD_FAILED[AgentVerdict.UNKNOWN_ROLE])
        inside = principal.in_workspace(workspace.workspace_id)
        verdict = await (await self._doors.agent_control()).give_on(
            workspace.workspace_id,
            role_id,
            principal=inside,
            channel=Channel.DASHBOARD,
            step_up_at=signed,
        )
        if verdict is not AgentVerdict.DONE:
            raise ActFailed(_ADD_FAILED.get(verdict, "The agent was not added, so nothing changed."))
        return (
            f"Added the {pack.title} agent to {workspace.name} and switched it on. It spends nothing until "
            "it has a monthly cap (Agents tab)."
        )


__all__ = [
    "AGENT_ADD",
    "CONNECT_ASKED",
    "CONNECT_OPEN",
    "PROJECT_CREATE",
    "SEP",
    "ChatSetup",
    "SetupDoors",
    "may",
    "project_name",
    "split_target",
    "usd",
]
