"""A conversation per project (F19 slice 3; Chairman, 27 Oct 2026).

Opening a project's chat reads back the conversation going on there, so
switching Zaaheen ↔ Sandoq Kin keeps both. New chat ends it (the record
stays) and the next question starts a new one. The workspace comes from the
address, as for the questions themselves; the Board's chat has its own
conversation. Signing in or out ends every conversation (``tools.dashboard``).

The words go back only to our own signed-in page: these routes sit behind the
sign-in gate like every other, and a log line names the chat, never the words.
A conversation that cannot be read back (the database is down, or a turn will
not open) is refused with a code, never shown half-read.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from fastapi import Depends, FastAPI, HTTPException

from agentzaaheen.core.api.views import ChatEnded, ChatThreadOut, ChatTurnOut
from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.policy import Conversation
from agentzaaheen.core.sdk import SourceError, get_logger, say
from agentzaaheen.core.store import StoreError, WorkspaceRow

NEW_CHAT = "new_chat"


class ChatThreads(Protocol):
    """Reading back and ending conversations (``policy.ChatControl`` in real use)."""

    async def going_on(self, workspace: WorkspaceRow | None) -> Conversation | None:
        """The conversation the next question would join, opened; ``None`` if it would start one."""
        ...

    async def end(self, workspace: WorkspaceRow | None, why: str) -> int:
        """End the conversation going on (``why`` is ``new_chat``); how many ended."""
        ...


def _thread(conversation: Conversation | None) -> ChatThreadOut:
    if conversation is None:
        return ChatThreadOut(kept=True)
    turns = tuple(
        ChatTurnOut(
            question=t.question, answer=t.answer, model_id=t.model_id, from_sample=t.from_sample, at=t.at
        )
        for t in conversation.turns
    )
    return ChatThreadOut(kept=True, turns=turns)


def chat_thread_routes(app: FastAPI, threads: ChatThreads | None, refuse_foreign: Callable[..., Any]) -> None:
    """Read back a chat's conversation, and New chat; for the Board and for each workspace."""
    log = get_logger("agentzaaheen.api")

    async def read(workspace: WorkspaceRow | None) -> ChatThreadOut:
        if threads is None:
            return ChatThreadOut(kept=False)
        name = "board" if workspace is None else workspace.slug
        try:
            return _thread(await threads.going_on(workspace))
        except StoreError as exc:
            say(log, "chat_thread_failed", workspace=name, code=exc.code.value)
            raise HTTPException(status_code=503, detail="chat.store_unavailable") from None
        except SourceError as exc:  # a turn that will not open: altered, moved, or no master key
            say(log, "chat_thread_failed", workspace=name, code=str(exc.detail_code or exc.code))
            raise HTTPException(status_code=503, detail="chat.record_unreadable") from None

    async def new(workspace: WorkspaceRow | None) -> ChatEnded:
        if threads is None:
            return ChatEnded(ended=False)  # nothing is kept, so the page simply clears
        try:
            return ChatEnded(ended=await threads.end(workspace, NEW_CHAT) > 0)
        except StoreError as exc:
            name = "board" if workspace is None else workspace.slug
            say(log, "chat_thread_failed", workspace=name, code=exc.code.value)
            raise HTTPException(status_code=503, detail="chat.store_unavailable") from None

    @app.get("/api/chat/conversation")
    async def the_boards_conversation() -> ChatThreadOut:
        return await read(None)

    @app.get("/api/workspaces/{slug}/chat/conversation")
    async def a_workspaces_conversation(workspace: InWorkspace) -> ChatThreadOut:
        return await read(workspace)

    @app.post("/api/chat/new", dependencies=[Depends(refuse_foreign)])
    async def new_board_chat() -> ChatEnded:
        return await new(None)

    @app.post("/api/workspaces/{slug}/chat/new", dependencies=[Depends(refuse_foreign)])
    async def new_workspace_chat(workspace: InWorkspace) -> ChatEnded:
        return await new(workspace)
