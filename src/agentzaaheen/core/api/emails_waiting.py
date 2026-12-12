"""How many emails wait for a person in a workspace, for Home's "Action required" (V1 review, item 2).

``GET /api/workspaces/{slug}/emails-waiting`` sits behind the workspace door and answers counts only:
how many emails wait for a person, and how many of those are severe (L4). Never a sender, a subject
or a body, so it is a GET anyone with a role in the workspace may read (like the drafts' count).

"Waits for a person" has one definition, kept in the store
(:data:`~agentzaaheen.core.store.email_report.WAITING_FOR_A_PERSON`, counted by
:meth:`~agentzaaheen.core.store.email_report.EmailReportRows.waiting_for_a_person`): an L3 (high) or
L4 (severe) email with no approved or sent reply that nobody marked "dealt with" or "not important".
Home counts those received in the last 7 days (:data:`HOME_WAITING_WINDOW`), every mailbox together.

Without an email store (sample data) there are no emails, so the counts are zero. When the store
cannot be read the answer is a 503 with ``emails_waiting.store_unavailable``: Home then says it could
not check, and never shows a made-up number.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Database, StoreError
from agentzaaheen.core.store.email_report import EmailReportRows

UNAVAILABLE = "emails_waiting.store_unavailable"
# Home counts the emails received in the last 7 days that still wait. Since the Email tab can mark an email
# "dealt with" or "not important" (migration 0059; repeats in one go), a person can clear what no longer
# needs them, so a week no longer fills up with old alerts. The Email tab's "Needs you" list uses the same
# window, so the two always agree.
HOME_WAITING_WINDOW = timedelta(days=7)


class EmailsWaitingOut(BaseModel):
    """The counts as Home shows them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    waiting: int = Field(ge=0)  # L3 and L4 emails with no approved or sent reply
    severe: int = Field(ge=0)  # of those, the L4 ones


class EmailsWaiting(Protocol):
    """Where the counts come from (:class:`EmailsWaitingDesk` in real use)."""

    async def count(self, workspace_id: UUID) -> EmailsWaitingOut:
        """The workspace's emails waiting for a person; raises ``StoreError`` when they cannot be read."""
        ...


class EmailsWaitingDesk:
    """One tenant's counts, read from its database (opened on first use)."""

    def __init__(
        self, database: Callable[[], Awaitable[Database]], tenant_id: UUID, *, clock: Callable[[], datetime]
    ) -> None:
        self._database = database
        self._tenant = tenant_id
        self._clock = clock

    async def count(self, workspace_id: UUID) -> EmailsWaitingOut:
        """The workspace's emails waiting for a person, received in the last 7 days (HOME_WAITING_WINDOW)."""
        scope = (await self._database()).scoped(self._tenant, workspace_id)
        rows, since = EmailReportRows(scope), self._clock() - HOME_WAITING_WINDOW
        waiting = await rows.waiting_for_a_person(since=since)
        return EmailsWaitingOut(
            waiting=waiting, severe=await rows.severe_waiting(since=since) if waiting else 0
        )


def emails_waiting_routes(app: FastAPI, waiting: EmailsWaiting | None) -> None:
    """The one count route, behind the workspace door."""
    log = get_logger("agentzaaheen.api")

    @app.get("/api/workspaces/{slug}/emails-waiting")
    async def emails_waiting(workspace: InWorkspace) -> EmailsWaitingOut:
        if waiting is None:  # no email store (sample data): there are no emails to wait
            return EmailsWaitingOut(waiting=0, severe=0)
        try:
            return await waiting.count(workspace.workspace_id)
        except StoreError as exc:
            say(log, "emails_waiting_not_read", workspace=workspace.slug, code=exc.code.value)
            raise HTTPException(status_code=503, detail=UNAVAILABLE) from None


__all__ = [
    "HOME_WAITING_WINDOW",
    "UNAVAILABLE",
    "EmailsWaiting",
    "EmailsWaitingDesk",
    "EmailsWaitingOut",
    "emails_waiting_routes",
]
