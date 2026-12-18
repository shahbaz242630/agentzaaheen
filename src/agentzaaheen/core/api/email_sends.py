"""Approve and send an email draft (ADR-SEC-002, ADR-045 slice E5): the drafts page's send routes.

Every route sits behind the workspace door (``/api/workspaces/{slug}/...``) and is
for the workspace's owners and admins only (``READ_EMAIL_DRAFT`` to see; the send
itself is judged again by ``core.policy.email_send``: an admin's or owner's
passkey, a severe draft the owner's alone).

- ``POST .../email-sends/read``: which mailboxes here can send (a live sender), and
  the newest sends with their state (sending, sent, failed, maybe) and plain words.
  References and codes only: the page joins them to the drafts it already shows.
- ``POST .../email-drafts/{id}/send/options``: if the draft may be sent now, Windows
  Hello options that sign exactly that reply
  (``step:email:{id}:{sha256(recipient, subject, body, thread)}``); if not, the reason
  in plain words, so nothing is signed for a reply that would be refused.
- ``POST .../email-drafts/{id}/send``: with the signed answer, every rule again and
  then at most one send. The answer always comes back as plain words (``says``):
  sent, refused (nothing sent) or maybe (the reader settles it).

No address and no word of a reply is in a log line here.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict

from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.email_send import SAYS, SendCode, SendOutcome, SendsPage, SendView
from agentzaaheen.core.store import StoreError


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SendOut(_View):
    """One send: which draft, its state and plain words. Never an address or a word of the reply."""

    action_id: UUID
    connector: str
    email_id: UUID
    state: str
    reached: str | None
    code: str | None
    says: str
    approved_at: datetime
    finished_at: datetime | None


class EmailSendsOut(_View):
    """Which mailboxes can send (a live sender), and the newest sends; empty for anyone but approvers."""

    may_read: bool
    senders: dict[str, bool] = {}
    sends: tuple[SendOut, ...] = ()
    # Which live senders may reply from shared mailboxes (ADR-SEC-002 amendment b).
    shared_senders: dict[str, bool] = {}


class SendOptionsOut(_View):
    """Either Windows Hello options for exactly this reply, or why it cannot be sent now."""

    ready: bool
    options: dict[str, Any] | None = None
    code: str | None = None
    says: str | None = None


class SignedSendIn(_View):
    """Windows Hello's signed answer for exactly this reply."""

    credential: dict[str, Any] | None = None


class SendResultOut(_View):
    """How an approval ended, in plain words, and the sends after it."""

    sent: bool
    code: str
    says: str
    reached: str | None
    sends: EmailSendsOut


class EmailSendPages(Protocol):
    """What the routes need (``core.policy.email_send.EmailSending`` in real use)."""

    async def page(self, workspace_id: UUID, principal: Principal) -> SendsPage:
        """Which mailboxes can send and the newest sends, for an approver (else nothing)."""
        ...

    async def options(self, workspace_id: UUID, action_id: UUID, principal: Principal) -> dict[str, object]:
        """Options to sign exactly this reply, or ``PasskeyError`` with the send code."""
        ...

    async def send(
        self,
        workspace_id: UUID,
        action_id: UUID,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> SendOutcome:
        """Approve and send exactly this draft once, after every rule again."""
        ...


def _out(view: SendView) -> SendOut:
    return SendOut(
        action_id=view.action_id,
        connector=view.connector,
        email_id=view.email_id,
        state=view.state,
        reached=view.reached,
        code=view.code,
        says=view.says,
        approved_at=view.approved_at,
        finished_at=view.finished_at,
    )


def _code_words(code: str) -> str:
    try:
        return SAYS[SendCode(code)]
    except ValueError:
        return "It cannot be sent right now."


def email_send_routes(app: FastAPI, sends: EmailSendPages | None, refuse_foreign: Callable[..., Any]) -> None:
    """The approve-and-send routes, every one behind the workspace door."""

    def ready() -> EmailSendPages:
        if sends is None:
            raise HTTPException(status_code=503, detail="email_send.not_available")
        return sends

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="email_send.store_unavailable") from None

    async def page(workspace_id: UUID, principal: Principal) -> EmailSendsOut:
        if sends is None:
            return EmailSendsOut(may_read=False)
        found = await stored(sends.page(workspace_id, principal))
        return EmailSendsOut(
            may_read=found.may_read,
            senders=dict(found.senders),
            sends=tuple(_out(v) for v in found.sends),
            shared_senders=dict(found.shared_senders),
        )

    @app.post("/api/workspaces/{slug}/email-sends/read", dependencies=[Depends(refuse_foreign)])
    async def read_sends(workspace: InWorkspace) -> EmailSendsOut:
        return await page(workspace.workspace_id, acting())

    @app.post(
        "/api/workspaces/{slug}/email-drafts/{action_id}/send/options", dependencies=[Depends(refuse_foreign)]
    )
    async def send_options(workspace: InWorkspace, action_id: UUID) -> SendOptionsOut:
        here = ready()
        try:
            found = await stored(here.options(workspace.workspace_id, action_id, acting()))
        except PasskeyError as exc:  # it would be refused: say why, sign nothing
            return SendOptionsOut(ready=False, code=exc.code, says=_code_words(exc.code))
        return SendOptionsOut(ready=True, options=dict(found))

    @app.post("/api/workspaces/{slug}/email-drafts/{action_id}/send", dependencies=[Depends(refuse_foreign)])
    async def send_draft(workspace: InWorkspace, action_id: UUID, signed: SignedSendIn) -> SendResultOut:
        here = ready()
        principal = acting()
        outcome = await stored(
            here.send(workspace.workspace_id, action_id, signed.credential, principal=principal)
        )
        return SendResultOut(
            sent=outcome.sent,
            code=outcome.code.value,
            says=outcome.says,
            reached=outcome.reached,
            sends=await page(workspace.workspace_id, principal),
        )


__all__ = ["EmailSendPages", "EmailSendsOut", "SendOptionsOut", "SendResultOut", "email_send_routes"]
