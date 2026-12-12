"""Give an agent a task, and read its tasks (F20 3b-2b/3c; background tasks, Agents tab revamp 12 Dec 2026).

- ``POST /api/workspaces/{slug}/agents/{id}/ask``: keep a task for the agent
  (202 with its id). The agent works its tasks one at a time in the background,
  each as one run through the runner, so the switches, caps, door and gate
  decide what it may do. Giving a task widens nothing an agent may do, so it
  needs no passkey: an acting tool still only proposes. A refusal is a plain
  code: the run's own (``run.agent_off``, ...) or the ask's (``ask.busy``, ...).
- ``GET .../agents/{id}/tasks``: the agent's newest tasks (queued, running,
  finished, failed), each with what its run found.
- ``GET /api/workspaces/{slug}/agent-status``: each agent's newest task, for the
  grid's small status (idle / working / finished).
- ``GET /api/notifications``: ended tasks not seen yet, in every workspace the
  person has a role in (the bell); ``POST /api/workspaces/{slug}/tasks/seen``
  marks some, or all of that workspace's, as seen.
- ``GET .../agents/{id}/answers`` (F20 3c): whether it is working now and its
  newest runs (kept for older pages).

Every answer was written by a model from outside text: the page shows it as
plain text, its sources as plain text, and marks it untrusted. The task's words
are the person's own and are shown only to people with a role in its workspace.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.workspaces import InWorkspace, visible
from agentzaaheen.core.policy import Channel, Operation, authorize
from agentzaaheen.core.store import AgentRun, AgentTask, StoreError, WorkspaceRow

STARTED = "ask.started"
MAX_TASK = 2_000
PREVIEW = 120  # a task's words in the bell: the start only


@dataclass(frozen=True)
class Asked:
    """The verdict, and the kept task when it was kept."""

    verdict: str
    task_id: UUID | None = None


@dataclass(frozen=True)
class TaskView:
    """One task and, once its run exists, that run with its findings."""

    task: AgentTask
    run: AgentRun | None


@dataclass(frozen=True)
class Unseen:
    """A task that ended and was not seen yet: the bell's line."""

    workspace: WorkspaceRow
    agent_title: str
    task: AgentTask


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AskIn(_View):
    """The task, in the Chairman's words."""

    task: str = Field(min_length=1, max_length=MAX_TASK)


class AskOut(_View):
    """The task was kept; the agent works it in the background."""

    verdict: str
    task_id: UUID | None = None


class AnswerOut(_View):
    """One finding of a run, as the page shows it."""

    title: str
    body: str
    sources: tuple[str, ...]
    untrusted: bool


class RunAnswersOut(_View):
    """One run and its answers."""

    run_id: UUID
    started_at: datetime
    outcome: str
    code: str | None
    answers: tuple[AnswerOut, ...]


class AgentAnswersOut(_View):
    """Whether the agent is working now, and its newest runs."""

    working: bool
    runs: tuple[RunAnswersOut, ...]


TaskStateOut = Literal["queued", "running", "finished", "failed"]


class TaskOut(_View):
    """One task: its words, where it is, and once ended what its run found."""

    task_id: UUID
    task: str
    state: TaskStateOut
    asked_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    outcome: str | None
    code: str | None
    seen: bool
    answers: tuple[AnswerOut, ...]


class AgentTasksOut(_View):
    """An agent's newest tasks, newest first. ``connected``: tasks are kept here (a database)."""

    connected: bool
    tasks: tuple[TaskOut, ...]


class AgentStatusOut(_View):
    """One agent's newest task, for its card."""

    agent_id: UUID
    state: TaskStateOut
    finished_at: datetime | None
    seen: bool


class AgentStatusesOut(_View):
    """Each agent's newest task (an agent with none is idle and left out)."""

    agents: tuple[AgentStatusOut, ...]


class NotificationOut(_View):
    """An ended task not seen yet: "<agent> finished <task>", and where to read it."""

    workspace: str  # its address
    workspace_name: str
    agent_id: UUID
    agent_title: str
    task_id: UUID
    task: str  # its first words
    state: Literal["finished", "failed"]
    finished_at: datetime


class NotificationsOut(_View):
    """Every ended task not seen yet, newest first."""

    connected: bool
    items: tuple[NotificationOut, ...]


class SeenIn(_View):
    """Which ended tasks were seen: these, or (``None``) every one of the workspace."""

    task_ids: tuple[UUID, ...] | None = Field(default=None, max_length=50)


class SeenOut(_View):
    """How many were marked seen."""

    marked: int


class AgentAsk(Protocol):
    """What the routes need (``LaptopAsk`` in real use)."""

    async def ask(self, workspace: WorkspaceRow, agent_id: UUID, task: str, *, actor: str) -> Asked:
        """Keep one task for the agent; its verdict."""
        ...

    async def answers(self, workspace: WorkspaceRow, agent_id: UUID) -> tuple[bool, list[AgentRun]]:
        """(working now, its newest runs with their findings)."""
        ...

    async def tasks(self, workspace: WorkspaceRow, agent_id: UUID) -> list[TaskView]:
        """The agent's newest tasks, each with its run's findings."""
        ...

    async def latest(self, workspace: WorkspaceRow) -> dict[UUID, AgentTask]:
        """Each agent's newest task."""
        ...

    async def unseen(self, workspaces: Sequence[WorkspaceRow]) -> list[Unseen]:
        """Ended tasks not seen yet in ``workspaces``, newest first."""
        ...

    async def seen(self, workspace: WorkspaceRow, task_ids: list[UUID] | None) -> int:
        """Mark ended tasks seen; how many."""
        ...


def _answers(run: AgentRun | None) -> tuple[AnswerOut, ...]:
    if run is None:
        return ()
    return tuple(
        AnswerOut(
            title=f.title,
            body=f.body,
            sources=tuple(e.url for e in f.evidence if e.url is not None),
            untrusted=f.trust.value == "untrusted",
        )
        for f in run.findings
    )


def _run_out(run: AgentRun) -> RunAnswersOut:
    return RunAnswersOut(
        run_id=run.run_id,
        started_at=run.started_at,
        outcome=run.outcome,
        code=run.error_code,
        answers=_answers(run),
    )


def _task_out(view: TaskView) -> TaskOut:
    task = view.task
    return TaskOut(
        task_id=task.task_id,
        task=task.task,
        state=task.state.value,
        asked_at=task.asked_at,
        started_at=task.started_at,
        finished_at=task.finished_at,
        outcome=task.outcome,
        code=task.code,
        seen=task.seen_at is not None,
        answers=_answers(view.run),
    )


def _notification(found: Unseen) -> NotificationOut | None:
    task = found.task
    if task.finished_at is None or task.state.value not in {"finished", "failed"}:  # pragma: no cover
        return None  # unseen() lists only ended tasks
    words = task.task if len(task.task) <= PREVIEW else task.task[: PREVIEW - 1] + "…"
    return NotificationOut(
        workspace=found.workspace.slug,
        workspace_name=found.workspace.name,
        agent_id=task.agent_id,
        agent_title=found.agent_title,
        task_id=task.task_id,
        task=words,
        state="finished" if task.state.value == "finished" else "failed",
        finished_at=task.finished_at,
    )


def ask_routes(app: FastAPI, asking: AgentAsk | None, refuse_foreign: Callable[..., Any]) -> None:
    """The routes for giving agents tasks and reading them, behind the workspace door."""

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="ask.store_unavailable") from None

    @app.post(
        "/api/workspaces/{slug}/agents/{agent_id}/ask",
        status_code=202,
        dependencies=[Depends(refuse_foreign)],
    )
    async def ask_agent(workspace: InWorkspace, agent_id: UUID, asked: AskIn) -> AskOut:
        if asking is None:
            raise HTTPException(status_code=503, detail="ask.not_connected")
        principal = acting()
        if not authorize(
            principal.role, Operation.GIVE_TASK, Channel.DASHBOARD, step_up_at=None, now=datetime.now(UTC)
        ).allowed:  # a viewer only reads: giving a task spends from the cap
            raise HTTPException(status_code=403, detail="ask.not_allowed")
        actor = principal.actor
        kept = await stored(asking.ask(workspace, agent_id, asked.task, actor=actor))
        if kept.verdict != STARTED:
            raise HTTPException(status_code=409, detail=kept.verdict)
        return AskOut(verdict=kept.verdict, task_id=kept.task_id)

    @app.get("/api/workspaces/{slug}/agents/{agent_id}/answers")
    async def agent_answers(workspace: InWorkspace, agent_id: UUID) -> AgentAnswersOut:
        if asking is None:
            return AgentAnswersOut(working=False, runs=())
        working, runs = await stored(asking.answers(workspace, agent_id))
        return AgentAnswersOut(working=working, runs=tuple(_run_out(r) for r in runs))

    @app.get("/api/workspaces/{slug}/agents/{agent_id}/tasks")
    async def agent_tasks(workspace: InWorkspace, agent_id: UUID) -> AgentTasksOut:
        if asking is None:
            return AgentTasksOut(connected=False, tasks=())
        views = await stored(asking.tasks(workspace, agent_id))
        return AgentTasksOut(connected=True, tasks=tuple(_task_out(v) for v in views))

    @app.get("/api/workspaces/{slug}/agent-status")
    async def agent_status(workspace: InWorkspace) -> AgentStatusesOut:
        if asking is None:
            return AgentStatusesOut(agents=())
        latest = await stored(asking.latest(workspace))
        return AgentStatusesOut(
            agents=tuple(
                AgentStatusOut(
                    agent_id=agent_id,
                    state=task.state.value,
                    finished_at=task.finished_at,
                    seen=task.seen_at is not None,
                )
                for agent_id, task in latest.items()
            )
        )

    @app.get("/api/notifications")
    async def notifications(request: Request) -> NotificationsOut:
        if asking is None:
            return NotificationsOut(connected=False, items=())
        found = await stored(asking.unseen(visible(request)))
        items = (_notification(u) for u in found)
        return NotificationsOut(connected=True, items=tuple(i for i in items if i is not None))

    @app.post("/api/workspaces/{slug}/tasks/seen", dependencies=[Depends(refuse_foreign)])
    async def tasks_seen(workspace: InWorkspace, seen: SeenIn) -> SeenOut:
        if asking is None:
            raise HTTPException(status_code=503, detail="ask.not_connected")
        ids = None if seen.task_ids is None else list(seen.task_ids)
        marked = await stored(asking.seen(workspace, ids))
        return SeenOut(marked=marked)
