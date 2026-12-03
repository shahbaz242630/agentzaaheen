"""The message board on the page: a project's channel, read only (ADR-038, F14 slice 1).

``GET /api/workspaces/{slug}/board`` lists the channel's newest messages,
newest first. Agents write them through the runner (after the leak check);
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


class BoardOut(_View):
    """A project's channel, newest first."""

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
