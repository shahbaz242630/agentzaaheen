"""``email.send``: the core's sender of an approved email reply (ADR-SEC-002, ADR-045 slice E5).

No model ever holds a send tool (rule 2): this is called only when a person
approves one ``email.draft`` proposal (an ``email_reply``) on the drafts page.
:meth:`EmailSending.send`, in order, the first failure being the answer
(written down, audited, in plain words on the page, nothing sent):

1. **Who.** An owner or admin of that workspace; a severe (L4) draft the owner
   only (rule 3). The draft must still be proposed and must have passed the leak
   check when it was made (a held draft is never approvable).
2. **Built by code.** The email answered is read from the store; its sender must
   equal the recipient frozen in the draft; the subject is ``Re: `` and the
   original's (control characters removed, at most 200 characters); From is the
   connected mailbox. Plain text, links only to allowed hosts, at most 5,000
   characters, no CC, BCC or attachments (none exist in the shape). The draft is at
   most 7 days old. A Gmail reply needs the original's Message-ID to thread.
   **A shared mailbox's email (ADR-SEC-002 amendment b)** is answered from that shared
   mailbox, the one recorded when it was read (never a request, the model or the draft):
   only when the provider offers it (else ``email.shared_mailbox_reply``), the sender was
   added with "Also reply from shared mailboxes" (``email.shared_send_not_connected``)
   and the mailbox is still on the connection's shared list
   (``email.shared_mailbox_not_listed``, checked again just before the send). The
   passkey signs that mailbox too. Every other rule is the same.
3. **The switches and the lists.** STOP ALL, the workspace's freeze and the drafting
   agent's pause; the sender and the reader both live and the sender's address the
   mailbox's; the customer-scoped leak check again with the **current** name list,
   and no list at all refuses (``email.names_check_off``), as does an empty list
   the owner has not confirmed (``email.names_list_empty``, Chairman 8 Dec 2026;
   :func:`~agentzaaheen.core.policy.reply_names.reply_names`); the daily caps.
4. **The passkey.** That person's own passkey signs
   ``step:email:{action-id}:{sha256(recipient, subject, body, thread ref)}``: one
   touch sends exactly that email once.
5. **Again, with the network, before any send.** Both tokens refreshed, each with its
   own OAuth app (the reader's client and secret for the reader; the sender's own client,
   directory and secret for the sender, ADR-SEC-002 amendment c: a sender added before
   it had its own app is ``email.sender_needs_own_app`` and must be added again), and their
   scopes still exactly the reader's and the sender's, with ``Mail.Send.Shared``
   exactly when the sender opted in (a wider sender is stopped at once and its token
   deleted); the thread not answered from our mailbox (or that shared mailbox) since
   the email (``email.already_answered``). Microsoft's 403 to a shared mailbox's reply
   is ``email.shared_send_as_refused`` (no Send As in Exchange), never retried.
6. **At most once (rule 6).** One transaction approves the proposal, writes the send
   ``approved`` then ``sending`` (caps counted again under a lock) and audits
   ``email.send_approved``; then the provider is asked once, never retried; then
   ``sent``, ``failed`` or ``maybe`` (it left and no clear answer came back), audited
   (``email.sent`` with the provider's message ref, or ``email.send_failed`` with
   reached yes, maybe or no). A ``maybe`` is settled by the reader
   (:meth:`EmailSending.after_read`): it looks for our reply in the thread.

The same class runs the sender's **daily check** (rule 1): its token refreshed and
its scopes judged again; wider stops it at once, narrower or three refused
refreshes mark it failing.

Audit entries and log lines carry references, hashes and codes: never an address,
a subject or a body.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal, Protocol
from uuid import UUID, uuid4

from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.llm_gateway import NameSource
from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.connections import ENVIRONMENT, Sealer
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.email_connect import (
    REFRESH_SLOT,
    SECRET_SLOT,
    SENDER_SECRET_SLOT,
    SENDER_SLOT,
    TOKEN_DAYS,
    OAuthProvider,
)
from agentzaaheen.core.policy.email_drafts import EMAIL_DRAFT, EMAIL_THREAD, body_problem
from agentzaaheen.core.policy.email_shared import mailbox_ref
from agentzaaheen.core.policy.ledger import Ledger, load_kill_switches
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.policy.reply_names import NoNamesConfirmed, ReplyNamesState, reply_names
from agentzaaheen.core.runner.leak import reply_leak_check
from agentzaaheen.core.sdk import Action, ActionStatus, SourceError, get_logger, say
from agentzaaheen.core.sdk.email import ScopeVerdict, TokenGrant, asked_scopes, judge_grant
from agentzaaheen.core.sdk.email_send import (
    MAX_SEND_CHARS,
    PROPOSAL_KEPT,
    RECIPIENT_DAILY_CAP,
    WORKSPACE_DAILY_CAP,
    ReplyMail,
    SendAnswer,
    recipient_hash,
    reply_subject,
    send_purpose,
    sender_scopes,
    shared_send_offered,
)
from agentzaaheen.core.store import Connections, Database, Records, Scoped, SlotKey
from agentzaaheen.core.store.email import Mailboxes
from agentzaaheen.core.store.email_sends import EmailSenders, EmailSends, NewSend, ReplyTarget, SendRow

SEVERE = "L4"
READER_SLOTS = (REFRESH_SLOT, SECRET_SLOT)  # the reader's refresh token, then its app's client secret
SENDER_SLOTS = (SENDER_SLOT, SENDER_SECRET_SLOT)  # the sender's, then its own app's (ADR-SEC-002 amendment c)
SETTLE_AFTER = timedelta(
    minutes=2
)  # a maybe is looked for in the thread from the reader's next poll after this
LEFT_BEHIND = timedelta(minutes=10)  # a send still "sending" this long after it began was cut off by a stop
CLOCK_SKEW = timedelta(minutes=1)  # our reply may be stamped a little before we wrote down that it left
CHECK_EVERY = timedelta(hours=24)  # the sender's daily re-check (rule 1)
SENDER_REFRESH_LIMIT = 3
SENDER = "system:email-sender"  # the actor of the sender's own checks and settlements
ROTATING = frozenset({"microsoft"})
# Anything that looks like an HTML tag: a '<' then a letter or '/'. Refused at send for every provider (an
# Outlook body is sent as Text and Gmail's is text/plain anyway: defence in depth).
_TAG = re.compile(r"<[A-Za-z/]")


class SendCode(StrEnum):
    """Why a send was refused, or how it ended. Safe to log, audit and show (each has plain words)."""

    NOT_ALLOWED = "email.not_allowed"
    SEVERE_OWNER_ONLY = "email.severe_owner_only"
    UNKNOWN = "email.unknown_draft"
    ALREADY_DECIDED = "email.already_decided"
    HELD = "email.held"
    EMAIL_GONE = "email.email_gone"
    RECIPIENT_CHANGED = "email.recipient_changed"
    BAD_SHAPE = "email.bad_draft_shape"
    EMPTY = "email.empty_draft"
    NOT_PLAIN_TEXT = "email.not_plain_text"
    MARKUP = "email.markup_refused"
    LINK_NOT_ALLOWED = "email.link_not_allowed"
    BODY_TOO_LONG = "email.body_too_long"
    STALE = "email.proposal_stale"
    CANNOT_THREAD = "email.cannot_thread"
    NO_SENDER = "email.sender_not_connected"
    READER_NOT_LIVE = "email.reader_not_live"
    SENDER_MISMATCH = "email.sender_mismatch"
    STOP_ALL = "email.stop_all"
    WORKSPACE_FROZEN = "email.workspace_frozen"
    AGENT_PAUSED = "email.agent_paused"
    NAMES_OFF = "email.names_check_off"
    NAMES_EMPTY = "email.names_list_empty"  # the list is empty and the owner has not confirmed there are none
    LEAK = "email.leak_check_failed"
    WORKSPACE_CAP = "email.workspace_cap"
    RECIPIENT_CAP = "email.recipient_cap"
    THREAD_BUSY = "email.thread_busy"
    NEEDS_PASSKEY = "email.needs_passkey"
    PASSKEY_FAILED = "email.passkey_failed"
    NO_VAULT = "email.no_vault"
    READER_SCOPES = "email.reader_scopes_changed"
    SENDER_SCOPES = "email.sender_scopes_changed"
    READER_REFUSED = "email.reconnect_needed"
    SENDER_REFUSED = "email.sender_refresh_refused"
    # A sender added before it had an OAuth app of its own (ADR-SEC-002 amendment c): it must be added again.
    SENDER_OWN_APP = "email.sender_needs_own_app"
    UNREACHABLE = "email.provider_unreachable"
    ALREADY_ANSWERED = "email.already_answered"
    THREAD_UNREADABLE = "email.thread_unreadable"
    STANDBY = "email.standby"  # this copy is in standby (ADR-047): it sends nothing until the owner goes live
    # The email came to a shared mailbox (ADR-SEC-020) and this provider cannot reply from one: never tried.
    SHARED_MAILBOX = "email.shared_mailbox_reply"
    # Replying from a shared mailbox (ADR-SEC-002 amendment b): the sender was not added with "Also reply from
    # shared mailboxes"; the mailbox is no longer on the connection's shared list; Microsoft refused Send As.
    SHARED_SEND_OFF = "email.shared_send_not_connected"
    SHARED_NOT_LISTED = "email.shared_mailbox_not_listed"
    SHARED_SEND_AS = "email.shared_send_as_refused"
    # How a send ended (``core.sdk.email_send``)
    SENT = "email.sent"
    PROVIDER_REFUSED = "email.provider_refused"
    PROVIDER_AUTH = "email.provider_auth"
    PROVIDER_BUSY = "email.provider_busy"
    NO_ANSWER = "email.no_answer"
    NOT_SENT = "email.not_sent"
    # How the reader settled a maybe
    FOUND_IN_THREAD = "email.found_in_thread"
    NOT_IN_THREAD = "email.not_in_thread"


_COPY = "Nothing was sent. You can still copy the text and send it yourself."
SAYS: dict[SendCode, str] = {
    SendCode.NOT_ALLOWED: "Only an owner or admin of this project, signed in on the dashboard, can send a "
    "reply.",
    SendCode.SEVERE_OWNER_ONLY: "This email is severe (L4): only the owner can approve its reply.",
    SendCode.UNKNOWN: "There is no such email draft in this project.",
    SendCode.ALREADY_DECIDED: "This draft was already decided (sent, rejected, replaced by an edit or being "
    "sent), so it cannot be sent again.",
    SendCode.HELD: "This draft failed the leak check when it was made, so it can never be sent.",
    SendCode.EMAIL_GONE: "The email this draft answers is no longer stored, so the reply cannot be built.",
    SendCode.RECIPIENT_CHANGED: "The stored email's sender is not the address this draft was made for, so "
    f"nothing was sent. {_COPY}",
    SendCode.BAD_SHAPE: f"The draft is not plain text in the expected shape. {_COPY}",
    SendCode.EMPTY: "The draft is empty. Edit it first.",
    SendCode.MARKUP: "The draft holds something that looks like an HTML tag (a '<' followed by a letter or "
    f"'/'), so it was not sent: replies are plain text only. Edit it to remove the tag first. {_COPY}",
    SendCode.NOT_PLAIN_TEXT: "The draft holds markup or control characters; replies are plain text only. "
    "Edit it first.",
    SendCode.LINK_NOT_ALLOWED: "The draft holds a link to a site that is not allowed. Edit it to remove the "
    "link first.",
    SendCode.BODY_TOO_LONG: "The draft is longer than 5,000 characters, the most a reply may be. Edit it "
    "shorter first.",
    SendCode.STALE: "This draft is more than 7 days old. Edit it (a fresh proposal) or reject it.",
    SendCode.CANNOT_THREAD: "This email was read before replies could be threaded (its Message-ID was not "
    f"kept), so Gmail would not put the reply in the same conversation. {_COPY}",
    SendCode.NO_SENDER: "Sending is not connected for this mailbox. Add a sender on the Connectors tab, or "
    "copy the text and send it yourself.",
    SendCode.READER_NOT_LIVE: "The mailbox's reader is not working, so the thread cannot be checked before "
    "sending. Reconnect it on the Connectors tab.",
    SendCode.SENDER_MISMATCH: "The sender's address is not the mailbox's own, so nothing was sent. "
    "Disconnect the sender and add it again with the same mailbox.",
    SendCode.STOP_ALL: "STOP ALL is on, so nothing is sent until it is switched off.",
    SendCode.WORKSPACE_FROZEN: "This project is frozen, so nothing is sent from it until it is unfrozen.",
    SendCode.AGENT_PAUSED: "The agent that drafted this reply is paused, so its reply is not sent.",
    SendCode.NAMES_OFF: "The customer-name check is off (no name list), so no reply may be sent: it could "
    f"name another customer. Set up the name list first. {_COPY}",
    SendCode.NAMES_EMPTY: "The customer-name list is empty, so no reply may be sent: the check could not "
    "catch another customer's name. Add your customers' names under Customize, Customer names, or have the "
    f"owner confirm there that you have no customer names. {_COPY}",
    SendCode.LEAK: "The leak check with the current customer names failed: the reply may hold another "
    "customer's details or a secret. Edit it first.",
    SendCode.WORKSPACE_CAP: f"This project has sent {WORKSPACE_DAILY_CAP} replies in the last day, the most "
    "allowed. Try again later; nothing was queued.",
    SendCode.RECIPIENT_CAP: f"This customer has had {RECIPIENT_DAILY_CAP} replies in the last day, the most "
    "allowed. Try again later; nothing was queued.",
    SendCode.THREAD_BUSY: "Another reply in this conversation is still being sent or checked. Wait for it to "
    "finish.",
    SendCode.NEEDS_PASSKEY: "Confirm with Windows Hello to send exactly this reply.",
    SendCode.PASSKEY_FAILED: "Windows Hello did not confirm this exact reply, so nothing was sent.",
    SendCode.NO_VAULT: "It cannot send right now: the vault or Windows Hello is not set up here.",
    SendCode.READER_SCOPES: "The mailbox's reading access is no longer exactly read-only, so nothing was "
    "sent. Reconnect it on the Connectors tab.",
    SendCode.SENDER_SCOPES: "The sender's access is no longer exactly send-only, so it was stopped and "
    "nothing was sent. Add the sender again on the Connectors tab.",
    SendCode.READER_REFUSED: "The provider refused the mailbox's reading access (it was revoked or expired), "
    "so nothing was sent. Reconnect it on the Connectors tab.",
    SendCode.SENDER_REFUSED: "The provider refused the sender's access (it was revoked or expired), so "
    "nothing was sent. Add the sender again on the Connectors tab.",
    SendCode.SENDER_OWN_APP: "This mailbox's sender was added with the reader's own app, which breaks both, "
    "so it cannot send. Disconnect the sender on the Connectors tab and add it again with a separate app for "
    f"sending (see the set-up guide). {_COPY}",
    SendCode.UNREACHABLE: "The email provider could not be reached to check the thread, so nothing was sent. "
    "Try again in a few minutes.",
    SendCode.ALREADY_ANSWERED: "Someone already replied in this conversation from the mailbox since this "
    "email came, so this reply was not sent. Read the thread first.",
    SendCode.THREAD_UNREADABLE: "The conversation could not be found at the provider, so nothing was sent.",
    SendCode.STANDBY: "This copy is in standby, so it sends nothing. The owner presses Go live at the top of "
    f"the page when this copy should take over. {_COPY}",
    SendCode.SHARED_MAILBOX: "This email came to a shared mailbox, and this mailbox service cannot reply "
    f"from one, so reply from Outlook itself. {_COPY}",
    SendCode.SHARED_SEND_OFF: "This email came to a shared mailbox, and the sender was not added with 'Also "
    "reply from shared mailboxes'. The owner can disconnect the sender and add it again with that ticked, or "
    f"reply from Outlook itself. {_COPY}",
    SendCode.SHARED_NOT_LISTED: "This email came to a shared mailbox that is no longer on this connection's "
    "list of shared mailboxes, so no reply may go from it. The owner can add it again on the Email tab, or "
    f"reply from Outlook itself. {_COPY}",
    SendCode.SHARED_SEND_AS: "Microsoft refused: the signed-in person may not send as this shared mailbox "
    "(Send As in the Exchange admin centre), so nothing was sent. An Exchange admin can give that person "
    f"Send As on the mailbox. {_COPY}",
    SendCode.SENT: "Sent.",
    SendCode.PROVIDER_REFUSED: "The provider refused the reply, so it was not sent. Copy the text and send "
    "it yourself if it still matters.",
    SendCode.PROVIDER_AUTH: "The provider refused the sender's access, so the reply was not sent. Add the "
    "sender again on the Connectors tab.",
    SendCode.PROVIDER_BUSY: "The provider asked us to slow down, so the reply was not sent. Try again later.",
    SendCode.NO_ANSWER: "The reply left but no clear answer came back, so it may have been sent. The mailbox "
    "reader checks the conversation within minutes; until then it cannot be sent again.",
    SendCode.NOT_SENT: "The provider could not be reached, so the reply never left. Try again later.",
    SendCode.FOUND_IN_THREAD: "Sent: the reply was found in the conversation.",
    SendCode.NOT_IN_THREAD: "Not sent: the reply was not found in the conversation. Copy the text and send "
    "it yourself if it still matters.",
}


class ThreadReads(Protocol):
    """Whether our mailbox sent in a thread since a time (``GmailClient``/``OutlookClient`` in real use)."""

    async def sent_since(
        self, token: SecretStr, thread_id: str, after: datetime, *, mailbox: str | None = None
    ) -> bool | None:
        """True if our mailbox (or shared ``mailbox``) sent in the thread after ``after``; None if gone."""
        ...


class ReplySender(Protocol):
    """The provider's one send (``GmailSender``/``OutlookSender`` in real use)."""

    async def send(self, token: SecretStr, reply: ReplyMail) -> SendAnswer:
        """Send ``reply`` once; how it ended."""
        ...


@dataclass(frozen=True)
class SendPlan:
    """One mailbox connector's sending tools: its provider's token calls, its thread check and its send."""

    connector: str
    kind: str  # google or microsoft: how scopes are compared, and whether refresh tokens rotate
    reader_scopes: frozenset[str]
    provider: OAuthProvider = field(repr=False)
    reads: ThreadReads = field(repr=False)
    sender: ReplySender = field(repr=False)
    tenants: Callable[[str], OAuthProvider] | None = field(default=None, repr=False)
    shared_scopes: frozenset[str] = frozenset()  # what "Also read shared mailboxes" adds (ADR-SEC-020)

    def provider_for(self, tenant: object) -> OAuthProvider:
        """The provider's calls for one connection's directory (or the plain ones)."""
        if self.tenants is None or not isinstance(tenant, str):
            return self.provider
        return self.tenants(tenant)


type SendPlans = Callable[[str], SendPlan | None]
type Opener = Callable[[SlotKey], Awaitable[SecretStr | None]]


@dataclass(frozen=True)
class SendOutcome:
    """How one approval ended: a code, its plain words, and for a send that left, whether it reached them."""

    code: SendCode
    says: str
    reached: str | None = None

    @property
    def sent(self) -> bool:
        """True only when the provider took the reply."""
        return self.code is SendCode.SENT


@dataclass(frozen=True)
class SendView:
    """One send as the drafts page shows it: references, state and plain words; never an address or a word."""

    action_id: UUID
    connector: str
    email_id: UUID
    state: str
    reached: str | None
    code: str | None
    says: str
    approved_at: datetime
    finished_at: datetime | None


@dataclass(frozen=True)
class SendsPage:
    """What the drafts page adds for an approver: which mailboxes can send, and the newest sends."""

    may_read: bool
    senders: dict[str, bool] = field(default_factory=dict)
    sends: tuple[SendView, ...] = ()
    # Which live senders may reply from shared mailboxes (ADR-SEC-002 amendment b).
    shared_senders: dict[str, bool] = field(default_factory=dict)


@dataclass(frozen=True)
class _Ready:
    """Everything the send needs, checked before any network call."""

    action: Action
    target: ReplyTarget
    reply: ReplyMail
    tenant: str | None  # the Microsoft directory of the connection (None for Google)
    client_id: str
    sender_client_id: str = ""  # the sender's own OAuth app (ADR-SEC-002 amendment c)
    sender_tenant: str | None = None  # its Microsoft directory (None for Google)
    shared: bool = False  # the reader asked for the shared-mailbox permission too (ADR-SEC-020)
    shared_send: bool = False  # the sender asked for Mail.Send.Shared too (ADR-SEC-002 amendment b)


# The draft rules' codes (``core.policy.email_drafts``) as send refusals; 8,000 is over 5,000 anyway.
_BODY_CODES: dict[str, SendCode] = {
    "email.bad_draft_shape": SendCode.BAD_SHAPE,
    "email.empty_draft": SendCode.EMPTY,
    "email.draft_too_long": SendCode.BODY_TOO_LONG,
    "email.not_plain_text": SendCode.NOT_PLAIN_TEXT,
    "email.link_not_allowed": SendCode.LINK_NOT_ALLOWED,
}


def _says(code: str | None) -> str:
    try:
        return SAYS[SendCode(code or "")]
    except ValueError:
        return "Sending or checking."


class EmailSending:
    """One tenant's ``email.send``: approve and send one draft, settle maybes, and check senders daily."""

    def __init__(  # noqa: PLR0913  # the store, whose, and each part handed in
        self,
        db: Database,
        tenant_id: UUID,
        *,
        plans: SendPlans,
        passkeys: StepUp | None,
        names: NameSource | None,
        opener: Opener,
        sealer: Sealer | None,
        clock: Callable[[], datetime],
        link_hosts: Collection[str] = (),
        no_names: NoNamesConfirmed | None = None,
    ) -> None:
        self._db = db
        self._tenant = tenant_id
        self._plans = plans
        self._passkeys = passkeys
        self._names = names
        self._no_names = no_names  # the owner's word that there are no customer names (8 Dec 2026)
        self._opener = opener
        self._sealer = sealer
        self._clock = clock
        self._link_hosts = frozenset(h.lower() for h in link_hosts)
        self._ledger = Ledger(db, tenant_id)
        self._log = get_logger("agentzaaheen.email")

    def _scope(self, workspace_id: UUID) -> Scoped:
        return self._db.scoped(self._tenant, workspace_id)

    def _slot(self, workspace_id: UUID, connector: str, name: str) -> SlotKey:
        return SlotKey(self._tenant, workspace_id, connector, name, ENVIRONMENT)

    # ---- the page

    async def page(self, workspace_id: UUID, principal: Principal) -> SendsPage:
        """For an owner or admin: each mailbox with a sender (live or not) and the newest sends."""
        now = self._clock()
        if not authorize(
            principal.role, Operation.READ_EMAIL_DRAFT, Channel.DASHBOARD, step_up_at=None, now=now
        ).allowed:
            return SendsPage(may_read=False)
        scope = self._scope(workspace_id)
        listed = await EmailSenders(scope).listed()
        senders = {s.connector: s.status == "live" for s in listed}
        shared = {s.connector: s.status == "live" and s.shared_send for s in listed}
        rows = await EmailSends(scope).recent()
        return SendsPage(
            may_read=True, senders=senders, sends=tuple(_view(row) for row in rows), shared_senders=shared
        )

    # ---- approve and send

    async def options(self, workspace_id: UUID, action_id: UUID, principal: Principal) -> dict[str, object]:
        """Windows Hello options to sign exactly this reply, if it may be sent now (else ``PasskeyError``)."""
        ready = await self._ready(workspace_id, action_id, principal, self._clock())
        if isinstance(ready, SendCode):
            raise PasskeyError(ready.value)
        if self._passkeys is None:
            raise PasskeyError(SendCode.NO_VAULT.value)
        return await self._passkeys.step_up_options(send_purpose(action_id, ready.reply.digest))

    async def send(  # noqa: PLR0911  # one return per rule
        self,
        workspace_id: UUID,
        action_id: UUID,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> SendOutcome:
        """Approve and send exactly this draft once, after every rule again (see the module text)."""
        now = self._clock()
        ready = await self._ready(workspace_id, action_id, principal, now)
        if isinstance(ready, SendCode):
            return await self._refused(workspace_id, action_id, ready, principal, now)
        if self._passkeys is None or principal.user_id is None:
            return await self._refused(workspace_id, action_id, SendCode.NO_VAULT, principal, now)
        if credential is None:
            return SendOutcome(SendCode.NEEDS_PASSKEY, SAYS[SendCode.NEEDS_PASSKEY])
        digest = ready.reply.digest
        signed = await self._passkeys.step_up(send_purpose(action_id, digest), credential, by=principal)
        if signed is None:
            return await self._refused(workspace_id, action_id, SendCode.PASSKEY_FAILED, principal, now)
        # Judged at the later of now and the signature (it was made after this request began): fresh, never
        # in the future, and a passkey clock far behind is still refused as stale.
        allowed = self._may(principal, ready.target, signed, max(self._clock(), signed))
        if allowed is not None:  # the signature itself must be fresh now
            return await self._refused(workspace_id, action_id, allowed, principal, now)
        tokens = await self._tokens(workspace_id, ready, now)
        if isinstance(tokens, SendCode):
            return await self._refused(workspace_id, action_id, tokens, principal, now)
        reader_token, sender_token = tokens
        answered = await self._answered(ready, reader_token)
        if answered is not None:
            return await self._refused(workspace_id, action_id, answered, principal, now)
        # A shared mailbox must still be listed at the moment of sending (ADR-SEC-002 amendment b, rule 3).
        if ready.target.mailbox is not None and not await self._still_listed(workspace_id, ready.target):
            return await self._refused(workspace_id, action_id, SendCode.SHARED_NOT_LISTED, principal, now)
        return await self._approved_and_sent(workspace_id, ready, sender_token, principal, signed)

    def _may(
        self, principal: Principal, target: ReplyTarget, signed: datetime, now: datetime
    ) -> SendCode | None:
        """Whether this person may send this reply with a passkey signed at ``signed`` (None: yes)."""
        if not authorize(
            principal.role, Operation.SEND_EMAIL, Channel.DASHBOARD, step_up_at=signed, now=now
        ).allowed:
            return SendCode.NOT_ALLOWED
        # An email not classified yet may be severe: only an owner may answer it (fails closed).
        severe = target.mail_class in {SEVERE, None}
        if (
            severe
            and not authorize(
                principal.role, Operation.SEND_SEVERE_EMAIL, Channel.DASHBOARD, step_up_at=signed, now=now
            ).allowed
        ):
            return SendCode.SEVERE_OWNER_ONLY
        return None

    async def _ready(  # noqa: PLR0911, PLR0912  # one return per rule, in the order of ADR-SEC-002
        self, workspace_id: UUID, action_id: UUID, principal: Principal, now: datetime
    ) -> _Ready | SendCode:
        """Every check needing no network: who, the draft, the reply built by code, switches, lists, caps."""
        scope = self._scope(workspace_id)
        records = Records(scope)
        action = await records.get_action(action_id)
        if action is None or action.tool != EMAIL_DRAFT or action.target_kind != EMAIL_THREAD:
            return SendCode.UNKNOWN
        target = await self._target(workspace_id, action)
        prospective = self._may(principal, target, now, now) if target is not None else None
        if not authorize(
            principal.role, Operation.SEND_EMAIL, Channel.DASHBOARD, step_up_at=now, now=now
        ).allowed:
            return SendCode.NOT_ALLOWED
        if action.status is not ActionStatus.PROPOSED:
            return SendCode.ALREADY_DECIDED
        if not action.leak_check_passed:
            return SendCode.HELD
        if target is None:
            return SendCode.EMAIL_GONE
        if prospective is not None:
            return prospective
        built = await self._built(workspace_id, action, target, now)
        if isinstance(built, SendCode):
            return built
        stopped = await self._stopped(workspace_id, action)
        if stopped is not None:
            return stopped
        found = await reply_names(self._names, self._no_names)  # read fresh: a name added just now counts
        names = found.names
        if names is None:
            return SendCode.NAMES_EMPTY if found.state is ReplyNamesState.EMPTY else SendCode.NAMES_OFF
        # The recipient's own name (as their stored email gave it) may greet them; any other name still fails.
        texts = [built.reply.body, built.reply.recipient]
        if reply_leak_check(texts, built.reply.recipient, names, target.sender_name).hits:
            return SendCode.LEAK
        today, to_recipient, in_flight = await EmailSends(scope).counts(
            target.connector, target.thread_ref, recipient_hash(built.reply.recipient), now
        )
        if in_flight:
            return SendCode.THREAD_BUSY
        if today >= WORKSPACE_DAILY_CAP:
            return SendCode.WORKSPACE_CAP
        if to_recipient >= RECIPIENT_DAILY_CAP:
            return SendCode.RECIPIENT_CAP
        return built

    async def _target(self, workspace_id: UUID, action: Action) -> ReplyTarget | None:
        try:
            email_id = UUID(action.target_ref)
        except ValueError:
            return None
        return await EmailSends(self._scope(workspace_id)).target(email_id)

    async def _built(  # noqa: PLR0911  # one return per rule
        self, workspace_id: UUID, action: Action, target: ReplyTarget, now: datetime
    ) -> _Ready | SendCode:
        """The reply as code builds it from the stored email and the draft, and the connections behind it."""
        body, to = action.payload.get("body"), action.payload.get("to")
        if not isinstance(to, str) or to.casefold() != target.sender.casefold():
            return SendCode.RECIPIENT_CHANGED
        if isinstance(body, str) and _TAG.search(body) is not None:  # never markup, whatever the provider
            return SendCode.MARKUP
        problem = body_problem(body, self._link_hosts)
        if problem is not None or not isinstance(body, str):
            return _BODY_CODES.get(problem or "", SendCode.BAD_SHAPE)
        if len(body) > MAX_SEND_CHARS:
            return SendCode.BODY_TOO_LONG
        if action.created_at is None or now - action.created_at > PROPOSAL_KEPT:
            return SendCode.STALE
        plan = self._plans(target.connector)
        scope = self._scope(workspace_id)
        sender = await EmailSenders(scope).get(target.connector)
        if plan is None or sender is None or sender.status != "live":
            return SendCode.NO_SENDER
        row = await Connections(scope).get(target.connector)
        mailbox = await Mailboxes(scope).get(target.connector)
        client_id = None if row is None else row.settings.get("client_id")
        if row is None or row.status != "live" or mailbox is None or not isinstance(client_id, str):
            return SendCode.READER_NOT_LIVE
        if sender.client_id is None:  # added with the reader's own app, before amendment c
            return SendCode.SENDER_OWN_APP
        if sender.address != mailbox.address:
            return SendCode.SENDER_MISMATCH
        shared = await self._shared_refusal(workspace_id, plan.kind, sender.shared_send, target)
        if shared is not None:
            return shared
        if plan.kind == "google" and target.internet_message_id is None:
            return SendCode.CANNOT_THREAD
        reply = ReplyMail(
            sender=mailbox.address,
            recipient=target.sender,
            subject=reply_subject(target.subject),
            body=body,
            thread_ref=target.thread_ref,
            message_ref=target.message_ref,
            in_reply_to=target.internet_message_id,
            mailbox=target.mailbox,  # only ever the mailbox the stored email came to
        )
        tenant = row.settings.get("tenant")
        directory = tenant if isinstance(tenant, str) else None
        return _Ready(action, target, reply, directory, client_id, sender_client_id=sender.client_id,
                      sender_tenant=sender.tenant, shared=mailbox.shared_read,
                      shared_send=sender.shared_send)  # fmt: skip

    async def _shared_refusal(
        self, workspace_id: UUID, kind: str, shared_send: bool, target: ReplyTarget
    ) -> SendCode | None:
        """For a shared mailbox's email (ADR-SEC-002 amendment b): why no reply may go from it, or None."""
        if target.mailbox is None:
            return None
        if not shared_send_offered(kind):
            return SendCode.SHARED_MAILBOX
        if not shared_send:
            return SendCode.SHARED_SEND_OFF
        if not await self._still_listed(workspace_id, target):
            return SendCode.SHARED_NOT_LISTED
        return None

    async def _still_listed(self, workspace_id: UUID, target: ReplyTarget) -> bool:
        """Whether the shared mailbox the email came to is on its connection's shared list right now."""
        listed = await Mailboxes(self._scope(workspace_id)).shared(target.connector)
        return any(row.address == target.mailbox for row in listed)

    async def _stopped(self, workspace_id: UUID, action: Action) -> SendCode | None:
        """STOP ALL, the workspace's freeze, or the drafting agent's pause (any failure to read: STOP ALL)."""
        switches = await load_kill_switches(self._db, self._tenant)
        if switches.stop_all:
            return SendCode.STOP_ALL
        if workspace_id in switches.frozen_projects:
            return SendCode.WORKSPACE_FROZEN
        run = await Records(self._scope(workspace_id)).get_run(action.run_id)
        if run is not None and run.agent in switches.paused_agents:
            return SendCode.AGENT_PAUSED
        return None

    # ---- the tokens and the thread, with the network, before the send

    async def _tokens(
        self, workspace_id: UUID, ready: _Ready, now: datetime
    ) -> tuple[SecretStr, SecretStr] | SendCode:
        """Both tokens fresh, each grant exactly its own scopes; else why not (a wider sender is stopped)."""
        plan = self._plans(ready.target.connector)
        if plan is None:  # pragma: no cover  # checked before the passkey
            return SendCode.NO_SENDER
        reader = await self._refreshed(workspace_id, plan, ready.client_id, ready.tenant, READER_SLOTS)
        if not isinstance(reader, TokenGrant):
            return reader
        wanted = asked_scopes(plan.reader_scopes, plan.shared_scopes, opted_in=ready.shared)
        if judge_grant(plan.kind, wanted, reader.scopes) is not ScopeVerdict.EXACT:
            return SendCode.READER_SCOPES
        sender = await self._sender_token(  # the sender's own app, never the reader's (amendment c)
            workspace_id, plan, ready.sender_client_id, ready.sender_tenant, now, shared=ready.shared_send
        )
        if isinstance(sender, SendCode):
            return sender
        return reader.access_token, sender

    async def _refreshed(  # where, which, its app (client and directory), its two slots
        self,
        workspace_id: UUID,
        plan: SendPlan,
        client_id: str,
        tenant: str | None,
        slots: tuple[str, str],
    ) -> TokenGrant | SendCode:
        """A fresh grant from one app's refresh token and client secret (``slots``: token, then secret)."""
        slot, secret_slot = slots
        refused = SendCode.READER_REFUSED if slot == REFRESH_SLOT else SendCode.SENDER_REFUSED
        connector = plan.connector
        refresh = await self._opener(self._slot(workspace_id, connector, slot))
        secret = await self._opener(self._slot(workspace_id, connector, secret_slot))
        if refresh is None or secret is None:
            return refused
        try:
            answer = await plan.provider_for(tenant).refresh(
                client_id=client_id, client_secret=secret, refresh_token=refresh
            )
        except SourceError:
            return SendCode.UNREACHABLE
        return answer if isinstance(answer, TokenGrant) else refused

    async def _sender_token(  # noqa: PLR0913  # where, which, its client and directory, when, the choice
        self,
        workspace_id: UUID,
        plan: SendPlan,
        client_id: str,
        tenant: str | None,
        now: datetime,
        *,
        shared: bool,
    ) -> SecretStr | SendCode:
        """A fresh sender token whose grant is exactly the send scopes; a wider one is stopped at once.

        ``shared``: the sender asked for ``Mail.Send.Shared`` too (ADR-SEC-002 amendment b): then exactly that
        set, both ways (one too many without the choice, missing with it).
        """
        grant = await self._refreshed(workspace_id, plan, client_id, tenant, SENDER_SLOTS)
        senders = EmailSenders(self._scope(workspace_id))
        connector = plan.connector
        if grant is SendCode.SENDER_REFUSED:
            failures = await senders.refresh_refused(connector, SendCode.SENDER_REFUSED.value, at=now)
            if failures >= SENDER_REFRESH_LIMIT:
                await self._stop_sender(
                    workspace_id, connector, status="failing", code=SendCode.SENDER_REFUSED, now=now
                )
            return SendCode.SENDER_REFUSED
        if not isinstance(grant, TokenGrant):
            return grant
        try:
            wanted = sender_scopes(plan.kind, shared=shared)
        except ValueError:  # pragma: no cover  # a provider without the choice never stores it
            wanted = frozenset()
        verdict = judge_grant(plan.kind, wanted, grant.scopes)
        if verdict is not ScopeVerdict.EXACT:
            status: Literal["refused_now_writes", "failing"] = (
                "refused_now_writes" if verdict is ScopeVerdict.EXTRA else "failing"
            )
            await self._stop_sender(
                workspace_id, connector, status=status, code=SendCode.SENDER_SCOPES, now=now, verdict=verdict
            )
            return SendCode.SENDER_SCOPES
        await self._keep_rotated(workspace_id, plan, grant, now)
        return grant.access_token

    async def _keep_rotated(
        self, workspace_id: UUID, plan: SendPlan, grant: TokenGrant, now: datetime
    ) -> None:
        """Microsoft rotates refresh tokens: keep the new one in place of the old (the old still works)."""
        if plan.kind not in ROTATING or grant.refresh_token is None or self._sealer is None:
            return
        slot = self._slot(workspace_id, plan.connector, SENDER_SLOT)
        sealed = self._sealer.seal(
            slot, grant.refresh_token, expires_at=now + timedelta(days=TOKEN_DAYS), access="read_write"
        )
        await EmailSenders(self._scope(workspace_id)).rotate_token(plan.connector, sealed)

    async def _stop_sender(  # noqa: PLR0913  # where, which, its new status, why, when, the verdict
        self,
        workspace_id: UUID,
        connector: str,
        *,
        status: Literal["refused_now_writes", "failing"],
        code: SendCode,
        now: datetime,
        verdict: ScopeVerdict | None = None,
    ) -> None:
        """Stop a sender (a wider grant: its token deleted at once), audited ``email.sender_stopped``."""
        wider = status == "refused_now_writes"
        slot = self._slot(workspace_id, connector, SENDER_SLOT) if wider else None
        more = (self._slot(workspace_id, connector, SENDER_SECRET_SLOT),) if wider else ()
        draft = self._draft(workspace_id, "email.sender_stopped", code, SENDER, f"connector:{connector}", now,
                            status=status, scopes=None if verdict is None else verdict.value)  # fmt: skip
        await EmailSenders(self._scope(workspace_id)).stop(
            connector,
            status,
            slot=slot,
            by=SENDER,
            at=now,
            code=code.value,
            audit=self._ledger.chained(draft),
            more_slots=more,
        )
        say(self._log, "email_sender_stopped", source=connector, verdict=status, code=code.value)

    async def _answered(self, ready: _Ready, token: SecretStr) -> SendCode | None:
        """Whether the thread was answered from our mailbox since the email came (or cannot be read)."""
        plan = self._plans(ready.target.connector)
        if plan is None:  # pragma: no cover  # checked before the passkey
            return SendCode.NO_SENDER
        try:
            found = await plan.reads.sent_since(
                token, ready.target.thread_ref, ready.target.received_at, mailbox=ready.reply.mailbox
            )
        except SourceError:
            return SendCode.UNREACHABLE
        if found is None:
            return SendCode.THREAD_UNREADABLE
        return SendCode.ALREADY_ANSWERED if found else None

    # ---- at most once

    async def _approved_and_sent(
        self, workspace_id: UUID, ready: _Ready, token: SecretStr, principal: Principal, signed: datetime
    ) -> SendOutcome:
        """Approve and begin (one transaction), send once, then write down how it ended."""
        if principal.user_id is None:  # pragma: no cover  # checked before the passkey
            return SendOutcome(SendCode.NOT_ALLOWED, SAYS[SendCode.NOT_ALLOWED])
        action, target, reply = ready.action, ready.target, ready.reply
        now = self._clock()
        new = NewSend(
            action_id=action.id, connector=target.connector, email_id=target.id, thread_ref=target.thread_ref,
            recipient_hash=recipient_hash(reply.recipient), content_hash=reply.digest,
            approved_by=principal.user_id, approved_at=now,
        )  # fmt: skip
        approved = self._draft(
            workspace_id, "email.send_approved", SendCode.SENT, principal.actor, f"action:{action.id}", now,
            content_hash=reply.digest, signed=signed.isoformat(), tainted=action.tainted,
            # The shared mailbox it leaves from (amendment b), as the audit log names one: a short hash.
            **({} if reply.mailbox is None else {"mailbox_ref": mailbox_ref(reply.mailbox)}),
        )  # fmt: skip
        sends = EmailSends(self._scope(workspace_id))
        begun = await sends.begin(new, audit=self._ledger.chained(approved))
        if begun != "begun":
            code = {
                "already_decided": SendCode.ALREADY_DECIDED,
                "workspace_cap": SendCode.WORKSPACE_CAP,
                "recipient_cap": SendCode.RECIPIENT_CAP,
                "thread_busy": SendCode.THREAD_BUSY,
            }[begun]
            return await self._refused(workspace_id, action.id, code, principal, now)
        say(self._log, "email_send_approved", source=target.connector, actor=principal.actor)
        plan = self._plans(target.connector)
        answer = await self._sent_once(plan, token, reply)
        at = self._clock()
        if answer.state == "sent":
            ended = self._draft(
                workspace_id, "email.sent", SendCode.SENT, principal.actor, f"action:{action.id}", at,
                provider_ref=answer.provider_ref, reached="yes",
            )  # fmt: skip
        else:
            ended = self._draft(
                workspace_id, "email.send_failed", SendCode(answer.code), principal.actor,
                f"action:{action.id}", at, reached=answer.reached, state=answer.state,
            )  # fmt: skip
        await sends.finish(action.id, answer, at=at, audit=self._ledger.chained(ended))
        say(self._log, "email_send_ended", source=target.connector, outcome=answer.state, code=answer.code,
            reason=answer.reached)  # fmt: skip
        code = SendCode(answer.code)
        return SendOutcome(code, SAYS[code], answer.reached)

    async def _sent_once(self, plan: SendPlan | None, token: SecretStr, reply: ReplyMail) -> SendAnswer:
        """The provider asked once. Anything unexpected after the approval is a send that may have left."""
        if plan is None:  # pragma: no cover  # checked before the passkey
            return SendAnswer("failed", "no", SendCode.NOT_SENT.value)
        try:
            return await plan.sender.send(token, reply)
        except (SourceError, ValueError):  # refused before it left (a blocked id, a header it cannot write)
            return SendAnswer("failed", "no", SendCode.NOT_SENT.value)

    # ---- after each read: settle maybes, and the sender's daily check

    async def after_read(
        self, workspace_id: UUID, connector: str, reader_token: SecretStr, *, reads: ThreadReads | None = None
    ) -> int:
        """After the reader's poll (with its fresh token): settle this mailbox's open sends; check its sender.

        A ``maybe`` (or a send a stop left ``sending``) is looked for in its thread: found means sent, not
        found means failed (it may have reached them: reached "maybe"); a thread that cannot be read waits.
        How many were settled.
        """
        now = self._clock()
        plan = self._plans(connector)
        if plan is None:
            return 0
        settled = await self._settle(workspace_id, plan, reads or plan.reads, reader_token, now)
        await self.check_sender(workspace_id, connector, now)
        return settled

    async def _settle(
        self, workspace_id: UUID, plan: SendPlan, reads: ThreadReads, token: SecretStr, now: datetime
    ) -> int:
        sends = EmailSends(self._scope(workspace_id))
        settled = 0
        for row in await sends.unsettled(plan.connector, started_before=now - LEFT_BEHIND):
            if row.sending_at is None or now - row.sending_at < SETTLE_AFTER:
                continue
            target = await sends.target(row.email_id)  # a shared mailbox's reply is looked for there
            mailbox = None if target is None else target.mailbox
            try:
                found = await reads.sent_since(
                    token, row.thread_ref, row.sending_at - CLOCK_SKEW, mailbox=mailbox
                )
            except SourceError:
                continue  # the provider is failing: try again next poll
            if found is None:
                continue
            code = SendCode.FOUND_IN_THREAD if found else SendCode.NOT_IN_THREAD
            action = "email.sent" if found else "email.send_failed"
            draft = self._draft(workspace_id, action, code, SENDER, f"action:{row.action_id}", now,
                                reached="yes" if found else "maybe", settled=True)  # fmt: skip
            if await sends.settle(row.action_id, sent=found, reached="maybe", code=code.value, at=now,
                                  audit=self._ledger.chained(draft)):  # fmt: skip
                settled += 1
                say(
                    self._log,
                    "email_send_settled",
                    source=plan.connector,
                    outcome="sent" if found else "failed",
                )
        return settled

    async def check_sender(self, workspace_id: UUID, connector: str, now: datetime) -> SendCode | None:
        """The sender's daily check (rule 1): a fresh token, scopes exactly the send ones. None: all fine."""
        plan = self._plans(connector)
        scope = self._scope(workspace_id)
        sender = await EmailSenders(scope).get(connector)
        if plan is None or sender is None or sender.status != "live":
            return None
        if sender.last_check_at is not None and now - sender.last_check_at < CHECK_EVERY:
            return None
        if await Connections(scope).get(connector) is None:  # no reader: its sender stops with it
            return None
        if sender.client_id is None:  # added with the reader's own app (before amendment c): add it again
            await self._stop_sender(
                workspace_id, connector, status="failing", code=SendCode.SENDER_OWN_APP, now=now
            )
            return SendCode.SENDER_OWN_APP
        token = (
            await self._sender_token(  # the sender's own app, never the reader's (ADR-SEC-002 amendment c)
                workspace_id, plan, sender.client_id, sender.tenant, now, shared=sender.shared_send
            )
        )
        if isinstance(token, SendCode):  # unreachable is not counted: it is tried again on the next poll
            return token
        await EmailSenders(scope).checked(connector, "email.sender_ok", at=now)
        say(self._log, "email_sender_checked", source=connector, verdict="ok")
        return None

    # ---- what is written down

    async def _refused(
        self, workspace_id: UUID, action_id: UUID, code: SendCode, principal: Principal, now: datetime
    ) -> SendOutcome:
        """A refusal: nothing sent, audited ``email.send_refused`` with its code, plain words for the page."""
        draft = self._draft(
            workspace_id, "email.send_refused", code, principal.actor, f"action:{action_id}", now
        )
        await self._ledger.record(draft)
        say(self._log, "email_send_refused", code=code.value, actor=principal.actor)
        return SendOutcome(code, SAYS[code])

    def _draft(  # noqa: PLR0913, PLR0917  # each is a separate audit field
        self,
        workspace_id: UUID,
        action: str,
        code: SendCode,
        actor: str,
        target: str,
        now: datetime,
        **details: str | int | bool | None,
    ) -> AuditDraft:
        good = action in {"email.send_approved", "email.sent"}
        return AuditDraft(
            at=now,
            actor=actor,
            action=action,
            outcome=AuditOutcome.ALLOW if good else AuditOutcome.DENY,
            reason_code=code.value,
            correlation_id=uuid4(),
            project_id=workspace_id,
            target_ref=target,
            details={"code": code.value, **details},
        )


def _view(row: SendRow) -> SendView:
    return SendView(
        action_id=row.action_id,
        connector=row.connector,
        email_id=row.email_id,
        state=row.state,
        reached=row.reached,
        code=row.code,
        says=_says(row.code) if row.code else ("Being sent." if row.state == "sending" else "Approved."),
        approved_at=row.approved_at,
        finished_at=row.finished_at,
    )


__all__ = [
    "SAYS",
    "EmailSending",
    "ReplySender",
    "SendCode",
    "SendOutcome",
    "SendPlan",
    "SendPlans",
    "SendView",
    "SendsPage",
    "ThreadReads",
]
