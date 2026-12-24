"""The Agents tab: the role library, each workspace's agents, switches and caps (ADR-039, F17 slice 3).

Every route sits behind the workspace door (``/api/workspaces/{slug}/...``).
A change that lowers risk (switch off, pause, lower or remove a cap) is done
at once. A riskier one (switch on, resume, a first or higher cap) answers
``agents.needs_passkey``; the page then asks for options to sign *that exact
change* with Windows Hello (its values are in the challenge's purpose) and
sends the change again with the signed answer. A signature fits nothing else.

Custom MCP tools (F20 slice 3b-1b): ``GET .../agent-tools`` lists the tools of
approved servers that could be given; giving one to an agent is signed with
Windows Hello for that agent, that tool and that approved list
(``.../agents/{id}/tools/options`` then ``.../agents/{id}/tools``); taking one
away (``.../tools/remove``) is done at once. Tool names and descriptions are
the server's own words: the page shows them as plain text.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.llm_gateway.model_map import MODELS
from agentzaaheen.core.policy import (
    AgentControl,
    AgentMcpTools,
    AgentVerdict,
    Channel,
    GiveVerdict,
    Giving,
    PasskeyApprovals,
    RunsReport,
)
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.sdk import ModelLevel
from agentzaaheen.core.store import StoreError, WorkspaceRow

_SLUG = r"^[a-z0-9]+(-[a-z0-9]+)*$"
_TOOL = r"^[A-Za-z0-9_./-]{1,128}$"
_FINGERPRINT = r"^[0-9a-f]{64}$"
MAX_CAP_MINOR = 100_000_000  # USD 1,000,000 a month: anything above is a typo
LOCAL_MODELS = frozenset(entry.model_id for entry in MODELS.values() if not entry.cloud)
_LEVEL_WORDS = {ModelLevel.SONNET: "Claude Sonnet", ModelLevel.OPUS: "Claude Opus"}


def model_warning(card_level: ModelLevel | None, model: str) -> str | None:
    """A plain warning when the job card asks for a cloud model but the agent runs on a local one."""
    wanted = _LEVEL_WORDS.get(card_level) if card_level is not None else None
    if wanted is None or model not in LOCAL_MODELS:
        return None
    return (
        f"Its job card asks for {wanted}, but it runs on {model}, a local model: its work may be weaker "
        "than the card expects."
    )


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RoleChoice(_View):
    """One role in the library, as the "+ Add an agent" list shows it."""

    id: str = Field(pattern=_SLUG, max_length=64)
    title: str = Field(max_length=200)
    mission: str = Field(max_length=200)
    permission: Literal["read", "draft", "act"]
    tools: tuple[str, ...] = ()  # what its job card names (F15): an agent can use only these
    starts: Literal["daily", "last", "asked"] = "daily"  # what a setup suggests ("last": after the others)


class GivenToolOut(_View):
    """A custom MCP tool given to an agent. ``live``: its server is still approved as when it was given."""

    server_id: UUID
    server: str | None  # None when the server was removed
    tool: str
    level: Literal["read", "act"]
    live: bool


class ToolChoiceOut(_View):
    """A tool of an approved server that could be given (its words are the server's own, unchecked)."""

    server_id: UUID
    server: str
    tool: str
    description: str
    level: Literal["read", "act"]
    fingerprint: str = Field(pattern=_FINGERPRINT)
    gate_name: str | None


class ToolIn(_View):
    """Which tool of which server."""

    server_id: UUID
    tool: str = Field(pattern=_TOOL)


class GiveToolIn(ToolIn):
    """A tool to give, from the approved list the Chairman was shown (its fingerprint)."""

    fingerprint: str = Field(pattern=_FINGERPRINT)


class SignedGiveToolIn(GiveToolIn):
    """The same, with Windows Hello's signed answer."""

    credential: dict[str, Any] | None = None


class RoleUpdateOut(_View):
    """A newer copy of the agent's role, and what taking it changes (asked for with a passkey)."""

    version: str = Field(pattern=_FINGERPRINT)
    adds: tuple[str, ...]
    drops: tuple[str, ...]
    permission: Literal["read", "draft", "act"]
    permission_before: Literal["read", "draft", "act"]


class RoleUpdateIn(_View):
    """Take this copy of the role: the one the person was shown."""

    version: str = Field(pattern=_FINGERPRINT)


class SignedRoleUpdateIn(RoleUpdateIn):
    """The same, with Windows Hello's signed answer."""

    credential: dict[str, Any] | None = None


class AgentOut(_View):
    """One agent of a workspace."""

    id: UUID
    role_id: str = Field(pattern=_SLUG, max_length=64)
    title: str = Field(max_length=200)
    enabled: bool
    model: str
    cap_minor: int | None
    spent_minor: int = Field(ge=0)
    newer_version: bool
    role_update: RoleUpdateOut | None = None
    tools: tuple[GivenToolOut, ...] = ()  # custom MCP tools given to it
    # Its job card asks for a stronger model than the one it runs on (agent quality #9): said, never hidden.
    model_warning: str | None = Field(default=None, max_length=300)


class WorkspaceAgentsOut(_View):
    """A workspace's switch, cap, spend this month and agents. ``switches``: changes are possible here."""

    enabled: bool
    cap_minor: int | None
    spent_minor: int = Field(ge=0)
    agents: tuple[AgentOut, ...]
    switches: bool


class GiveIn(_View):
    """Give the workspace an agent for this role."""

    role_id: str = Field(pattern=_SLUG, max_length=64)


class SwitchIn(_View):
    """The switch and cap wanted. ``cap_minor`` ``None`` removes the cap (then nothing may be spent)."""

    enabled: bool
    cap_minor: int | None = Field(default=None, ge=0, le=MAX_CAP_MINOR)


class SignedSwitchIn(SwitchIn):
    """The same change, with Windows Hello's signed answer when it is a riskier one."""

    credential: dict[str, Any] | None = None


class StepUpOptions(_View):
    """WebAuthn options for signing one exact change."""

    options: dict[str, Any]


def purpose(kind: Literal["agent", "workspace"], target: UUID, change: SwitchIn) -> str:
    """The challenge's purpose: names exactly this change, so its signature fits nothing else."""
    cap = "none" if change.cap_minor is None else str(change.cap_minor)
    return f"step:{kind}:{target}:{'on' if change.enabled else 'off'}:{cap}"


def role_purpose(agent_id: UUID, version: str) -> str:
    """The challenge's purpose for a role update: this agent, this copy of its role, nothing else."""
    return f"step:agent-role:{agent_id}:{version}"


class AgentSwitches(Protocol):
    """What the Agents tab needs (``DashboardAgents`` in real use)."""

    def roles(self) -> tuple[RoleChoice, ...]:
        """The role library."""
        ...

    async def view(self, workspace: WorkspaceRow) -> WorkspaceAgentsOut:
        """The workspace's agents, switch and cap."""
        ...

    async def give(self, workspace: WorkspaceRow, role_id: str) -> AgentVerdict:
        """Give the workspace an agent (switched off, no cap)."""
        ...

    async def set_agent(
        self, workspace: WorkspaceRow, agent_id: UUID, change: SwitchIn, credential: dict[str, Any] | None
    ) -> AgentVerdict:
        """Change one agent's switch and cap."""
        ...

    async def update_role(
        self, workspace: WorkspaceRow, agent_id: UUID, version: str, credential: dict[str, Any] | None
    ) -> AgentVerdict:
        """Move an agent to the newer copy of its role, once signed."""
        ...

    async def set_workspace(
        self, workspace: WorkspaceRow, change: SwitchIn, credential: dict[str, Any] | None
    ) -> AgentVerdict:
        """Change the workspace's switch and cap."""
        ...

    async def options(self, step: str) -> dict[str, Any]:
        """Options for Windows Hello to sign the change named by ``step``."""
        ...

    async def tool_choices(self) -> tuple[ToolChoiceOut, ...]:
        """The tools of approved custom MCP servers that could be given."""
        ...

    async def tool_options(self, agent_id: UUID, giving: GiveToolIn) -> dict[str, Any]:
        """Options for Windows Hello to sign giving exactly this tool to this agent."""
        ...

    async def give_tool(
        self, workspace: WorkspaceRow, agent_id: UUID, giving: GiveToolIn, credential: dict[str, Any] | None
    ) -> GiveVerdict:
        """Give an agent one custom tool, once signed."""
        ...

    async def take_tool(self, workspace: WorkspaceRow, agent_id: UUID, tool: ToolIn) -> GiveVerdict:
        """Take a custom tool away from an agent."""
        ...


def _giving(agent_id: UUID, giving: GiveToolIn) -> Giving:
    return Giving(agent_id, giving.server_id, giving.tool, giving.fingerprint)


class DashboardAgents:
    """The Agents tab on this laptop, changed by the person the request acts for (ADR-042)."""

    def __init__(
        self,
        control: AgentControl,
        passkeys: PasskeyApprovals,
        library: RoleLibrary,
        tools: AgentMcpTools | None = None,
    ) -> None:
        self._control = control
        self._passkeys = passkeys
        self._library = library
        self._tools = tools

    def roles(self) -> tuple[RoleChoice, ...]:
        """The role library, in name order."""
        return self.roles_of(self._library)

    @staticmethod
    def roles_of(library: RoleLibrary) -> tuple[RoleChoice, ...]:
        """A library as the "+ Add an agent" list shows it: the system's own packs left out."""
        return tuple(
            RoleChoice(
                id=p.id,
                title=p.title,
                mission=p.mission,
                permission=p.permission,
                tools=tuple(sorted(p.tools)),
                starts=p.starts,
            )
            for p in library.offered
        )

    async def runs_report(self, workspace: WorkspaceRow, since: datetime) -> RunsReport:
        """The workspace's runs since ``since`` that did not run or were skipped (its daily summary, F11)."""
        return await self._control.runs_report(workspace.workspace_id, since)

    async def view(self, workspace: WorkspaceRow) -> WorkspaceAgentsOut:
        """The workspace's agents, switch, cap and spend this month."""
        seen = await self._control.view(workspace.workspace_id)
        given = [] if self._tools is None else await self._tools.given(workspace.workspace_id)
        agents = tuple(
            AgentOut(
                id=v.agent.agent_id,
                role_id=v.agent.role_id,
                title=v.title,
                enabled=v.agent.enabled,
                model=v.agent.model,
                cap_minor=v.agent.cap_minor,
                spent_minor=v.spent_minor,
                newer_version=v.newer_version,
                role_update=None
                if v.update is None
                else RoleUpdateOut(
                    version=v.update.version,
                    adds=v.update.adds,
                    drops=v.update.drops,
                    permission=v.update.permission,
                    permission_before=v.update.permission_before,
                ),
                model_warning=model_warning(self._level(v.agent.role_id), v.agent.model),
                tools=tuple(
                    GivenToolOut(
                        server_id=g.server_id,
                        server=g.server,
                        tool=g.tool,
                        level="read" if g.level == "read" else "act",
                        live=g.live,
                    )
                    for g in given
                    if g.agent_id == v.agent.agent_id
                ),
            )
            for v in seen.agents
        )
        return WorkspaceAgentsOut(
            enabled=seen.enabled,
            cap_minor=seen.cap_minor,
            spent_minor=seen.spent_minor,
            agents=agents,
            switches=True,
        )

    def _level(self, role_id: str) -> ModelLevel | None:
        pack = self._library.get(role_id)
        return None if pack is None else pack.level

    async def give(self, workspace: WorkspaceRow, role_id: str) -> AgentVerdict:
        """Give the workspace an agent for ``role_id``."""
        return await self._control.give(
            workspace.workspace_id, role_id, principal=acting(), channel=Channel.DASHBOARD
        )

    async def set_agent(
        self, workspace: WorkspaceRow, agent_id: UUID, change: SwitchIn, credential: dict[str, Any] | None
    ) -> AgentVerdict:
        """Change one agent; a signed answer must be for exactly this change."""
        step = None
        if credential is not None:
            step = await self._passkeys.step_up(purpose("agent", agent_id, change), credential, by=acting())
            if step is None:
                return AgentVerdict.PASSKEY_FAILED
        return await self._control.set_agent(
            workspace.workspace_id,
            agent_id,
            enabled=change.enabled,
            cap_minor=change.cap_minor,
            principal=acting(),
            channel=Channel.DASHBOARD,
            step_up_at=step,
        )

    async def update_role(
        self, workspace: WorkspaceRow, agent_id: UUID, version: str, credential: dict[str, Any] | None
    ) -> AgentVerdict:
        """Move an agent to the newer copy of its role; the signed answer must be for exactly that copy."""
        step = None
        if credential is not None:
            step = await self._passkeys.step_up(role_purpose(agent_id, version), credential, by=acting())
            if step is None:
                return AgentVerdict.PASSKEY_FAILED
        return await self._control.update_role(
            workspace.workspace_id,
            agent_id,
            version=version,
            principal=acting(),
            channel=Channel.DASHBOARD,
            step_up_at=step,
        )

    async def set_workspace(
        self, workspace: WorkspaceRow, change: SwitchIn, credential: dict[str, Any] | None
    ) -> AgentVerdict:
        """Change the workspace's switch and cap; a signed answer must be for exactly this change."""
        step = None
        if credential is not None:
            step = await self._passkeys.step_up(
                purpose("workspace", workspace.workspace_id, change), credential, by=acting()
            )
            if step is None:
                return AgentVerdict.PASSKEY_FAILED
        return await self._control.set_workspace(
            workspace.workspace_id,
            enabled=change.enabled,
            cap_minor=change.cap_minor,
            principal=acting(),
            channel=Channel.DASHBOARD,
            step_up_at=step,
        )

    async def options(self, step: str) -> dict[str, Any]:
        """Options for Windows Hello to sign the change named by ``step``."""
        return await self._passkeys.step_up_options(step)

    async def tool_choices(self) -> tuple[ToolChoiceOut, ...]:
        """The tools of approved custom MCP servers that could be given (none without the tool rules)."""
        if self._tools is None:
            return ()
        return tuple(
            ToolChoiceOut(
                server_id=c.server_id,
                server=c.server,
                tool=c.tool,
                description=c.description,
                level="read" if c.level == "read" else "act",
                fingerprint=c.fingerprint,
                gate_name=c.gate_name,
            )
            for c in await self._tools.choices()
        )

    async def tool_options(self, agent_id: UUID, giving: GiveToolIn) -> dict[str, Any]:
        """Options for Windows Hello to sign giving exactly this tool to this agent (none without rules)."""
        if self._tools is None:
            return {}
        return await self._tools.give_options(_giving(agent_id, giving))

    async def give_tool(
        self, workspace: WorkspaceRow, agent_id: UUID, giving: GiveToolIn, credential: dict[str, Any] | None
    ) -> GiveVerdict:
        """Give an agent one custom tool, once Windows Hello signed exactly this."""
        if self._tools is None:
            return GiveVerdict.NOT_ALLOWED
        return await self._tools.give(
            workspace.workspace_id, _giving(agent_id, giving), credential, principal=acting()
        )

    async def take_tool(self, workspace: WorkspaceRow, agent_id: UUID, tool: ToolIn) -> GiveVerdict:
        """Take a custom tool away from an agent at once."""
        if self._tools is None:
            return GiveVerdict.NOT_ALLOWED
        taken = Giving(agent_id, tool.server_id, tool.tool, "")
        return await self._tools.take(workspace.workspace_id, taken, principal=acting())


def agent_routes(app: FastAPI, agents: AgentSwitches | None, refuse_foreign: Callable[..., Any]) -> None:
    """The Agents tab's routes, every one behind the workspace door."""

    def ready() -> AgentSwitches:
        if agents is None:
            raise HTTPException(status_code=503, detail="agents.read_only")
        return agents

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="agents.store_unavailable") from None
        except PasskeyError as exc:
            raise HTTPException(status_code=409, detail=exc.code) from None

    async def changed(
        workspace: WorkspaceRow, call: Awaitable[AgentVerdict | GiveVerdict]
    ) -> WorkspaceAgentsOut:
        verdict = await stored(call)
        if verdict not in {AgentVerdict.DONE, GiveVerdict.DONE}:
            raise HTTPException(status_code=409, detail=verdict.value)
        return await stored(ready().view(workspace))

    @app.get("/api/roles")
    def list_roles() -> tuple[RoleChoice, ...]:
        return () if agents is None else agents.roles()

    @app.get("/api/workspaces/{slug}/agents")
    async def list_agents(workspace: InWorkspace) -> WorkspaceAgentsOut:
        if agents is None:
            return WorkspaceAgentsOut(enabled=False, cap_minor=None, spent_minor=0, agents=(), switches=False)
        return await stored(agents.view(workspace))

    @app.post("/api/workspaces/{slug}/agents", dependencies=[Depends(refuse_foreign)])
    async def give_agent(workspace: InWorkspace, given: GiveIn) -> WorkspaceAgentsOut:
        return await changed(workspace, ready().give(workspace, given.role_id))

    @app.post("/api/workspaces/{slug}/agents/{agent_id}", dependencies=[Depends(refuse_foreign)])
    async def set_agent(workspace: InWorkspace, agent_id: UUID, change: SignedSwitchIn) -> WorkspaceAgentsOut:
        wanted = SwitchIn(enabled=change.enabled, cap_minor=change.cap_minor)
        return await changed(workspace, ready().set_agent(workspace, agent_id, wanted, change.credential))

    @app.post("/api/workspaces/{slug}/agents/{agent_id}/options", dependencies=[Depends(refuse_foreign)])
    async def agent_options(workspace: InWorkspace, agent_id: UUID, change: SwitchIn) -> StepUpOptions:
        del workspace  # the door has checked the address; the purpose names the agent
        return StepUpOptions(options=await stored(ready().options(purpose("agent", agent_id, change))))

    @app.post("/api/workspaces/{slug}/agents/{agent_id}/role", dependencies=[Depends(refuse_foreign)])
    async def update_role(
        workspace: InWorkspace, agent_id: UUID, wanted: SignedRoleUpdateIn
    ) -> WorkspaceAgentsOut:
        return await changed(
            workspace, ready().update_role(workspace, agent_id, wanted.version, wanted.credential)
        )

    @app.post("/api/workspaces/{slug}/agents/{agent_id}/role/options", dependencies=[Depends(refuse_foreign)])
    async def role_options(workspace: InWorkspace, agent_id: UUID, wanted: RoleUpdateIn) -> StepUpOptions:
        del workspace  # the door has checked the address; the purpose names the agent
        return StepUpOptions(options=await stored(ready().options(role_purpose(agent_id, wanted.version))))

    @app.post("/api/workspaces/{slug}/settings", dependencies=[Depends(refuse_foreign)])
    async def set_workspace(workspace: InWorkspace, change: SignedSwitchIn) -> WorkspaceAgentsOut:
        wanted = SwitchIn(enabled=change.enabled, cap_minor=change.cap_minor)
        return await changed(workspace, ready().set_workspace(workspace, wanted, change.credential))

    @app.get("/api/workspaces/{slug}/agent-tools")
    async def tool_choices(workspace: InWorkspace) -> tuple[ToolChoiceOut, ...]:
        del workspace  # the door has checked the address; approved servers are the tenant's
        return () if agents is None else await stored(agents.tool_choices())

    @app.post(
        "/api/workspaces/{slug}/agents/{agent_id}/tools/options", dependencies=[Depends(refuse_foreign)]
    )
    async def tool_options(workspace: InWorkspace, agent_id: UUID, giving: GiveToolIn) -> StepUpOptions:
        del workspace  # the door has checked the address; the purpose names the agent
        return StepUpOptions(options=await stored(ready().tool_options(agent_id, giving)))

    @app.post("/api/workspaces/{slug}/agents/{agent_id}/tools", dependencies=[Depends(refuse_foreign)])
    async def give_tool(
        workspace: InWorkspace, agent_id: UUID, giving: SignedGiveToolIn
    ) -> WorkspaceAgentsOut:
        wanted = GiveToolIn(server_id=giving.server_id, tool=giving.tool, fingerprint=giving.fingerprint)
        return await changed(workspace, ready().give_tool(workspace, agent_id, wanted, giving.credential))

    @app.post("/api/workspaces/{slug}/agents/{agent_id}/tools/remove", dependencies=[Depends(refuse_foreign)])
    async def take_tool(workspace: InWorkspace, agent_id: UUID, tool: ToolIn) -> WorkspaceAgentsOut:
        return await changed(workspace, ready().take_tool(workspace, agent_id, tool))

    @app.post("/api/workspaces/{slug}/settings/options", dependencies=[Depends(refuse_foreign)])
    async def workspace_options(workspace: InWorkspace, change: SwitchIn) -> StepUpOptions:
        return StepUpOptions(
            options=await stored(ready().options(purpose("workspace", workspace.workspace_id, change)))
        )
