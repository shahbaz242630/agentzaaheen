"""Another look by the private model at emails it never classified, on the dashboard (re-triage, 0056).

Both routes sit behind the workspace door (``/api/workspaces/{slug}/...``) and name the person
acting, so both are POSTs:

- ``.../email-retriage/read``: how many emails the model never classified (failed, or sorted by
  rules only) and how many wait for another look, for a member or above (a viewer gets
  ``may_read: false`` and zeros), and whether this person may ask;
- ``.../email-retriage``: ask (an admin's). It marks up to 100 of them, newest first, and answers
  how many with the counts after; a refusal is a 409 with its code.

The look itself is the mailbox reader's, a few emails after each poll. Nothing here reads, drafts or
sends an email.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict

from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.email_retriage import RetriageAsk, RetriageVerdict, RetriageView
from agentzaaheen.core.store import StoreError


class RetriageOut(BaseModel):
    """The counts as the page shows them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    may_read: bool
    may_ask: bool
    unread: int
    asked: int
    marked: int = 0  # how many this ask marked (0 on a read)


class EmailRetriageApi(Protocol):
    """The asks' rules (``policy.RetriageControl`` in real use)."""

    async def view(self, workspace_id: UUID, principal: Principal) -> RetriageView:
        """The counts, if this person may see them."""
        ...

    async def ask(self, workspace_id: UUID, principal: Principal) -> RetriageAsk:
        """Mark the emails for another look, if this person may."""
        ...


def _out(view: RetriageView, marked: int = 0) -> RetriageOut:
    return RetriageOut(
        may_read=view.may_read, may_ask=view.may_ask, unread=view.unread, asked=view.asked, marked=marked
    )


def email_retriage_routes(
    app: FastAPI, retriage: EmailRetriageApi | None, refuse_foreign: Callable[..., Any]
) -> None:
    """The re-triage routes, both behind the workspace door."""

    def ready() -> EmailRetriageApi:
        if retriage is None:
            raise HTTPException(status_code=503, detail="email_retriage.read_only")
        return retriage

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="email_retriage.store_unavailable") from None

    @app.post("/api/workspaces/{slug}/email-retriage/read", dependencies=[Depends(refuse_foreign)])
    async def read_email_retriage(workspace: InWorkspace) -> RetriageOut:
        return _out(await stored(ready().view(workspace.workspace_id, acting())))

    @app.post("/api/workspaces/{slug}/email-retriage", dependencies=[Depends(refuse_foreign)])
    async def ask_email_retriage(workspace: InWorkspace) -> RetriageOut:
        asked = await stored(ready().ask(workspace.workspace_id, acting()))
        if asked.verdict is RetriageVerdict.NOT_ALLOWED:
            raise HTTPException(status_code=409, detail=asked.verdict.value)
        return _out(asked.view, asked.marked)


__all__ = ["EmailRetriageApi", "RetriageOut", "email_retriage_routes"]
