"""Give an agent a task (F20 slice 3b-2b; background tasks, Agents tab revamp 12 Dec 2026).

The Chairman names the agent and writes the task on the dashboard. The task is
kept (``agent_tasks``, migration 0058) as queued, and the page is free at once:
he can close it, open another agent and give that one a task too. A worker per
agent takes its queued tasks one at a time, oldest first, and works each as one
run through the runner like every other (switches, caps, the door, the gate,
the audit), on the local model, with the agent's own frozen role pack and only
the tools it was given. What it finds is the run's findings; what it would do
is a proposal for the Chairman on the Proposals tab (the golden rule: agents
only read on their own).

When a task ends it waits as a notification (the bell in the top bar) until he
has seen it, and, when a phone alert path is set up, his phone is told
"<agent> finished a task in <project>" (never the task's own words, SECURITY
AU-2). A dashboard that stops while a task runs marks it failed
(``task.interrupted``) at its next start, and picks up the tasks still queued.

The agent first reads the brief of the workspace it was asked in, and only
that one (``tools.dashboard_briefs``, ``--briefs``): what the project is, in our
own words. Without one it works as before.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid4

import httpx
from pydantic import SecretStr

from agentzaaheen.core.api.agent_ask import Asked, TaskView, Unseen
from agentzaaheen.core.llm_gateway import ChatModel
from agentzaaheen.core.net import PushClient
from agentzaaheen.core.policy import AgentControl, AuditDraft, AuditOutcome
from agentzaaheen.core.registry.roles import RoleLibrary
from agentzaaheen.core.runner import Runner, WorkspaceTools
from agentzaaheen.core.runner.tool_loop import MAX_TASK_CHARS, ToolLoopWork
from agentzaaheen.core.sdk import ModelLevel, RunOutcome, SourceError, get_logger, say
from agentzaaheen.core.store import AgentRun, AgentTask, AgentTasks, StoreError, TaskState, WorkspaceRow

TASK_ERROR = "task.error"  # the run broke in a way nothing else names
MAX_WAITING = 5  # tasks queued or running per agent: more waits for one of them to end
ANSWERED = frozenset({RunOutcome.OK, RunOutcome.NOTHING_FOUND})
Phone = Callable[[str, str], Awaitable[None]]  # (title, message): one phone alert, never raises


class AskVerdict(StrEnum):
    """How an ask ended. Safe to log and show."""

    STARTED = "ask.started"  # kept as queued; the agent's worker takes it
    NO_MODEL = "ask.no_model"  # no model reachable, or the role is not allowed one that can do this
    UNKNOWN_ROLE = "ask.unknown_role"
    BUSY = "ask.busy"  # this agent already has MAX_WAITING tasks waiting
    EMPTY = "ask.empty"


class AgentSwitchboard(Protocol):
    """What asking needs from the laptop switches (``LaptopSwitches``)."""

    async def agent_control(self) -> AgentControl:
        """The agents' rules (opens the database on first use)."""
        ...

    async def agent_runs(self, workspace_id: UUID, agent_id: UUID) -> list[AgentRun]:
        """The agent's newest runs with their findings."""
        ...

    async def runs_by_id(self, workspace_id: UUID, run_ids: Sequence[UUID]) -> list[AgentRun]:
        """These runs of the workspace, with their findings."""
        ...

    async def agent_tasks(self, workspace_id: UUID) -> AgentTasks:
        """The workspace's tasks (behind its wall)."""
        ...

    async def record(self, draft: AuditDraft) -> None:
        """Append one decision to the audit log."""
        ...

    async def runner(
        self, model: ChatModel | None, *, workspace_tools: WorkspaceTools | None = None
    ) -> Runner:
        """The runner, with ``model`` (and a workspace's own tools, e.g. its folders)."""
        ...


class LaptopAsk:
    """Keeps the tasks given to agents and works them in the background, one per agent at a time."""

    def __init__(  # noqa: PLR0913  # the database, the model, the roles, and what each run and end is given
        self,
        switches: AgentSwitchboard,
        model: ChatModel | None,
        library: RoleLibrary,
        *,
        clock: Callable[[], datetime],
        workspace_tools: WorkspaceTools | None = None,
        briefs: Callable[[str], str] | None = None,
        workspaces: Callable[[], Sequence[WorkspaceRow]] | None = None,
        phone: Phone | None = None,
    ) -> None:
        self._workspace_tools = workspace_tools  # a workspace's Our server folders (F18 slice 3b)
        self._briefs = briefs  # a workspace's brief by its slug ("" for none): ProjectBriefs in real use
        self._switches = switches
        self._model = model
        self._library = library
        self._clock = clock
        self._workspaces = workspaces  # the active workspaces, for picking up tasks at start
        self._phone = phone
        self._running: dict[UUID, asyncio.Task[None]] = {}  # each agent's worker while it has tasks
        self._again: set[UUID] = set()  # agents given a task while their worker was already going
        self._log = get_logger("agentzaaheen.ask")

    # ---- giving a task

    async def ask(self, workspace: WorkspaceRow, agent_id: UUID, task: str, *, actor: str) -> Asked:
        """Keep ``task`` for the agent and start its worker; the verdict, or the run's refusal (``run.*``)."""
        task = task.strip()[:MAX_TASK_CHARS]
        refused, role_id = await self._refusal(workspace, agent_id, task)
        now = self._clock()
        if refused is not None or role_id is None:
            verdict = refused or AskVerdict.UNKNOWN_ROLE.value
            await self._audit(workspace, agent_id, actor, now, verdict)
            return Asked(verdict)
        kept = AgentTask(uuid4(), agent_id, task, actor, now, TaskState.QUEUED)
        await (await self._switches.agent_tasks(workspace.workspace_id)).add(kept)
        await self._audit(workspace, agent_id, actor, now, AskVerdict.STARTED.value, chars=len(task))
        say(self._log, "agent_asked", workspace=workspace.slug, role=role_id, chars=len(task))
        self._wake(workspace, agent_id)
        return Asked(AskVerdict.STARTED.value, kept.task_id)

    async def _refusal(  # noqa: PLR0911  # one return per rule, read top to bottom
        self, workspace: WorkspaceRow, agent_id: UUID, task: str
    ) -> tuple[str | None, str | None]:
        """(why not, or None; the agent's role when it may)."""
        if not task:
            return AskVerdict.EMPTY.value, None
        if self._model is None:
            return AskVerdict.NO_MODEL.value, None
        permit = await (await self._switches.agent_control()).may_run(workspace.workspace_id, agent_id)
        if permit.refusal is not None:
            return permit.refusal.value, None
        role = None if permit.agent is None else self._library.get(permit.agent.role_id)
        if role is None:
            return AskVerdict.UNKNOWN_ROLE.value, None
        if role.level < ModelLevel.LOCAL:
            return AskVerdict.NO_MODEL.value, None
        tasks = await self._switches.agent_tasks(workspace.workspace_id)
        if await tasks.waiting(agent_id) >= MAX_WAITING:
            return AskVerdict.BUSY.value, None
        return None, role.id

    async def _audit(  # noqa: PLR0913  # each is a separate audit field
        self,
        workspace: WorkspaceRow,
        agent_id: UUID,
        actor: str,
        now: datetime,
        verdict: str,
        *,
        chars: int = 0,
    ) -> None:
        kept = verdict == AskVerdict.STARTED.value
        await self._switches.record(
            AuditDraft(
                at=now,
                actor=actor,
                action="agents.task_given",
                outcome=AuditOutcome.ALLOW if kept else AuditOutcome.DENY,
                reason_code=verdict,
                correlation_id=uuid4(),
                project_id=workspace.workspace_id,
                target_ref=f"agent:{agent_id}",
                details={"verdict": verdict, "chars": chars},  # the task's length, never its words
            )
        )

    # ---- working tasks

    def _wake(self, workspace: WorkspaceRow, agent_id: UUID) -> None:
        """Start the agent's worker unless it is already working through its tasks."""
        if agent_id in self._running:
            # Its worker may be finding the queue empty right now: it looks once more before it stops.
            self._again.add(agent_id)
        else:
            self._running[agent_id] = asyncio.create_task(self._work_through(workspace, agent_id))

    async def _work_through(self, workspace: WorkspaceRow, agent_id: UUID) -> None:
        try:
            tasks = await self._switches.agent_tasks(workspace.workspace_id)
            while True:
                self._again.discard(agent_id)
                task = await tasks.claim(agent_id, self._clock())
                if task is None:
                    if agent_id in self._again:
                        continue  # a task was kept while the queue was being read
                    break
                await self._work(workspace, tasks, task)
        except StoreError as exc:
            say(self._log, "agent_ask_failed", workspace=workspace.slug, role="asked", code=exc.code.value)
        finally:
            self._running.pop(agent_id, None)

    async def _work(self, workspace: WorkspaceRow, tasks: AgentTasks, task: AgentTask) -> None:
        """Work one task as one run, and keep how it ended."""
        role_id = await self._role_of(workspace, task.agent_id)
        # The brief of the workspace asked in, which is the one the run below works in: never another's.
        brief = "" if self._briefs is None else self._briefs(workspace.slug)
        work = ToolLoopWork(role_id, task.task, brief=brief)
        try:
            runner = await self._switches.runner(self._model, workspace_tools=self._workspace_tools)
            report = await runner.run(workspace.workspace_id, task.agent_id, work)
        except StoreError as exc:
            await self._failed(workspace, tasks, task, role_id, exc.code.value)
            return
        except Exception:  # noqa: BLE001  # whatever broke, the task ends as failed, never stuck as running
            await self._failed(workspace, tasks, task, role_id, TASK_ERROR)
            return
        finished = report.outcome in ANSWERED
        await tasks.end(
            task.task_id,
            TaskState.FINISHED if finished else TaskState.FAILED,
            self._clock(),
            run_id=report.run_id,
            outcome=None if report.outcome is None else report.outcome.value,
            code=report.code,
        )
        say(
            self._log,
            "agent_ask_ended",
            workspace=workspace.slug,
            role=role_id,
            outcome=None if report.outcome is None else report.outcome.value,
            code=report.code,
            findings=report.findings,
        )
        await self._tell(workspace, task, role_id, finished=finished)

    async def _failed(
        self, workspace: WorkspaceRow, tasks: AgentTasks, task: AgentTask, role_id: str, code: str
    ) -> None:
        say(self._log, "agent_ask_failed", workspace=workspace.slug, role=role_id, code=code)
        await tasks.end(task.task_id, TaskState.FAILED, self._clock(), code=code)
        await self._tell(workspace, task, role_id, finished=False)

    async def _role_of(self, workspace: WorkspaceRow, agent_id: UUID) -> str:
        view = await (await self._switches.agent_control()).view(workspace.workspace_id)
        return next((a.agent.role_id for a in view.agents if a.agent.agent_id == agent_id), "unknown")

    def _title(self, role_id: str) -> str:
        pack = self._library.get(role_id)
        return pack.title if pack is not None else "An agent"

    async def _tell(self, workspace: WorkspaceRow, task: AgentTask, role_id: str, *, finished: bool) -> None:
        """The phone alert, if one is set up: our own words only, never the task's."""
        del task  # its words never leave in an alert (SECURITY AU-2)
        if self._phone is None:
            return
        done = "finished a task" if finished else "could not finish a task"
        await self._phone(
            f"{self._title(role_id)} {done}",
            f"In {workspace.name}. Open Agent Zaaheen to read it.",
        )

    # ---- start and stop

    async def start(self) -> None:
        """At start: tasks left running are failed (interrupted); queued ones are picked up."""
        for workspace in self._workspaces() if self._workspaces is not None else ():
            try:
                tasks = await self._switches.agent_tasks(workspace.workspace_id)
                stopped = await tasks.interrupt(self._clock())
                queued = await tasks.queued_agents()
            except StoreError as exc:
                say(
                    self._log, "agent_ask_failed", workspace=workspace.slug, role="asked", code=exc.code.value
                )
                continue
            if stopped or queued:
                say(
                    self._log,
                    "agent_tasks_resumed",
                    workspace=workspace.slug,
                    count=stopped,
                    waiting=len(queued),
                )
            for agent_id in queued:
                self._wake(workspace, agent_id)

    async def close(self) -> None:
        """Stop every worker (a task cut off is marked interrupted at the next start)."""
        for worker in list(self._running.values()):
            worker.cancel()
        for worker in list(self._running.values()):
            with contextlib.suppress(asyncio.CancelledError):
                await worker

    # ---- reading

    async def answers(self, workspace: WorkspaceRow, agent_id: UUID) -> tuple[bool, list[AgentRun]]:
        """(working on a task now, its newest runs with their findings)."""
        runs = await self._switches.agent_runs(workspace.workspace_id, agent_id)
        return agent_id in self._running, runs

    async def tasks(self, workspace: WorkspaceRow, agent_id: UUID) -> list[TaskView]:
        """The agent's newest tasks, newest first, each with its run's findings once it has one."""
        tasks = await (await self._switches.agent_tasks(workspace.workspace_id)).of_agent(agent_id)
        ids = [t.run_id for t in tasks if t.run_id is not None]
        runs = {r.run_id: r for r in await self._switches.runs_by_id(workspace.workspace_id, ids)}
        return [TaskView(t, None if t.run_id is None else runs.get(t.run_id)) for t in tasks]

    async def latest(self, workspace: WorkspaceRow) -> dict[UUID, AgentTask]:
        """Each agent's newest task (the grid's idle / working / finished)."""
        return await (await self._switches.agent_tasks(workspace.workspace_id)).latest()

    async def unseen(self, workspaces: Sequence[WorkspaceRow]) -> list[Unseen]:
        """Every ended task not seen yet in ``workspaces``, newest first (the bell)."""
        found: list[Unseen] = []
        for workspace in workspaces:
            ended = await (await self._switches.agent_tasks(workspace.workspace_id)).unseen()
            if not ended:
                continue
            view = await (await self._switches.agent_control()).view(workspace.workspace_id)
            titles = {a.agent.agent_id: a.title for a in view.agents}
            found += [Unseen(workspace, titles.get(t.agent_id, "An agent"), t) for t in ended]
        return sorted(found, key=lambda u: u.task.finished_at or u.task.asked_at, reverse=True)

    async def seen(self, workspace: WorkspaceRow, task_ids: list[UUID] | None) -> int:
        """Mark ended tasks seen (``task_ids``, or all of the workspace's); how many."""
        return await (await self._switches.agent_tasks(workspace.workspace_id)).mark_seen(
            self._clock(), task_ids
        )

    async def wait(self) -> None:
        """Wait for every worker started so far (tests, and a calm shutdown)."""
        while self._running:
            await asyncio.gather(*self._running.values(), return_exceptions=True)


def ntfy_phone(
    topic: SecretStr,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    may_send: Callable[[], bool] | None = None,
) -> Phone:
    """One phone alert through the uptime alerts' ntfy topic (ADR-031); a failure is logged, never raised."""
    log = get_logger("agentzaaheen.ask")

    async def send(title: str, message: str) -> None:
        if may_send is not None and not may_send():
            say(log, "standby_send_held", kind="phone alert")
            return
        try:
            async with PushClient(topic, transport=transport) as pusher:
                await pusher.send(title, message)
        except SourceError as exc:  # NetError too: a refused topic or text, or a failed send
            say(log, "agent_task_alert_not_sent", code=exc.reason_code)

    return send
