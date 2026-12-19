"""The Email tab's shared mailboxes of an Outlook connection (ADR-SEC-020).

Every route sits behind the workspace door and names the person acting, so every one is a POST:

- ``.../emails/shared/read``: each Outlook connection here that can read shared mailboxes, whether its owner
  chose "Also read shared mailboxes" when connecting, and the shared mailboxes listed on it with when each was
  last checked or, in plain words, what went wrong, and each one's display name when Microsoft gave it
  (migration 0070; cleaned, shown as plain text, never logged). For the people who may read the emails
  (owners and admins); anyone else gets ``may_read: false`` and nothing else.
- ``.../emails/shared/options``: Windows Hello options to sign exactly one add or remove.
- ``.../emails/shared/add`` and ``.../emails/shared/remove``: the owner's change, which answers
  ``email_shared.needs_passkey`` (409) until Windows Hello signed exactly it. Every other answer comes back
  as a result with its plain words and the section afresh (a refusal is an answer to show, not an error),
  except ``email_shared.not_allowed`` (403).

The shared addresses are the team's own (never customer data); they are never logged.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.email_shared import SharedOutcome, SharedPage, SharedVerdict
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.sdk.email import MAX_NAME_CHARS
from agentzaaheen.core.store import StoreError

MAX_ADDRESS = 320
READ_OK = "email.read_ok"
# How a shared mailbox's last read went, in plain words for a non-technical owner (our own codes only).
PROBLEMS: dict[str, str] = {
    "net.auth": "Microsoft refused to open it: the signed-in account may have lost Full Access to it in "
    "Exchange.",
    "net.client_error": "Microsoft could not find it, or the signed-in account has no Full Access to it.",
    "net.rate_limited": "Microsoft asked us to slow down; it is tried again in a few minutes.",
}
OTHER_PROBLEM = "The last check did not work; it is tried again in a few minutes."


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SharedMailboxOut(_View):
    """One listed shared mailbox: the team's own address, and how its last check went."""

    address: str = Field(max_length=MAX_ADDRESS)
    display_name: str | None = Field(default=None, max_length=MAX_NAME_CHARS)  # None: the address alone
    added_at: datetime
    last_checked_at: datetime | None  # None: not checked yet
    problem: str | None  # plain words; None when the last check was fine (or none yet)


class SharedConnectionOut(_View):
    """One Outlook connection: its mailbox, whether it chose to read shared ones, and their list."""

    connector: str
    address: str | None
    opted_in: bool
    live: bool
    mailboxes: tuple[SharedMailboxOut, ...] = ()
    # Replies can go from these shared mailboxes (ADR-SEC-002 amendment b): its sender is live and was added
    # with "Also reply from shared mailboxes".
    replies: bool = False


class SharedPageOut(_View):
    """The Email tab's shared-mailbox section."""

    may_read: bool
    may_change: bool  # the owner: add and remove, with their passkey
    limit: int
    connections: tuple[SharedConnectionOut, ...] = ()


class SharedChangeIn(_View):
    """One shared mailbox to add or remove on one connection, signed once Windows Hello asked for it."""

    connector: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$", max_length=64)
    address: str = Field(min_length=3, max_length=MAX_ADDRESS)
    credential: dict[str, Any] | None = None


class SharedOptionsIn(_View):
    """Which change Windows Hello is to sign."""

    connector: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$", max_length=64)
    address: str = Field(min_length=3, max_length=MAX_ADDRESS)
    change: Literal["add", "remove"]


class StepUpOptionsOut(_View):
    """WebAuthn options for signing exactly one change."""

    options: dict[str, Any]


class SharedResultOut(_View):
    """How a change ended: its code, its plain words, and the section afresh."""

    done: bool
    code: str
    says: str
    page: SharedPageOut


class SharedMailboxesApi(Protocol):
    """The shared-mailbox lists (``policy.email_shared.SharedMailboxes`` with its connectors, in real use)."""

    async def page(self, workspace_id: UUID, principal: Principal) -> SharedPage:
        """The section, if this person may read it."""
        ...

    async def options(
        self,
        workspace_id: UUID,
        connector: str,
        address: str,
        change: Literal["add", "remove"],
        principal: Principal,
    ) -> dict[str, object]:
        """Windows Hello options for exactly this change (``PasskeyError`` when it may not be made)."""
        ...

    async def add(
        self,
        workspace_id: UUID,
        connector: str,
        address: str,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> SharedOutcome:
        """Add one shared mailbox, if allowed and proven."""
        ...

    async def remove(
        self,
        workspace_id: UUID,
        connector: str,
        address: str,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> SharedOutcome:
        """Remove one shared mailbox, if allowed."""
        ...


def problem_words(code: str | None) -> str | None:
    """A shared mailbox's last read code in plain words; ``None`` when it was fine or not read yet."""
    if code is None or code == READ_OK:
        return None
    return PROBLEMS.get(code, OTHER_PROBLEM)


def page_out(page: SharedPage) -> SharedPageOut:
    """The section as the page reads it."""
    return SharedPageOut(
        may_read=page.may_read,
        may_change=page.may_change,
        limit=page.limit,
        connections=tuple(
            SharedConnectionOut(
                connector=c.connector,
                address=c.address,
                opted_in=c.opted_in,
                live=c.live,
                replies=c.replies,
                mailboxes=tuple(
                    SharedMailboxOut(
                        address=m.address,
                        display_name=m.display_name,
                        added_at=m.added_at,
                        last_checked_at=m.last_poll_at,
                        problem=problem_words(m.last_poll_code),
                    )
                    for m in c.mailboxes
                ),
            )
            for c in page.connections
        ),
    )


def email_shared_routes(
    app: FastAPI, shared: SharedMailboxesApi | None, refuse_foreign: Callable[..., Any]
) -> None:
    """The shared-mailbox routes, every one behind the workspace door."""
    log = get_logger("agentzaaheen.api")

    def ready() -> SharedMailboxesApi:
        if shared is None:
            raise HTTPException(status_code=503, detail="email_shared.read_only")
        return shared

    async def stored[T](call: Awaitable[T], workspace: str) -> T:
        try:
            return await call
        except StoreError as exc:
            say(log, "email_needs_you_not_read", workspace=workspace, code=exc.code.value)
            raise HTTPException(status_code=503, detail="email_shared.store_unavailable") from None
        except PasskeyError as exc:  # a code only (``email_shared.*`` or ``passkey.*``)
            raise HTTPException(status_code=409, detail=exc.code) from None

    async def answered(outcome: SharedOutcome, workspace_id: UUID, slug: str) -> SharedResultOut:
        if outcome.verdict is SharedVerdict.NEEDS_PASSKEY:
            raise HTTPException(status_code=409, detail=outcome.verdict.value)
        if outcome.verdict is SharedVerdict.NOT_ALLOWED:
            raise HTTPException(status_code=403, detail=outcome.verdict.value)
        page = await stored(ready().page(workspace_id, acting()), slug)
        return SharedResultOut(done=outcome.done, code=outcome.verdict.value, says=outcome.says,
                               page=page_out(page))  # fmt: skip

    @app.post("/api/workspaces/{slug}/emails/shared/read", dependencies=[Depends(refuse_foreign)])
    async def read_shared(workspace: InWorkspace) -> SharedPageOut:
        return page_out(await stored(ready().page(workspace.workspace_id, acting()), workspace.slug))

    @app.post("/api/workspaces/{slug}/emails/shared/options", dependencies=[Depends(refuse_foreign)])
    async def shared_options(workspace: InWorkspace, asked: SharedOptionsIn) -> StepUpOptionsOut:
        found = await stored(
            ready().options(workspace.workspace_id, asked.connector, asked.address, asked.change, acting()),
            workspace.slug,
        )
        return StepUpOptionsOut(options=dict(found))

    @app.post("/api/workspaces/{slug}/emails/shared/add", dependencies=[Depends(refuse_foreign)])
    async def add_shared(workspace: InWorkspace, change: SharedChangeIn) -> SharedResultOut:
        outcome = await stored(
            ready().add(workspace.workspace_id, change.connector, change.address, change.credential,
                        principal=acting()),
            workspace.slug,
        )  # fmt: skip
        return await answered(outcome, workspace.workspace_id, workspace.slug)

    @app.post("/api/workspaces/{slug}/emails/shared/remove", dependencies=[Depends(refuse_foreign)])
    async def remove_shared(workspace: InWorkspace, change: SharedChangeIn) -> SharedResultOut:
        outcome = await stored(
            ready().remove(workspace.workspace_id, change.connector, change.address, change.credential,
                           principal=acting()),
            workspace.slug,
        )  # fmt: skip
        return await answered(outcome, workspace.workspace_id, workspace.slug)


__all__ = [
    "PROBLEMS",
    "SharedChangeIn",
    "SharedConnectionOut",
    "SharedMailboxOut",
    "SharedMailboxesApi",
    "SharedOptionsIn",
    "SharedPageOut",
    "SharedResultOut",
    "email_shared_routes",
    "page_out",
    "problem_words",
]
