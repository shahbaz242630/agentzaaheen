"""Email drafts: the replies agents proposed, for a person to check and send by hand (ADR-045 slice E4).

Every route sits behind the workspace door (``/api/workspaces/{slug}/...``).

``GET .../email-drafts`` answers everyone with the **count** of drafts
waiting. Only owners and admins of the workspace (``READ_EMAIL_DRAFT``) also
get each draft: the original email (subject, plain body, sender, its class and
the rules that fired, from E3), the draft, who edited it, and the leak check's
result. Nothing here sends: approve-and-send (E5, ADR-SEC-002) has its own routes
(``core.api.email_sends``), shown when the email's mailbox has a sender. The page offers

- **Copy text** (the browser copies the body; ``.../copied`` records that it
  was copied, a count only, never the words);
- **Edit** (``.../edit``): a **new** proposal with that person's text, marked
  "edited by" them, checked again (body rules, customer-scoped leak check,
  recipient read again from the stored email); the old one is rejected;
- **Reject** (``.../reject``): at once, no passkey.

The Agents tab's grant (``.../agents/{id}/email-draft``) is signed with the
person's passkey for that agent and ``email.draft`` (:mod:`~agentzaaheen.core.policy.tool_grants`);
taking it away (``.../email-draft/remove``) is done at once.

The customer-name list is read fresh through
:func:`~agentzaaheen.core.policy.reply_names.reply_names` for every page, edit and copy: with no list, an
**empty** list the owner has not confirmed (Chairman, 8 Dec 2026), or one that cannot be read, every draft
shows as held (``no_name_list``) and cannot be copied; the page says why and links to Customize, Customer
names.

Audit entries name references and codes only: ``email.draft_edited``,
``email.proposal_rejected``, ``email.draft_copied`` (and the runner's
``email.draft_proposed``). Never an address, a subject or a body.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.llm_gateway import KnownNames, NameSource
from agentzaaheen.core.policy import (
    AuditDraft,
    AuditOutcome,
    Channel,
    Ledger,
    Operation,
    Principal,
    authorize,
)
from agentzaaheen.core.policy.email_drafts import EMAIL_DRAFT, EMAIL_THREAD, MAX_DRAFT_CHARS, body_problem
from agentzaaheen.core.policy.reply_names import NoNamesConfirmed, ReplyNames, ReplyNamesState, reply_names
from agentzaaheen.core.policy.tool_grants import GrantVerdict
from agentzaaheen.core.runner.leak import CustomerScope, checked_action, reply_leak_check
from agentzaaheen.core.sdk import Action, ActionLevel, ActionStatus, get_logger, say
from agentzaaheen.core.store import Database, Records, StoreError, WorkspaceRow
from agentzaaheen.core.store.email_triage import EmailForReview, EmailTriageRows
from agentzaaheen.core.store.tool_grants import ToolGrant

MAX_DRAFTS_SHOWN = 50
SENDING_LATER = (
    "Approve and send needs a sender added to this mailbox on the Connectors tab; without one, copy the "
    "text and send it yourself from Gmail or Outlook."
)


class DraftVerdict(StrEnum):
    """How a person's step on an email draft ended. Safe to log, audit and show."""

    EDITED = "email_draft.edited"
    REJECTED = "email_draft.rejected"
    COPIED = "email_draft.copied"
    NOT_ALLOWED = "email_draft.not_allowed"
    UNKNOWN = "email_draft.unknown"  # no such email draft in this workspace
    ALREADY_DECIDED = "email_draft.already_decided"
    HELD = "email_draft.held"  # it failed the leak check: never copied or sent
    EMAIL_GONE = "email_draft.email_gone"  # the email it answers is no longer stored
    BAD_BODY = "email_draft.bad_body"  # the edited text breaks a rule: ``detail`` says which


@dataclass(frozen=True)
class DraftStep:
    """A step's end; ``detail`` is a body rule's code when the text was refused; ``new_id`` an edit's."""

    verdict: DraftVerdict
    detail: str | None = None
    new_id: UUID | None = None


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EmailShownOut(_View):
    """The original email as the approver reads it: plain text only, an outsider's words."""

    id: UUID
    received_at: datetime
    sender: str
    subject: str
    body: str | None  # None: blanked after 30 days
    attachments: int
    mail_class: str | None
    category: str | None
    rule_ids: tuple[str, ...]
    connector: str = ""  # its mailbox: whether a reply can be sent from it (ADR-SEC-002)
    # It came to a shared mailbox (ADR-SEC-020): a reply would go from that one (ADR-SEC-002 amendment b).
    shared: bool = False


class DraftOut(_View):
    """One email draft for an owner or admin: the email, the reply, and the leak check's result."""

    id: UUID
    created_at: datetime | None
    to: str
    body: str
    edited_by: str | None
    tainted: bool
    held: bool  # it failed the leak check when it was made: never copied or sent
    leak_hits: tuple[str, ...]  # the kinds found now (never the text)
    email: EmailShownOut | None  # None when the email is no longer stored


class EmailDraftsOut(_View):
    """The drafts waiting: a count for everyone; the drafts themselves only for owners and admins."""

    waiting: int = Field(ge=0)
    may_read: bool
    sending: str = SENDING_LATER
    drafts: tuple[DraftOut, ...] = ()
    # Whether the customer-name check is set up (G24); told to owners and admins only. Off: every draft is
    # held ("no_name_list") until it is turned on under Customize, Customer names.
    name_check: bool | None = None
    # Where the name list stands for replies (``ReplyNamesState``): "empty" holds every draft until names are
    # added or the owner confirms there are none; "confirmed_none" since ``no_names_at``. Approvers only.
    names: str | None = None
    no_names_at: datetime | None = None


class DraftStepOut(_View):
    """How a step ended, and the page after it."""

    verdict: str
    detail: str | None
    page: EmailDraftsOut


class EditIn(_View):
    """A person's own text for the reply (plain text)."""

    body: str = Field(min_length=1, max_length=MAX_DRAFT_CHARS)


class SignedIn(_View):
    """Windows Hello's signed answer."""

    credential: dict[str, Any] | None = None


class GrantsOut(_View):
    """The agents of the workspace that may draft email replies."""

    agents: tuple[UUID, ...]


class StepUpOptionsOut(_View):
    """WebAuthn options for signing one grant."""

    options: dict[str, Any]


def _out(email: EmailForReview) -> EmailShownOut:
    return EmailShownOut(
        id=email.id,
        received_at=email.received_at,
        sender=email.sender,
        subject=email.subject,
        body=email.body,
        attachments=email.attachments,
        mail_class=email.mail_class,
        category=email.category,
        rule_ids=email.rule_ids,
        connector=email.connector,
        shared=email.mailbox is not None,
    )


class EmailDraftDesk:
    """One tenant's email drafts: the page, an edit (a new proposal), a rejection, a copy (counted)."""

    def __init__(  # noqa: PLR0913  # where, the names, the clock, the allowed links and the check's state
        self,
        database: Callable[[], Awaitable[Database]],
        tenant_id: UUID,
        *,
        names: NameSource | None,
        clock: Callable[[], datetime],
        link_hosts: Collection[str] = (),
        name_check: Callable[[], bool] | None = None,
        no_names: NoNamesConfirmed | None = None,
    ) -> None:
        self._database = database
        self._tenant = tenant_id
        self._names = names
        self._name_check = name_check  # whether the name key is in use now (G24)
        self._no_names = no_names  # the owner's word that there are no customer names (8 Dec 2026)
        self._clock = clock
        self._link_hosts = frozenset(h.lower() for h in link_hosts)
        self._log = get_logger("agentzaaheen.email")

    async def _records(self, workspace_id: UUID) -> Records:
        return Records((await self._database()).scoped(self._tenant, workspace_id))

    async def _emails(self, workspace_id: UUID) -> EmailTriageRows:
        return EmailTriageRows((await self._database()).scoped(self._tenant, workspace_id))

    def _may(self, principal: Principal, operation: Operation) -> bool:
        return authorize(
            principal.role, operation, Channel.DASHBOARD, step_up_at=None, now=self._clock()
        ).allowed

    async def _reply_names(self) -> ReplyNames:
        """The names to check replies with now, or held (no list, an unconfirmed empty one, or unreadable)."""
        return await reply_names(self._names, self._no_names)

    async def page(self, workspace_id: UUID, principal: Principal | None) -> EmailDraftsOut:
        """The count for everyone; the drafts themselves for owners and admins only (nobody: the count)."""
        records = await self._records(workspace_id)
        waiting = await records.count_proposed(EMAIL_THREAD)
        if principal is None or not self._may(principal, Operation.READ_EMAIL_DRAFT):
            return EmailDraftsOut(waiting=waiting, may_read=False)
        actions = await records.actions([ActionStatus.PROPOSED], limit=MAX_DRAFTS_SHOWN, kind=EMAIL_THREAD)
        emails = await self._emails(workspace_id)
        names = await self._reply_names()
        drafts = []
        for action in actions:
            email = await emails.one(UUID(action.target_ref)) if _is_uuid(action.target_ref) else None
            drafts.append(_draft_out(action, email, names.names))
        check_on = self._name_check() if self._name_check is not None else self._names is not None
        return EmailDraftsOut(
            waiting=waiting,
            may_read=True,
            drafts=tuple(drafts),
            name_check=check_on,
            names=names.state.value,
            no_names_at=names.confirmed_at if names.state is ReplyNamesState.CONFIRMED_NONE else None,
        )

    async def _draft(self, workspace_id: UUID, action_id: UUID) -> tuple[Records, Action | None]:
        records = await self._records(workspace_id)
        action = await records.get_action(action_id)
        if action is None or action.target_kind != EMAIL_THREAD or action.tool != EMAIL_DRAFT:
            return records, None
        return records, action

    async def edit(self, workspace_id: UUID, action_id: UUID, body: str, principal: Principal) -> DraftStep:
        """A new proposal with ``principal``'s text, marked edited by them; the old one is rejected."""
        now = self._clock()
        records, action = await self._draft(workspace_id, action_id)
        step = await self._edited(records, workspace_id, action, body, principal)
        await self._audit("email.draft_edited", step, workspace_id, action_id, principal, now)
        return step

    async def _edited(  # noqa: PLR0911  # one return per reason
        self,
        records: Records,
        workspace_id: UUID,
        action: Action | None,
        body: str,
        principal: Principal,
    ) -> DraftStep:
        if not self._may(principal, Operation.EDIT_EMAIL_DRAFT):
            return DraftStep(DraftVerdict.NOT_ALLOWED)
        if action is None:
            return DraftStep(DraftVerdict.UNKNOWN)
        if action.status is not ActionStatus.PROPOSED:
            return DraftStep(DraftVerdict.ALREADY_DECIDED)
        problem = body_problem(body, self._link_hosts)
        if problem is not None:
            return DraftStep(DraftVerdict.BAD_BODY, problem)
        emails = await self._emails(workspace_id)
        email = await emails.one(UUID(action.target_ref)) if _is_uuid(action.target_ref) else None
        if email is None:
            return DraftStep(DraftVerdict.EMAIL_GONE)
        # The recipient is read again from the stored email (code), never from the page or the old payload.
        payload: dict[str, object] = {"body": body, "to": email.sender, "edited_by": principal.actor}
        said = hashlib.sha256(f"{principal.actor}\n{body}".encode()).hexdigest()[:32]
        edited, _check = checked_action(
            tenant_id=self._tenant,
            project_id=workspace_id,
            run_id=action.run_id,  # the run that drafted it: an action always names a run that exists
            tool=EMAIL_DRAFT,
            level=ActionLevel.DRAFT,
            payload=payload,
            target_kind=EMAIL_THREAD,
            target_ref=action.target_ref,
            data_classes=list(action.data_classes),
            idempotency_key=f"edit:{action.id}:{said}",
            names=(await self._reply_names()).names,
            tainted=action.tainted,  # it still answers an outsider's words
            customer=CustomerScope(email.sender, email.sender_name),  # both read from the stored email
        )
        if not await records.add_action(edited):
            return DraftStep(DraftVerdict.ALREADY_DECIDED)
        await records.reject_action(action.id, at=self._clock())  # replaced by the edit
        say(self._log, "email_draft_edited", outcome="ready" if edited.leak_check_passed else "held")
        return DraftStep(DraftVerdict.EDITED, new_id=edited.id)

    async def reject(self, workspace_id: UUID, action_id: UUID, principal: Principal) -> DraftStep:
        """Reject at once (no passkey: it only takes a possibility away)."""
        now = self._clock()
        records, action = await self._draft(workspace_id, action_id)
        if not self._may(principal, Operation.REJECT_ACTION):
            step = DraftStep(DraftVerdict.NOT_ALLOWED)
        elif action is None:
            step = DraftStep(DraftVerdict.UNKNOWN)
        elif await records.reject_action(action.id, at=now) is None:
            step = DraftStep(DraftVerdict.ALREADY_DECIDED)
        else:
            step = DraftStep(DraftVerdict.REJECTED)
        await self._audit("email.proposal_rejected", step, workspace_id, action_id, principal, now)
        return step

    async def copied(self, workspace_id: UUID, action_id: UUID, principal: Principal) -> DraftStep:
        """Record that a person copied a draft's text to send by hand (a count, never the words)."""
        now = self._clock()
        _records, action = await self._draft(workspace_id, action_id)
        if not self._may(principal, Operation.READ_EMAIL_DRAFT):
            step = DraftStep(DraftVerdict.NOT_ALLOWED)
        elif action is None:
            step = DraftStep(DraftVerdict.UNKNOWN)
        elif not action.leak_check_passed or (await self._reply_names()).held:
            step = DraftStep(DraftVerdict.HELD)  # held when made, or held now (no usable name list)
        elif action.status is not ActionStatus.PROPOSED:
            step = DraftStep(DraftVerdict.ALREADY_DECIDED)
        else:
            step = DraftStep(DraftVerdict.COPIED)
        await self._audit("email.draft_copied", step, workspace_id, action_id, principal, now)
        return step

    async def _audit(  # noqa: PLR0913, PLR0917  # each is a separate audit field
        self,
        what: str,
        step: DraftStep,
        workspace_id: UUID,
        action_id: UUID,
        principal: Principal,
        now: datetime,
    ) -> None:
        say(self._log, "email_draft_decided", action=what, verdict=step.verdict.value, reason=step.detail)
        good = step.verdict in {DraftVerdict.EDITED, DraftVerdict.REJECTED, DraftVerdict.COPIED}
        details: dict[str, str | int | bool | None] = {"verdict": step.verdict.value, "rule": step.detail}
        if step.new_id is not None:
            details["new_action_id"] = str(step.new_id)
        if step.verdict is DraftVerdict.COPIED:
            details["copies"] = 1
        await Ledger(await self._database(), self._tenant).record(
            AuditDraft(
                at=now,
                actor=principal.actor,
                action=what,
                outcome=AuditOutcome.ALLOW if good else AuditOutcome.DENY,
                reason_code=step.verdict.value,
                correlation_id=uuid4(),
                project_id=workspace_id,
                target_ref=f"action:{action_id}",
                details=details,
            )
        )


def _is_uuid(text: str) -> bool:
    try:
        UUID(text)
    except ValueError:
        return False
    return True


def _draft_out(action: Action, email: EmailForReview | None, names: KnownNames | None) -> DraftOut:
    body = action.payload.get("body")
    to = action.payload.get("to")
    edited_by = action.payload.get("edited_by")
    text, recipient = (body if isinstance(body, str) else ""), (to if isinstance(to, str) else "")
    own_name = None if email is None else email.sender_name  # from the stored email, never the page
    found = reply_leak_check([text, recipient], recipient, names, own_name) if recipient else None
    hits = found.hits if found is not None else ("no_recipient",)
    return DraftOut(
        id=action.id,
        created_at=action.created_at,
        to=recipient,
        body=text,
        edited_by=edited_by if isinstance(edited_by, str) else None,
        tainted=action.tainted,
        # Held when it was made, or held now: no usable name list (none, an unconfirmed empty one, unread).
        held=not action.leak_check_passed or names is None,
        leak_hits=hits,
        email=None if email is None else _out(email),
    )


class EmailDraftPages(Protocol):
    """What the page needs (:class:`EmailDraftDesk` in real use)."""

    async def page(self, workspace_id: UUID, principal: Principal | None) -> EmailDraftsOut:
        """The count, and the drafts for owners and admins (``None``: nobody named, the count)."""
        ...

    async def edit(self, workspace_id: UUID, action_id: UUID, body: str, principal: Principal) -> DraftStep:
        """A new proposal with this person's text."""
        ...

    async def reject(self, workspace_id: UUID, action_id: UUID, principal: Principal) -> DraftStep:
        """Reject at once."""
        ...

    async def copied(self, workspace_id: UUID, action_id: UUID, principal: Principal) -> DraftStep:
        """Count one copy."""
        ...


class DraftGrants(Protocol):
    """The Agents tab's email-draft grant (``policy.ToolGrants`` in real use)."""

    async def listed(self, workspace_id: UUID) -> list[ToolGrant]:
        """Every grant in the workspace."""
        ...

    async def options(self, agent_id: UUID, tool: str) -> dict[str, object]:
        """Windows Hello options for exactly this grant."""
        ...

    async def give(
        self,
        workspace_id: UUID,
        agent_id: UUID,
        tool: str,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> GrantVerdict:
        """Give it once signed."""
        ...

    async def take(
        self, workspace_id: UUID, agent_id: UUID, tool: str, *, principal: Principal
    ) -> GrantVerdict:
        """Take it away."""
        ...


_DONE = frozenset({DraftVerdict.EDITED, DraftVerdict.REJECTED, DraftVerdict.COPIED})


def email_draft_routes(
    app: FastAPI,
    drafts: EmailDraftPages | None,
    grants: DraftGrants | None,
    refuse_foreign: Callable[..., Any],
) -> None:
    """The email drafts and email-draft grant routes, every one behind the workspace door."""

    def ready_drafts() -> EmailDraftPages:
        if drafts is None:
            raise HTTPException(status_code=503, detail="email_draft.read_only")
        return drafts

    def ready_grants() -> DraftGrants:
        if grants is None:
            raise HTTPException(status_code=503, detail="tool_grant.read_only")
        return grants

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="email_draft.store_unavailable") from None
        except PasskeyError as exc:
            raise HTTPException(status_code=409, detail=exc.code) from None

    async def stepped(workspace: WorkspaceRow, call: Awaitable[DraftStep]) -> DraftStepOut:
        step = await stored(call)
        if step.verdict not in _DONE:
            raise HTTPException(status_code=409, detail=step.detail or step.verdict.value)
        page = await stored(ready_drafts().page(workspace.workspace_id, acting()))
        return DraftStepOut(verdict=step.verdict.value, detail=step.detail, page=page)

    async def granted(workspace: WorkspaceRow) -> GrantsOut:
        found = await stored(ready_grants().listed(workspace.workspace_id))
        return GrantsOut(agents=tuple(g.agent_id for g in found if g.tool == EMAIL_DRAFT))

    async def grant_changed(workspace: WorkspaceRow, call: Awaitable[GrantVerdict]) -> GrantsOut:
        verdict = await stored(call)
        if verdict is not GrantVerdict.DONE:
            raise HTTPException(status_code=409, detail=verdict.value)
        return await granted(workspace)

    @app.get("/api/workspaces/{slug}/email-drafts")
    async def count_drafts(workspace: InWorkspace) -> EmailDraftsOut:
        # The count only: a read names nobody, and the drafts hold a customer's words.
        if drafts is None:
            return EmailDraftsOut(waiting=0, may_read=False)
        return await stored(drafts.page(workspace.workspace_id, None))

    @app.post("/api/workspaces/{slug}/email-drafts/read", dependencies=[Depends(refuse_foreign)])
    async def read_drafts(workspace: InWorkspace) -> EmailDraftsOut:
        # The drafts themselves, for the person acting if they are an owner or admin (else the count).
        return await stored(ready_drafts().page(workspace.workspace_id, acting()))

    @app.post("/api/workspaces/{slug}/email-drafts/{action_id}/edit", dependencies=[Depends(refuse_foreign)])
    async def edit_draft(workspace: InWorkspace, action_id: UUID, edit: EditIn) -> DraftStepOut:
        return await stepped(
            workspace, ready_drafts().edit(workspace.workspace_id, action_id, edit.body, acting())
        )

    @app.post(
        "/api/workspaces/{slug}/email-drafts/{action_id}/reject", dependencies=[Depends(refuse_foreign)]
    )
    async def reject_draft(workspace: InWorkspace, action_id: UUID) -> DraftStepOut:
        return await stepped(workspace, ready_drafts().reject(workspace.workspace_id, action_id, acting()))

    @app.post(
        "/api/workspaces/{slug}/email-drafts/{action_id}/copied", dependencies=[Depends(refuse_foreign)]
    )
    async def draft_copied(workspace: InWorkspace, action_id: UUID) -> DraftStepOut:
        return await stepped(workspace, ready_drafts().copied(workspace.workspace_id, action_id, acting()))

    @app.get("/api/workspaces/{slug}/email-draft-grants")
    async def list_grants(workspace: InWorkspace) -> GrantsOut:
        if grants is None:
            return GrantsOut(agents=())
        return await granted(workspace)

    @app.post(
        "/api/workspaces/{slug}/agents/{agent_id}/email-draft/options", dependencies=[Depends(refuse_foreign)]
    )
    async def grant_options(workspace: InWorkspace, agent_id: UUID) -> StepUpOptionsOut:
        del workspace  # the door checked it; the purpose names the agent and the tool
        return StepUpOptionsOut(options=await stored(ready_grants().options(agent_id, EMAIL_DRAFT)))

    @app.post("/api/workspaces/{slug}/agents/{agent_id}/email-draft", dependencies=[Depends(refuse_foreign)])
    async def give_grant(workspace: InWorkspace, agent_id: UUID, signed: SignedIn) -> GrantsOut:
        call = ready_grants().give(
            workspace.workspace_id, agent_id, EMAIL_DRAFT, signed.credential, principal=acting()
        )
        return await grant_changed(workspace, call)

    @app.post(
        "/api/workspaces/{slug}/agents/{agent_id}/email-draft/remove", dependencies=[Depends(refuse_foreign)]
    )
    async def take_grant(workspace: InWorkspace, agent_id: UUID) -> GrantsOut:
        call = ready_grants().take(workspace.workspace_id, agent_id, EMAIL_DRAFT, principal=acting())
        return await grant_changed(workspace, call)


__all__ = [
    "SENDING_LATER",
    "DraftGrants",
    "DraftStep",
    "DraftVerdict",
    "EmailDraftDesk",
    "EmailDraftPages",
    "EmailDraftsOut",
    "email_draft_routes",
]
