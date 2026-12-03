"""The message board on the page: a project's channels, read only (ADR-038, F14 slices 1 and 2a).

``GET /api/workspaces/{slug}/board`` lists the newest messages of every
channel, newest first: the Board sees every channel (ADR-038). Each says its
channel, its thread, whether that thread is closed to agents, and whether it
may come from customer work. Agents write them through the runner (after the leak check);
nothing on the page writes. Every message was written by an agent or the
Chairman: the page shows it as plain text, never as markup.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict

from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.store import CHAIRMAN, BoardMessage, StoreError

SHOWN = 50  # newest messages on the page


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class BoardMessageOut(_View):
    """One message on the page."""

    id: UUID
    author: Literal["agent", "chairman"]
    role: str | None
    kind: str
    body: str
    posted_at: datetime
    channel: str
    thread_id: UUID
    answers: bool  # it answers a thread rather than starting one
    thread_closed: bool
    customer_side: bool


class BoardOut(_View):
    """A project's channels, newest first."""

    messages: tuple[BoardMessageOut, ...]


class WorkspaceBoard(Protocol):
    """What the page needs (``tools.dashboard_switches.LaptopBoard`` in real use)."""

    async def newest(self, workspace_id: UUID, *, limit: int = SHOWN) -> list[BoardMessage]:
        """The channel's newest messages, newest first."""
        ...


def _out(message: BoardMessage) -> BoardMessageOut:
    return BoardMessageOut(
        id=message.id,
        author="chairman" if message.author == CHAIRMAN else "agent",
        role=message.role,
        kind=message.kind.value,
        body=message.body,
        posted_at=message.posted_at,
        channel=message.channel.value,
        thread_id=message.thread,
        answers=message.is_answer,
        thread_closed=bool(message.thread_closed),
        customer_side=message.customer_side,
    )


def board_routes(app: FastAPI, board: WorkspaceBoard | None) -> None:
    """The message board's route, behind the workspace door."""

    @app.get("/api/workspaces/{slug}/board")
    async def read_board(workspace: InWorkspace) -> BoardOut:
        if board is None:
            return BoardOut(messages=())
        try:
            found = await board.newest(workspace.workspace_id, limit=SHOWN)
        except StoreError:
            raise HTTPException(status_code=503, detail="board.store_unavailable") from None
        return BoardOut(messages=tuple(_out(m) for m in found))
