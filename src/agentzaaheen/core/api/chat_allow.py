"""The chat's Deny / Allow once / Always allow, and Customize → Access's list (ADR-SEC-019).

Every route names the person acting, so every one is a POST from our own page:

- ``/api/chat/asks/{ask_id}``: the person's answer to one question the chat
  asked (``deny``, ``once`` or ``always``, with Windows Hello's signed answer
  where one is needed). Only the person who was asked may answer, once, within
  10 minutes. The model's words never reach this route. A refusal is a 409 with
  its code (``chat_allow.needs_passkey`` asks the page to sign);
- ``/api/chat/asks/{ask_id}/options``: Windows Hello options for exactly that
  answer;
- ``/api/chat-allow/grants/read``: the standing "Always allow" grants in the
  chats this person can see;
- ``/api/chat-allow/grants/revoke``: revoke one at once (a member's brake). The
  chat is named by its project's address (``null``: the Board's) and found
  through the server's own list, only among the projects this person sees.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.views import ChatOpenOut
from agentzaaheen.core.api.workspaces import SLUG, visible
from agentzaaheen.core.llm_gateway import ToolCall
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.chat_allow import AllowVerdict, Answer, Answered, GrantView, Outcome
from agentzaaheen.core.policy.chat_setup import split_target
from agentzaaheen.core.store import StoreError, WorkspaceRow

_OK = frozenset(
    {AllowVerdict.DENIED, AllowVerdict.ALLOWED_ONCE, AllowVerdict.ALWAYS_ALLOWED, AllowVerdict.FAILED}
)


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AnswerIn(_View):
    """One of the three buttons, with Windows Hello's signed answer when it needs one."""

    answer: Literal["deny", "once", "always"]
    credential: dict[str, Any] | None = None


class OptionsIn(_View):
    """Which answer to sign."""

    answer: Literal["once", "always"]


class OptionsOut(_View):
    """WebAuthn options for signing exactly one answer (empty: none is needed)."""

    options: dict[str, Any]


class AnsweredOut(_View):
    """How the answer ended, and the action's own sentence when it ran."""

    verdict: str
    result: str | None = None


class GrantOut(_View):
    """One standing grant as Customize → Access lists it."""

    grant_id: UUID
    chat: str | None  # the project's address; None: the Board's chat
    kind: str
    says: str
    granted_by: str
    granted_at: datetime
    expires_at: datetime
    mine: bool
    may_revoke: bool


class GrantsOut(_View):
    """Every live grant this person can see."""

    grants: tuple[GrantOut, ...]


class RevokeIn(_View):
    """Which grant, in which chat (the project's address; None: the Board's)."""

    grant_id: UUID
    chat: str | None = Field(default=None, pattern=SLUG, max_length=64)


class RevokedOut(_View):
    """How the revoke ended."""

    verdict: str


class ChatAllowApi(Protocol):
    """The chat's asking (``policy.ChatAllowControl`` in real use)."""

    async def wanted(
        self, principal: Principal, workspace: WorkspaceRow | None, wants: Sequence[ToolCall]
    ) -> list[Outcome]:
        """Ask about each wanted action, or run it under a standing grant."""
        ...

    async def options(self, ask_id: UUID, answer: Answer, principal: Principal) -> dict[str, object]:
        """Windows Hello options for exactly this answer."""
        ...

    async def answer(
        self, ask_id: UUID, answer: Answer, credential: dict[str, object] | None, *, principal: Principal
    ) -> Answered:
        """The person's own answer to one ask."""
        ...

    async def grants(self, principal: Principal, workspaces: Sequence[WorkspaceRow]) -> list[GrantView]:
        """The live grants in the chats this person can see."""
        ...

    async def revoke(
        self, principal: Principal, workspace: WorkspaceRow | None, grant_id: UUID
    ) -> AllowVerdict:
        """Revoke one live grant."""
        ...


def _grant_out(view: GrantView, principal: Principal) -> GrantOut:
    grant = view.grant
    return GrantOut(
        grant_id=grant.grant_id,
        chat=None if view.place.board else view.place.name,
        kind=grant.kind,
        says=view.says,
        granted_by=grant.person,
        granted_at=grant.granted_at,
        expires_at=grant.expires_at,
        mine=grant.person == principal.actor,
        may_revoke=view.may_revoke,
    )


def open_card(outcome: Outcome) -> ChatOpenOut:
    """A link kind's card (ADR-SEC-021): the Connect screen for ``<project>/<connector>``, nothing secret."""
    project, connector = split_target(outcome.link or "")
    return ChatOpenOut(
        kind=outcome.kind, says=outcome.says, screen="connect", project=project, connector=connector
    )


def chat_allow_routes(app: FastAPI, allow: ChatAllowApi | None, refuse_foreign: Callable[..., Any]) -> None:
    """The chat's answer routes and the grants list, each from our own page only."""

    def ready() -> ChatAllowApi:
        if allow is None:
            raise HTTPException(status_code=503, detail="chat_allow.read_only")
        return allow

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="chat_allow.store_unavailable") from None

    @app.post("/api/chat/asks/{ask_id}/options", dependencies=[Depends(refuse_foreign)])
    async def chat_ask_options(ask_id: UUID, wanted: OptionsIn) -> OptionsOut:
        options = await stored(ready().options(ask_id, Answer(wanted.answer), acting()))
        return OptionsOut(options=options)

    @app.post("/api/chat/asks/{ask_id}", dependencies=[Depends(refuse_foreign)])
    async def answer_chat_ask(ask_id: UUID, given: AnswerIn) -> AnsweredOut:
        answered = await stored(
            ready().answer(ask_id, Answer(given.answer), given.credential, principal=acting())
        )
        if answered.verdict not in _OK:
            raise HTTPException(status_code=409, detail=answered.verdict.value)
        return AnsweredOut(verdict=answered.verdict.value, result=answered.result)

    @app.post("/api/chat-allow/grants/read", dependencies=[Depends(refuse_foreign)])
    async def read_chat_allow_grants(request: Request) -> GrantsOut:
        principal = acting()
        views = await stored(ready().grants(principal, visible(request)))
        return GrantsOut(grants=tuple(_grant_out(v, principal) for v in views))

    @app.post("/api/chat-allow/grants/revoke", dependencies=[Depends(refuse_foreign)])
    async def revoke_chat_allow_grant(request: Request, wanted: RevokeIn) -> RevokedOut:
        workspace = None
        if wanted.chat is not None:
            workspace = next((w for w in visible(request) if w.slug == wanted.chat), None)
            if workspace is None:
                raise HTTPException(status_code=404, detail="workspace.not_found")
        verdict = await stored(ready().revoke(acting(), workspace, wanted.grant_id))
        if verdict is not AllowVerdict.REVOKED:
            raise HTTPException(status_code=409, detail=verdict.value)
        return RevokedOut(verdict=verdict.value)


__all__ = [
    "AnswerIn",
    "AnsweredOut",
    "ChatAllowApi",
    "GrantOut",
    "GrantsOut",
    "OptionsIn",
    "RevokeIn",
    "chat_allow_routes",
    "open_card",
]
