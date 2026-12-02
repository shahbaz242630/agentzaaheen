"""Ask an agent to work a task (F20 slice 3b-2b): ``POST /api/workspaces/{slug}/agents/{id}/ask``.

Behind the workspace door and only from our own page. It starts one run in the
background (202) and says so; the run itself goes through the runner, so the
switches, caps, door and gate decide what it may do. Asking widens nothing an
agent may do, so it needs no passkey: an acting tool still only proposes.
A refusal is a plain code: the run's own (``run.agent_off``, ...) or the ask's
(``ask.busy``, ``ask.no_model``, ...).

``GET .../agents/{id}/answers`` (F20 3c): whether the agent is working a task
now, and its newest runs, each with what it found. Every answer was written by
a model from outside text: the page shows it as plain text, its sources as
plain links, and marks it untrusted.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.store import AgentRun, StoreError, WorkspaceRow

STARTED = "ask.started"
MAX_TASK = 2_000


class AskIn(BaseModel):
    """The task, in the Chairman's words."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task: str = Field(min_length=1, max_length=MAX_TASK)


class AskOut(BaseModel):
    """The run started."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: str


class AnswerOut(BaseModel):
    """One finding of a run, as the page shows it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str
    body: str
    sources: tuple[str, ...]
    untrusted: bool


class RunAnswersOut(BaseModel):
    """One run and its answers."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: UUID
    started_at: datetime
    outcome: str
    code: str | None
    answers: tuple[AnswerOut, ...]


class AgentAnswersOut(BaseModel):
    """Whether the agent is working now, and its newest runs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    working: bool
    runs: tuple[RunAnswersOut, ...]


class AgentAsk(Protocol):
    """What the routes need (``LaptopAsk`` in real use)."""

    async def ask(self, workspace: WorkspaceRow, agent_id: UUID, task: str) -> str:
        """Start one run; its verdict code."""
        ...

    async def answers(self, workspace: WorkspaceRow, agent_id: UUID) -> tuple[bool, list[AgentRun]]:
        """(working now, its newest runs with their findings)."""
        ...


def _run_out(run: AgentRun) -> RunAnswersOut:
    return RunAnswersOut(
        run_id=run.run_id,
        started_at=run.started_at,
        outcome=run.outcome,
        code=run.error_code,
        answers=tuple(
            AnswerOut(
                title=f.title,
                body=f.body,
                sources=tuple(e.url for e in f.evidence if e.url is not None),
                untrusted=f.trust.value == "untrusted",
            )
            for f in run.findings
        ),
    )


def ask_routes(app: FastAPI, asking: AgentAsk | None, refuse_foreign: Callable[..., Any]) -> None:
    """The ask route, behind the workspace door."""

    @app.post(
        "/api/workspaces/{slug}/agents/{agent_id}/ask",
        status_code=202,
        dependencies=[Depends(refuse_foreign)],
    )
    async def ask_agent(workspace: InWorkspace, agent_id: UUID, asked: AskIn) -> AskOut:
        if asking is None:
            raise HTTPException(status_code=503, detail="ask.not_connected")
        try:
            verdict = await asking.ask(workspace, agent_id, asked.task)
        except StoreError:
            raise HTTPException(status_code=503, detail="ask.store_unavailable") from None
        if verdict != STARTED:
            raise HTTPException(status_code=409, detail=verdict)
        return AskOut(verdict=verdict)

    @app.get("/api/workspaces/{slug}/agents/{agent_id}/answers")
    async def agent_answers(workspace: InWorkspace, agent_id: UUID) -> AgentAnswersOut:
        if asking is None:
            return AgentAnswersOut(working=False, runs=())
        try:
            working, runs = await asking.answers(workspace, agent_id)
        except StoreError:
            raise HTTPException(status_code=503, detail="ask.store_unavailable") from None
        return AgentAnswersOut(working=working, runs=tuple(_run_out(r) for r in runs))
