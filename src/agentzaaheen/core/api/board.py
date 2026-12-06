"""The message board on the page: a project's channels, and the Chairman's own messages (ADR-038, F14).

``GET /api/workspaces/{slug}/board`` lists the newest messages of every
channel, newest first: the Board sees every channel (ADR-038). Each says its
channel, its thread, whether that thread is closed to agents, and whether it
may come from customer work.

``POST /api/workspaces/{slug}/board`` (slice 2b) keeps the Chairman's own
message, only from our own page: in a channel, or answering a conversation
(which stays in its channel and reopens for agents). It passes the leak check
first: 422 ``board.held_back`` when it holds anything private. Agents write
theirs only through the runner (after the leak check). Every message was
written by an agent or the Chairman: the page shows it as plain text, never
as markup.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.store import (
    MAX_MESSAGE_CHARS,
    SECRETARY,
    BoardChannel,
    BoardKind,
    BoardMessage,
    StoreError,
    by_person,
)

SHOWN = 50  # newest messages on the page


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class BoardMessageOut(_View):
    """One message on the page."""

    id: UUID
    author: Literal["agent", "chairman", "secretary"]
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


class PostIn(_View):
    """The Chairman's message: where it goes (or what it answers), what kind, and the words."""

    channel: BoardChannel = BoardChannel.PROJECT
    kind: BoardKind = BoardKind.DISCUSSION
    body: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    reply_to: UUID | None = None


class PostOut(_View):
    """The message as kept."""

    message: BoardMessageOut


class WorkspaceBoard(Protocol):
    """What the page needs (``tools.dashboard_switches.LaptopBoard`` in real use)."""

    async def newest(self, workspace_id: UUID, *, limit: int = SHOWN) -> list[BoardMessage]:
        """The channel's newest messages, newest first."""
        ...

    async def post(self, workspace_id: UUID, posted: PostIn) -> tuple[str, BoardMessage | None]:
        """Keep the Chairman's message: its verdict code, and the message when kept."""
        ...


def _author(author: str) -> Literal["agent", "chairman", "secretary"]:
    """How the page names a message's author.

    A person, by ``user:<uuid>`` or the old ``user:chairman``, shows as the owner ("You") until the
    Members page names each person (ADR-042 slice 4).
    """
    if by_person(author):
        return "chairman"
    return "secretary" if author == SECRETARY else "agent"


def _out(message: BoardMessage) -> BoardMessageOut:
    return BoardMessageOut(
        id=message.id,
        author=_author(message.author),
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


POSTED = "board.posted"
_REFUSED = {"board.held_back": 422, "board.no_such_message": 404, "board.not_allowed": 403}


def board_routes(app: FastAPI, board: WorkspaceBoard | None, refuse_foreign: Callable[..., Any]) -> None:
    """The message board's routes, behind the workspace door."""

    @app.get("/api/workspaces/{slug}/board")
    async def read_board(workspace: InWorkspace) -> BoardOut:
        if board is None:
            return BoardOut(messages=())
        try:
            found = await board.newest(workspace.workspace_id, limit=SHOWN)
        except StoreError:
            raise HTTPException(status_code=503, detail="board.store_unavailable") from None
        return BoardOut(messages=tuple(_out(m) for m in found))

    @app.post("/api/workspaces/{slug}/board", status_code=201, dependencies=[Depends(refuse_foreign)])
    async def post_to_board(workspace: InWorkspace, posted: PostIn) -> PostOut:
        if board is None:
            raise HTTPException(status_code=503, detail="board.not_connected")
        if not posted.body.strip():
            raise HTTPException(status_code=422, detail="board.empty")
        try:
            verdict, kept = await board.post(workspace.workspace_id, posted)
        except StoreError:
            raise HTTPException(status_code=503, detail="board.store_unavailable") from None
        if verdict != POSTED or kept is None:
            raise HTTPException(status_code=_REFUSED.get(verdict, 409), detail=verdict)
        return PostOut(message=_out(kept))
