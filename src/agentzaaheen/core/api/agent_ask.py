"""Ask an agent to work a task (F20 slice 3b-2b): ``POST /api/workspaces/{slug}/agents/{id}/ask``.

Behind the workspace door and only from our own page. It starts one run in the
background (202) and says so; the run itself goes through the runner, so the
switches, caps, door and gate decide what it may do. Asking widens nothing an
agent may do, so it needs no passkey: an acting tool still only proposes.
A refusal is a plain code: the run's own (``run.agent_off``, ...) or the ask's
(``ask.busy``, ``ask.no_model``, ...).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.store import StoreError, WorkspaceRow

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


class AgentAsk(Protocol):
    """What the route needs (``LaptopAsk`` in real use)."""

    async def ask(self, workspace: WorkspaceRow, agent_id: UUID, task: str) -> str:
        """Start one run; its verdict code."""
        ...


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
