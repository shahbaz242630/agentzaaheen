"""Ask an agent to work a task (F20 slice 3b-2b): one run of the model agent, in the background.

The Chairman names the agent and writes the task on the dashboard. The run
goes through the runner like every other (switches, caps, the door, the gate,
the audit), on the local model, with the agent's own frozen role pack and only
the tools it was given. What it finds is one finding on the Agents tab; what
it would do is a proposal for the Chairman (slice 3b-2a). One run per agent
at a time.

The agent first reads the brief of the workspace it was asked in, and only
that one (``tools.dashboard_briefs``, ``--briefs``): what the project is, in our
own words. Without one it works as before.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from agentzaaheen.core.llm_gateway import ChatModel
from agentzaaheen.core.policy import AgentControl
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.runner import Runner, WorkspaceTools
from agentzaaheen.core.runner.tool_loop import MAX_TASK_CHARS, ToolLoopWork
from agentzaaheen.core.sdk import ModelLevel, get_logger, say
from agentzaaheen.core.store import AgentRun, StoreError, WorkspaceRow


class AskVerdict(StrEnum):
    """How an ask ended. Safe to log and show."""

    STARTED = "ask.started"
    NO_MODEL = "ask.no_model"  # no model reachable, or the role is not allowed one that can do this
    UNKNOWN_ROLE = "ask.unknown_role"
    BUSY = "ask.busy"  # this agent is already working a task
    EMPTY = "ask.empty"


class AgentSwitchboard(Protocol):
    """What asking needs from the laptop switches (``LaptopSwitches``)."""

    async def agent_control(self) -> AgentControl:
        """The agents' rules (opens the database on first use)."""
        ...

    async def agent_runs(self, workspace_id: UUID, agent_id: UUID) -> list[AgentRun]:
        """The agent's newest runs with their findings."""
        ...

    async def runner(
        self, model: ChatModel | None, *, workspace_tools: WorkspaceTools | None = None
    ) -> Runner:
        """The runner, with ``model`` (and a workspace's own tools, e.g. its folders)."""
        ...


class LaptopAsk:
    """Starts model-agent runs on the laptop and keeps them until they end."""

    def __init__(
        self,
        switches: AgentSwitchboard,
        model: ChatModel | None,
        library: RoleLibrary,
        *,
        workspace_tools: WorkspaceTools | None = None,
        briefs: Callable[[str], str] | None = None,
    ) -> None:
        self._workspace_tools = workspace_tools  # a workspace's Our server folders (F18 slice 3b)
        self._briefs = briefs  # a workspace's brief by its slug ("" for none): ProjectBriefs in real use
        self._switches = switches
        self._model = model
        self._library = library
        self._running: dict[UUID, asyncio.Task[None]] = {}
        self._log = get_logger("agentzaaheen.ask")

    async def ask(self, workspace: WorkspaceRow, agent_id: UUID, task: str) -> str:
        """Start one run of the agent on ``task``; the verdict, or the run's refusal code (``run.*``)."""
        task = task.strip()[:MAX_TASK_CHARS]
        refused, role_id = await self._refusal(workspace, agent_id, task)
        if refused is not None or role_id is None:
            return refused or AskVerdict.UNKNOWN_ROLE.value
        # The brief of the workspace asked in, which is the one the run below works in: never another's.
        brief = "" if self._briefs is None else self._briefs(workspace.slug)
        work = ToolLoopWork(role_id, task, brief=brief)
        self._running[agent_id] = asyncio.create_task(self._work(workspace, agent_id, work))
        say(self._log, "agent_asked", workspace=workspace.slug, role=role_id, chars=len(task))
        return AskVerdict.STARTED.value

    async def _refusal(  # noqa: PLR0911  # one return per rule, read top to bottom
        self, workspace: WorkspaceRow, agent_id: UUID, task: str
    ) -> tuple[str | None, str | None]:
        """(why not, or None; the agent's role when it may)."""
        if not task:
            return AskVerdict.EMPTY.value, None
        if self._model is None:
            return AskVerdict.NO_MODEL.value, None
        if agent_id in self._running:
            return AskVerdict.BUSY.value, None
        permit = await (await self._switches.agent_control()).may_run(workspace.workspace_id, agent_id)
        if permit.refusal is not None:
            return permit.refusal.value, None
        role = None if permit.agent is None else self._library.get(permit.agent.role_id)
        if role is None:
            return AskVerdict.UNKNOWN_ROLE.value, None
        if role.level < ModelLevel.LOCAL:
            return AskVerdict.NO_MODEL.value, None
        return None, role.id

    async def _work(self, workspace: WorkspaceRow, agent_id: UUID, work: ToolLoopWork) -> None:
        try:
            runner = await self._switches.runner(self._model, workspace_tools=self._workspace_tools)
            report = await runner.run(workspace.workspace_id, agent_id, work)
            say(
                self._log,
                "agent_ask_ended",
                workspace=workspace.slug,
                role=work.role_id,
                outcome=None if report.outcome is None else report.outcome.value,
                code=report.code,
                findings=report.findings,
            )
        except StoreError as exc:
            say(
                self._log,
                "agent_ask_failed",
                workspace=workspace.slug,
                role=work.role_id,
                code=exc.code.value,
            )
        finally:
            self._running.pop(agent_id, None)

    async def answers(self, workspace: WorkspaceRow, agent_id: UUID) -> tuple[bool, list[AgentRun]]:
        """(working on a task now, its newest runs with their findings)."""
        runs = await self._switches.agent_runs(workspace.workspace_id, agent_id)
        return agent_id in self._running, runs

    async def wait(self) -> None:
        """Wait for every run started so far (tests, and a calm shutdown)."""
        await asyncio.gather(*self._running.values(), return_exceptions=True)
