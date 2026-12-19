"""Connecting a mailbox with the customer's own OAuth app (ADR-045 slice E1, ADR-SEC-016 amendment b).

The customer pastes **their own** OAuth client id and secret (from their Google
Cloud project); no shared app exists (ADR-045 decision 1). :class:`OAuthControl`
does, for one workspace:

1. **Who.** An admin or the owner, on the dashboard, with their own passkey
   (``Operation.CONNECT_CONNECTOR``); at most five connects or sign-ins per tenant
   in ten minutes (the Connect flow's shared limiter).
2. **Shape first.** The client id must look like a Google one; the secret must be
   one plain line. Nothing is sent before Windows Hello signs exactly this change:
   ``step:conn:{workspace}:{connector}:{client id hash}:{secret hash}:oauth``.
3. **The sign-in.** Authorization code with **PKCE (S256)**. The ``state`` is 32
   random bytes; the server keeps it (only its hash), bound to this workspace, the
   connector, the person who signed and their browser session, for **10 minutes**,
   **single use**, with the verifier, the client secret and the redirect address,
   all in memory only (:class:`OAuthStates`).
4. **Proof before storing.** Back from Google, the state must match all of that.
   The code is swapped for tokens; the granted scopes must equal the manifest's
   reader scopes **exactly** (:func:`~agentzaaheen.core.sdk.email.judge_scopes`):
   any extra scope (or a missing one) refuses it, nothing is stored and the grant
   is revoked at Google. Then the read probe: the mailbox's profile and a listing of
   one message must work. Only then are the refresh token and the client secret
   sealed in the vault (per tenant, workspace, connector: ``oauth_reader`` and
   ``oauth_client_secret``), and the connection, its mailbox row and the audit entry
   written, in one transaction.
5. **Disconnect and remove** need no passkey: the grant is revoked at Google where
   possible, and both vault slots are deleted with the status change and the audit.

**Outlook (E2)** goes the same way with the customer's own Microsoft Entra app: the
client id is a GUID, and the customer also names the app's directory (``common`` by
default; :func:`~agentzaaheen.core.sdk.email.microsoft_tenant`), which is part of
what Windows Hello signs (``{directory}/{client id}`` is hashed in place of the
client id) and is kept with the connection's settings for every refresh. Microsoft's
scopes are compared after :func:`~agentzaaheen.core.sdk.email.graph_scopes`.
Microsoft offers no revoke call to an app, so a refused or disconnected Outlook grant
is deleted here and the words say where the customer removes the app's access.

**A sender beside the reader (ADR-SEC-002 rule 1, E5; amendment c)** goes the same way with
**its own** OAuth app: the admin pastes the sender app's client id and secret (and, for
Microsoft, its directory; the reader's when none is typed). The reader's app is refused
(``connections.sender_same_app``): Microsoft merges every scope consented to one app into
every token of it, so one app for reading and sending widens both and breaks both. An owner
or admin with their passkey signs
``step:conn:{workspace}:{connector}:{client id hash}:{secret hash}:sender``; the
grant must hold **exactly** the send scopes (Gmail ``gmail.send`` + ``openid email``,
Outlook ``Mail.Send`` + ``User.Read`` + ``offline_access``), else it is refused and
revoked; its address (Google's verified sign-in token, Graph's ``/me``) must equal the
mailbox's (``email.sender_mismatch``); then its refresh token is sealed as
``oauth_sender`` and its app's client secret as ``oauth_sender_secret``, with the sender row
(which keeps the app's client id and directory) and audit, in one transaction, only while
the reader is live. Disconnecting the sender needs no passkey and deletes both at once;
disconnecting or removing the reader stops its sender too.

**Taking the sender's grant away at the provider (19 Dec 2026).** Before its token is deleted, a
sender with **its own** app is revoked at Google (``oauth2.googleapis.com/revoke``, the host the
Gmail manifest already allows), best effort: a failure never stops the disconnect, the token is
deleted all the same, and the outcome (:data:`REVOKE_CODES`, never the token) is logged and audited
in the disconnect's own transaction. A sender still on the reader's app (added before amendment c)
is not revoked: at Google that would end reading too. Microsoft has no call for an app to revoke
its own delegated grant (only admin scopes we never ask for), so the words say where the person
removes the app's access themselves (:data:`MICROSOFT_WORK_APPS`, :data:`MICROSOFT_PERSONAL_APPS`).
Disconnecting or removing the reader revokes its own-app sender the same way.

**Shared mailboxes (ADR-SEC-020).** For a provider whose manifest offers it (Outlook's
``shared_scopes``), the **owner** may tick "Also read shared mailboxes" when connecting
(``Operation.ADD_SHARED_MAILBOX`` too, with the same passkey, which signs the choice:
``...:oauth:shared``). The sign-in then asks for the reader's scopes and ``Mail.Read.Shared``,
the grant must equal exactly that set, and the mailbox row remembers the choice
(``shared_read``) for every refresh. Without the tick nothing changes: the grant must be the
reader's scopes alone, so ``Mail.Read.Shared`` is one too many and refused.

**Replying from shared mailboxes (ADR-SEC-002 amendment b).** When the reader reads shared
mailboxes (``shared_read``), the **owner** may add the sender with "Also reply from shared
mailboxes" (the same owner-only operation, the passkey signing ``...:sender:shared``). The
sender's sign-in then asks for the send scopes and delegated ``Mail.Send.Shared``; the grant
must equal exactly that set, both ways, and the sender row remembers the choice
(``shared_send``) for every refresh. Without the tick ``Mail.Send.Shared`` is one too many.

Access tokens live in memory for one call and are never logged; the policy layer
never talks to the network or the vault itself (all handed in).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from functools import partial
from typing import Literal, Protocol
from uuid import UUID, uuid4

from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy.access import Channel, Operation, authorize
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.connections import ENVIRONMENT, AttemptLimiter, Sealer
from agentzaaheen.core.policy.custom_mcp import StepUp
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.principal import Principal
from agentzaaheen.core.registry.connectors import OAUTH_SLOTS, ConnectSpec
from agentzaaheen.core.sdk import SourceError, get_logger, say
from agentzaaheen.core.sdk.email import (
    ScopeVerdict,
    TokenAnswer,
    TokenGrant,
    asked_scopes,
    compared_scopes,
    judge_grant,
    microsoft_tenant,
)
from agentzaaheen.core.sdk.email_send import id_token_email, sender_scopes, shared_send_offered
from agentzaaheen.core.store import ConnectionRow, Connections, Database, SlotKey
from agentzaaheen.core.store.db import Connection
from agentzaaheen.core.store.email import EmailMessages, Mailboxes, MailboxRow, start_in
from agentzaaheen.core.store.email_sends import EmailSenders, SenderRow, stop_sender_in
from agentzaaheen.core.store.email_triage import EmailTriageRows

STATE_TTL = timedelta(minutes=10)
MAX_PENDING = 32
REFRESH_SLOT, SECRET_SLOT = OAUTH_SLOTS
# A refresh token does not end while it is used; the date is a yearly "check this connection" reminder.
TOKEN_DAYS = 365
CALLBACK_PATH = "/api/oauth/callback"
GOOGLE_CLIENT_ID = re.compile(r"^[0-9]{1,30}-[a-z0-9]{8,64}\.apps\.googleusercontent\.com$")
# A Microsoft Entra app's "Application (client) ID": a GUID.
MICROSOFT_CLIENT_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
MICROSOFT = "microsoft"
DEFAULT_TENANT = "common"
MIN_SECRET, MAX_SECRET = 10, 200
_HASH_CHARS = 16
_VERIFIER_BYTES = 64  # 86 characters: within PKCE's 43 to 128
_STATE_BYTES = 32
_WORKING = frozenset({"live", "failing", "refused_now_writes"})
READ_PASSED = ("probe.read.passed", "probe.read.http_200")
UNKNOWN = "unknown"  # the connector of a sign-in coming back that matches nothing here
# Why the mailbox reader stopped a connection (its last read code): the card shows each in plain words.
RECONNECT_CODE = "email.reconnect_needed"
WIDENED_CODE = "email.scopes_widened"

type Opener = Callable[[SlotKey], Awaitable[SecretStr | None]]


class OAuthVerdict(StrEnum):
    """What happened to one step of an OAuth connect. Safe to log, audit and show."""

    DONE = "connections.done"
    STARTED = "connections.oauth_started"
    NOT_ALLOWED = "connections.not_allowed"
    RATE_LIMITED = "connections.rate_limited"
    UNKNOWN_CONNECTOR = "connections.unknown_connector"
    NOT_FOR_PROJECT = "connections.not_for_project"
    NO_VAULT = "connections.no_vault"
    BAD_CLIENT = "connections.oauth_bad_client"
    ALREADY_CONNECTED = "connections.already_connected"
    NOT_CONNECTED = "connections.not_connected"
    NEEDS_PASSKEY = "connections.needs_passkey"
    PASSKEY_FAILED = "connections.passkey_failed"
    BUSY = "connections.oauth_busy"
    BAD_STATE = "connections.oauth_bad_state"
    DECLINED = "connections.oauth_declined"
    TOKEN_REFUSED = "connections.oauth_token_refused"  # noqa: S105  # nosec B105  # a code, not a secret
    SCOPES_EXTRA = "connections.oauth_scopes_extra"
    SCOPES_MISSING = "connections.oauth_scopes_missing"
    NO_REFRESH_TOKEN = "connections.oauth_no_refresh_token"  # noqa: S105  # nosec B105  # a code
    READ_FAILED = "connections.oauth_read_failed"
    # The sender beside a reader (ADR-SEC-002 rule 1).
    SENDER_STARTED = "connections.sender_started"
    SENDER_DONE = "connections.sender_done"
    SENDER_NEEDS_READER = "connections.sender_needs_reader"
    SENDER_ALREADY = "connections.sender_already_connected"
    SENDER_NOT_CONNECTED = "connections.sender_not_connected"
    SENDER_SCOPES_EXTRA = "connections.sender_scopes_extra"
    SENDER_SCOPES_MISSING = "connections.sender_scopes_missing"
    SENDER_NO_ADDRESS = "connections.sender_no_address"
    SENDER_MISMATCH = "email.sender_mismatch"
    # "Also read shared mailboxes" was ticked for a service that has no such choice (ADR-SEC-020).
    SHARED_NOT_OFFERED = "connections.shared_not_offered"
    # "Also reply from shared mailboxes" (ADR-SEC-002 amendment b): a service with no such choice, or a reader
    # that does not read shared mailboxes.
    SHARED_SEND_NOT_OFFERED = "connections.shared_send_not_offered"
    SHARED_SEND_NEEDS_READ = "connections.shared_send_needs_read"
    # The sender's client id is the reader's own (ADR-SEC-002 amendment c): one app for both breaks both.
    SENDER_SAME_APP = "connections.sender_same_app"


SAYS: dict[OAuthVerdict, str] = {
    OAuthVerdict.DONE: "Connected. Its first emails are read within a few minutes; only counts are shown.",
    OAuthVerdict.STARTED: "Sign in at Google and allow read-only access. You come back here afterwards.",
    OAuthVerdict.NOT_ALLOWED: "Only an admin or the owner, signed in on the dashboard, can do this.",
    OAuthVerdict.RATE_LIMITED: "There were 5 tries in the last 10 minutes. Wait a few minutes, then try "
    "again.",
    OAuthVerdict.UNKNOWN_CONNECTOR: "That service cannot be connected from the dashboard.",
    OAuthVerdict.NOT_FOR_PROJECT: "That service is not offered for this project.",
    OAuthVerdict.NO_VAULT: "It cannot be saved right now: the vault or Windows Hello is not set up here.",
    OAuthVerdict.BAD_CLIENT: "That client ID or secret does not look right. Copy both again from Google "
    "Cloud's Credentials page (the client ID ends .apps.googleusercontent.com).",
    OAuthVerdict.ALREADY_CONNECTED: "This mailbox is already connected to this project. Disconnect it first "
    "to connect another.",
    OAuthVerdict.NOT_CONNECTED: "This service is not connected to this project.",
    OAuthVerdict.NEEDS_PASSKEY: "Confirm with Windows Hello to continue.",
    OAuthVerdict.PASSKEY_FAILED: "Windows Hello did not confirm this exact change, so nothing was started.",
    OAuthVerdict.BUSY: "Too many sign-ins are waiting. Try again in a few minutes.",
    OAuthVerdict.BAD_STATE: "This sign-in is not one this page started, was already used, or took longer "
    "than 10 minutes, so nothing was saved. Start again from Connect.",
    OAuthVerdict.DECLINED: "Google did not give access (the sign-in was cancelled or refused), so nothing "
    "was saved.",
    OAuthVerdict.TOKEN_REFUSED: "Google refused to finish the sign-in, so nothing was saved. Check the "
    "client secret and that the redirect address in Google Cloud matches the one shown, then start again.",
    OAuthVerdict.SCOPES_EXTRA: "Google gave more access than read-only (another scope was ticked), so "
    "nothing was saved and that access was cancelled at Google. Allow only gmail.readonly, then connect "
    "again.",
    OAuthVerdict.SCOPES_MISSING: "Google did not give read access to the mailbox (the box was unticked), "
    "so nothing was saved. Connect again and allow reading your email.",
    OAuthVerdict.NO_REFRESH_TOKEN: "Google gave no lasting access, so nothing was saved. Remove Agent "
    "Zaaheen under your Google account's third-party access, then connect again.",
    OAuthVerdict.READ_FAILED: "The mailbox could not be read with this access (is the Gmail API enabled in "
    "your project?), so nothing was saved and the access was cancelled at Google.",
    OAuthVerdict.SENDER_STARTED: "Sign in at Google with the same mailbox and allow sending only. You come "
    "back here afterwards.",
    OAuthVerdict.SENDER_DONE: "Sending is connected. A reply leaves only when an owner or admin approves "
    "that exact email with their passkey.",
    OAuthVerdict.SENDER_NEEDS_READER: "Connect the mailbox for reading first: a sender is only ever added "
    "beside a working reader.",
    OAuthVerdict.SENDER_ALREADY: "Sending is already connected for this mailbox. Disconnect it first to "
    "connect it again.",
    OAuthVerdict.SENDER_NOT_CONNECTED: "Sending is not connected for this mailbox.",
    OAuthVerdict.SENDER_SCOPES_EXTRA: "Google gave more than sending (another scope was ticked), so nothing "
    "was saved and that access was cancelled at Google. Use the sender's own OAuth client (never the "
    "reader's), allow only gmail.send (and your email address), then add the sender again.",
    OAuthVerdict.SENDER_SCOPES_MISSING: "Google did not give sending access (gmail.send was not allowed), so "
    "nothing was saved. Add gmail.send to your OAuth consent screen's data access, then add the sender "
    "again with its own OAuth client.",
    OAuthVerdict.SENDER_NO_ADDRESS: "Google did not say which address signed in (allow your email address "
    "too), so nothing was saved.",
    OAuthVerdict.SENDER_MISMATCH: "You signed in with a different mailbox from the one being read, so "
    "nothing was saved. Sign in with the same mailbox: replies must come from the address the emails "
    "came to.",
    OAuthVerdict.SHARED_NOT_OFFERED: "This service cannot read shared mailboxes, so nothing was started. "
    "Connect it without 'Also read shared mailboxes'.",
    OAuthVerdict.SHARED_SEND_NOT_OFFERED: "This service cannot reply from shared mailboxes, so nothing was "
    "started. Add the sender without 'Also reply from shared mailboxes'.",
    OAuthVerdict.SHARED_SEND_NEEDS_READ: "Replying from shared mailboxes needs the mailbox connected with "
    "'Also read shared mailboxes' first, so nothing was saved. Reconnect it with that ticked, then add the "
    "sender again.",
    OAuthVerdict.SENDER_SAME_APP: "Use a separate app for sending: one app for reading and sending breaks "
    "both. See the set-up guide.",
}
# Where a person removes an app's access themselves, checked 19 Dec 2026 against the providers' own help
# pages: Microsoft Support "Edit or revoke application permissions in the My Apps portal" (work or school
# accounts); microsoft.com/consent, which goes to account.live.com/consent/Manage (personal Microsoft
# accounts); Google Account Help "Manage connections between your Google Account and third parties".
MICROSOFT_WORK_APPS = "https://myapplications.microsoft.com/"
MICROSOFT_PERSONAL_APPS = "https://account.live.com/consent/Manage"
GOOGLE_APPS = "https://myaccount.google.com/connections"
# How taking a sender's grant away at the provider went (logged and audited; never the token).
REVOKED = "revoked"  # the provider confirmed it
NOT_REVOKED = "not_revoked"  # the provider said no, or did not answer: the token is deleted all the same
NO_REVOKE_CALL = "no_revoke_call"  # Microsoft: an app cannot revoke its own grant; the person removes it
READER_APP = "reader_app"  # a sender on the reader's app (before amendment c): revoking would end reading too
NO_TOKEN = "no_token"  # noqa: S105  # nosec B105  # an outcome code: nothing in the vault to revoke
REVOKE_CODES = frozenset({REVOKED, NOT_REVOKED, NO_REVOKE_CALL, READER_APP, NO_TOKEN})
_STOPPED = "Done. Nothing can be sent from this mailbox now."
SENDER_GONE_SAYS: dict[str, str] = {
    REVOKED: f"{_STOPPED} Google no longer lists the sender app's access to your account.",
    NOT_REVOKED: f"{_STOPPED} Google did not confirm removing the sender app's access, so remove it yourself "
    f"at {GOOGLE_APPS}.",
    NO_TOKEN: f"{_STOPPED} If Google still lists the sender app's access, remove it at {GOOGLE_APPS}.",
    NO_REVOKE_CALL: f"{_STOPPED} Microsoft still lists the sender app's access until you remove it yourself: "
    f"a work or school account at {MICROSOFT_WORK_APPS}, a personal account at {MICROSOFT_PERSONAL_APPS}.",
    READER_APP: f"{_STOPPED} The sender used the reader's app, so its access stays listed at the provider "
    "(removing it there would stop reading too).",
}
_SCOPE_REFUSALS = {
    ScopeVerdict.EXTRA: OAuthVerdict.SCOPES_EXTRA,
    ScopeVerdict.MISSING: OAuthVerdict.SCOPES_MISSING,
}
# Where the words differ for Microsoft (Outlook, E2): every other verdict says the same for both.
_REMOVE_ACCESS = (
    f"remove the app's access to your account (work or school account: {MICROSOFT_WORK_APPS}; personal "
    f"account: {MICROSOFT_PERSONAL_APPS})"
)
MICROSOFT_SAYS: dict[OAuthVerdict, str] = {
    OAuthVerdict.STARTED: "Sign in at Microsoft and allow read-only access. You come back here afterwards.",
    OAuthVerdict.BAD_CLIENT: "That client ID, secret or directory does not look right. Copy the "
    "Application (client) ID and a client secret's Value again from your app in Microsoft Entra; the "
    "directory is common, organizations, consumers, your Directory (tenant) ID or your domain.",
    OAuthVerdict.DECLINED: "Microsoft did not give access (the sign-in was cancelled or refused, or your "
    "organisation needs an admin to approve the app), so nothing was saved.",
    OAuthVerdict.TOKEN_REFUSED: "Microsoft refused to finish the sign-in, so nothing was saved. Check the "
    "client secret's Value (not its ID), the directory, and that the app's Web redirect URI matches the one "
    "shown, then start again.",
    OAuthVerdict.SCOPES_EXTRA: "Microsoft gave more access than asked for (the app has another permission, "
    "such as Mail.ReadWrite or Mail.Send), so nothing was saved. Leave only Mail.Read, User.Read and "
    f"offline_access on the app, {_REMOVE_ACCESS}, then connect again. If the extra one is Mail.Read.Shared "
    "and you want shared mailboxes read, connect again with 'Also read shared mailboxes' ticked.",
    OAuthVerdict.SCOPES_MISSING: "Microsoft did not give all the read access asked for, so nothing was "
    "saved. Add the delegated permissions Mail.Read, User.Read and offline_access to the app (and "
    "Mail.Read.Shared if you ticked 'Also read shared mailboxes'), then connect again.",
    OAuthVerdict.NO_REFRESH_TOKEN: "Microsoft gave no lasting access (offline_access was not allowed), so "
    "nothing was saved. Add the delegated permission offline_access to the app, then connect again.",
    OAuthVerdict.READ_FAILED: "The mailbox could not be read with this access (does this account have an "
    f"Outlook mailbox?), so nothing was saved. To be safe, {_REMOVE_ACCESS}.",
    OAuthVerdict.SENDER_STARTED: "Sign in at Microsoft with the same mailbox and allow sending only. You "
    "come back here afterwards.",
    OAuthVerdict.SENDER_SCOPES_EXTRA: "Microsoft gave more than sending (the sender's app has another "
    "permission), so nothing was saved. Use a second app registration for sending, never the reader's: it "
    "may hold only Mail.Send, User.Read and offline_access (and Mail.Send.Shared only with 'Also reply from "
    "shared mailboxes' ticked). If the extra one is Mail.Send.Shared and you want replies from shared "
    "mailboxes, add the sender again with that ticked.",
    OAuthVerdict.SENDER_SCOPES_MISSING: "Microsoft did not give all the sending access asked for, so nothing "
    "was saved. Add the delegated permission Mail.Send to the sender's app (and Mail.Send.Shared if you "
    "ticked 'Also reply from shared mailboxes'; an admin may need to grant it), then add the sender again.",
    OAuthVerdict.SENDER_NO_ADDRESS: "Microsoft did not say which address signed in, so nothing was saved.",
}
# Microsoft's own reason for a refused sign-in (the AADSTS number in its error_description), in plain words.
# Only the number travels (the description is Microsoft's free text, never shown or logged); an unknown number
# is named so the person can look it up.
MICROSOFT_REASON = re.compile(r"^AADSTS\d{4,9}$")
MICROSOFT_REASONS: dict[str, str] = {
    "AADSTS9002331": "Microsoft says this app is set up for personal Microsoft accounts only. For a work "
    "mailbox use an app registered in your organisation's own directory (and its client ID), or change the "
    "app's supported account types.",
    "AADSTS50194": "Microsoft says this app belongs to one organisation only. Set the directory to your "
    "Directory (tenant) ID or your domain instead of common, then connect again.",
    "AADSTS50020": "Microsoft says this account is not in the app's directory. Sign in with an account of "
    "that organisation, or set the directory to the account's own organisation.",
    "AADSTS700016": "Microsoft could not find this client ID in the directory. Check the Application "
    "(client) ID and the directory, then connect again.",
    "AADSTS50011": "Microsoft says the redirect address does not match. Add the redirect URI shown here to "
    "the app's Web platform exactly, then connect again.",
    "AADSTS65001": "Microsoft says the access was not allowed yet. Sign in again and click Accept, or ask an "
    "admin to grant consent for the app.",
    "AADSTS65004": "The access request was declined at Microsoft. Connect again and click Accept.",
    "AADSTS90094": "Microsoft says an admin must approve this app first. Ask an admin to grant consent for "
    "the app in Microsoft Entra, then connect again.",
    "AADSTS90095": "Microsoft says an admin must approve this app first. Ask an admin to grant consent for "
    "the app in Microsoft Entra, then connect again.",
    "AADSTS70011": "Microsoft refused one of the permissions asked for. Check the app has the delegated "
    "permissions listed here (and the directory is right for them), then connect again.",
    "AADSTS50105": "Microsoft says this account is not assigned to the app. Ask an admin to assign it in "
    "Enterprise applications, then connect again.",
}


def microsoft_reason(reason: str | None) -> str | None:
    """Microsoft's reason in plain words: known numbers explained, others named; None without one."""
    if reason is None or MICROSOFT_REASON.match(reason) is None:
        return None
    named = f"Microsoft's own reason code is {reason} (look it up on Microsoft Learn)."
    return MICROSOFT_REASONS.get(reason, named)


# The sender's own proof refuses with its own words (the reader's say "read-only").
_SENDER_SCOPE_REFUSALS = {
    ScopeVerdict.EXTRA: OAuthVerdict.SENDER_SCOPES_EXTRA,
    ScopeVerdict.MISSING: OAuthVerdict.SENDER_SCOPES_MISSING,
}
READER, SENDER = "reader", "sender"
SENDER_DISCONNECTED = "email.sender_disconnected"
SENDER_SLOT = "oauth_sender"  # the sender's refresh token, sealed beside the reader's (ADR-SEC-002 rule 1)
# The sender app's own client secret (ADR-SEC-002 amendment c): a slot's name, not a secret.
SENDER_SECRET_SLOT = "oauth_sender_secret"  # noqa: S105  # nosec B105
SENDER_SLOTS = (SENDER_SLOT, SENDER_SECRET_SLOT)


def says(verdict: OAuthVerdict, provider: str | None) -> str:
    """A verdict in plain words for one provider (Google's words unless Microsoft's differ)."""
    if provider == MICROSOFT and verdict in MICROSOFT_SAYS:
        return MICROSOFT_SAYS[verdict]
    return SAYS[verdict]


class OAuthProvider(Protocol):
    """A provider's fixed sign-in and token calls (``core.net.google`` in real use)."""

    def authorize_url(
        self, *, client_id: str, redirect_uri: str, scopes: frozenset[str], state: str, challenge: str
    ) -> str:
        """The sign-in page for the customer's browser."""
        ...

    async def exchange(  # each part of the code exchange, named
        self,
        *,
        client_id: str,
        client_secret: SecretStr,
        code: SecretStr,
        verifier: SecretStr,
        redirect_uri: str,
    ) -> TokenAnswer:
        """Swap the one-time code and its PKCE verifier for tokens."""
        ...

    async def refresh(
        self, *, client_id: str, client_secret: SecretStr, refresh_token: SecretStr
    ) -> TokenAnswer:
        """A fresh access token from a refresh token."""
        ...

    async def revoke(self, token: SecretStr) -> bool:
        """Revoke a token's grant at the provider; False if it said no."""
        ...


class MailboxFacts(Protocol):
    """What the read probe learns: the mailbox's address and its newest history id."""

    @property
    def address(self) -> str:
        """The mailbox's own address."""
        ...

    @property
    def history_id(self) -> str | None:
        """Where the poller starts reading (Gmail); ``None`` where a state token is used (Outlook)."""
        ...


class MailboxProbe(Protocol):
    """The read probe's two GETs with an access token (``core.net.gmail.GmailClient`` in real use)."""

    async def profile(self, token: SecretStr) -> MailboxFacts:
        """The mailbox's address and newest history id."""
        ...

    async def any_message(self, token: SecretStr) -> int:
        """How many message ids one listing of at most one gives."""
        ...


@dataclass(frozen=True)
class OAuthPlan:
    """One sign-in connector: its manifest block, its provider's calls and its read probe."""

    connector: str
    spec: ConnectSpec
    provider: OAuthProvider = field(repr=False)
    mailbox: MailboxProbe = field(repr=False)
    # For a provider whose addresses name the customer's directory (Microsoft): its calls for one directory.
    tenants: Callable[[str], OAuthProvider] | None = field(default=None, repr=False)

    @property
    def scopes(self) -> frozenset[str]:
        """What a granted token must hold, exactly."""
        if self.spec.oauth is None:  # pragma: no cover  # the wiring makes a plan only from an oauth block
            raise ValueError("not a sign-in connector")
        return self.spec.oauth.scopes

    @property
    def shared_scopes(self) -> frozenset[str]:
        """What "Also read shared mailboxes" adds (ADR-SEC-020); empty when the manifest offers none."""
        return frozenset() if self.spec.oauth is None else self.spec.oauth.shared

    def scopes_for(self, shared: bool) -> frozenset[str]:
        """What a granted token must hold, exactly, with or without the shared-mailbox choice."""
        return asked_scopes(self.scopes, self.shared_scopes, opted_in=shared)

    @property
    def provider_name(self) -> str:
        """``google`` or ``microsoft``: how its scopes are compared and its words chosen."""
        return "google" if self.spec.oauth is None else self.spec.oauth.provider

    def provider_for(self, tenant: object) -> OAuthProvider:
        """The provider's calls for one directory (or the plain ones, for a provider with none)."""
        if self.tenants is None or not isinstance(tenant, str):
            return self.provider
        return self.tenants(tenant)


type OAuthPlans = Callable[[str], OAuthPlan | None]


def _short(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:_HASH_CHARS]


def oauth_purpose(  # noqa: PLR0913  # what the touch signs: each part of the sign-in, named
    workspace_id: UUID,
    connector: str,
    client_id: str,
    client_secret: SecretStr,
    tenant: str | None = None,
    *,
    shared: bool = False,
) -> str:
    """What Windows Hello signs to start a sign-in: this client (in this directory), connector and project.

    For Microsoft the directory is signed too: ``{directory}/{client id}`` is hashed in the client id's place.
    The owner's "Also read shared mailboxes" is signed as ``:shared`` at the end (ADR-SEC-020).
    """
    secret = _short(client_secret.get_secret_value())
    client = client_id if tenant is None else f"{tenant}/{client_id}"
    purpose = f"step:conn:{workspace_id}:{connector}:{_short(client)}:{secret}:oauth"
    return f"{purpose}:shared" if shared else purpose


def sender_purpose(  # noqa: PLR0913  # what the touch signs: each part of the sender's sign-in, named
    workspace_id: UUID,
    connector: str,
    client_id: str,
    client_secret: SecretStr,
    tenant: str | None = None,
    *,
    shared: bool = False,
) -> str:
    """What Windows Hello signs to add a sender beside a reader: this project, connector and the sender's app.

    The sender signs in with its own OAuth app (ADR-SEC-002 amendment c): its client id (in its directory, for
    Microsoft) and a hash of its secret are signed, as for a reader, and ``:sender`` marks what the touch
    allows. The owner's "Also reply from shared mailboxes" is signed as ``:shared`` at the end (amendment b).
    """
    secret = _short(client_secret.get_secret_value())
    client = client_id if tenant is None else f"{tenant}/{client_id}"
    purpose = f"step:conn:{workspace_id}:{connector}:{_short(client)}:{secret}:sender"
    return f"{purpose}:shared" if shared else purpose


def session_binding(session_token: str | None) -> str:
    """A browser session as a sign-in is bound to it: a hash of its cookie, never the cookie itself."""
    return hashlib.sha256(f"oauth-binding:{session_token or ''}".encode()).hexdigest()


def pkce_pair() -> tuple[SecretStr, str]:
    """A fresh PKCE verifier (secret, kept until the code comes back) and its S256 challenge."""
    verifier = secrets.token_urlsafe(_VERIFIER_BYTES)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return SecretStr(verifier), base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def client_problem(client_id: str, client_secret: SecretStr, provider: str = "google") -> str | None:
    """Why a pasted client id or secret cannot be right for ``provider`` (never quoting them), or ``None``."""
    if provider == MICROSOFT:
        if not MICROSOFT_CLIENT_ID.fullmatch(client_id):
            return "the client ID should be the app's Application (client) ID, a GUID"
    elif not GOOGLE_CLIENT_ID.fullmatch(client_id):
        return "the client ID should end .apps.googleusercontent.com"
    raw = client_secret.get_secret_value()
    if not MIN_SECRET <= len(raw) <= MAX_SECRET or not raw.isascii() or not raw.isprintable() or " " in raw:
        return "the client secret should be one line with no spaces"
    return None


def _directory(provider: str, tenant: str | None) -> str | Literal[False] | None:
    """Microsoft's directory as checked (``common`` when none was typed); ``None`` for Google; False if wrong.

    Google has no directory, so one sent with a Google client is refused, never ignored.
    """
    if provider == MICROSOFT:
        return microsoft_tenant(tenant or DEFAULT_TENANT) or False
    return False if tenant else None


@dataclass(frozen=True)
class Pending:
    """One sign-in in flight: everything the way back must match, and the secrets it needs (memory only)."""

    tenant_id: UUID
    workspace_id: UUID
    connector: str
    actor: str
    binding: str
    client_id: str
    client_secret: SecretStr = field(repr=False)
    verifier: SecretStr = field(repr=False)
    redirect_uri: str = ""
    signed_at: datetime | None = None
    expires_at: datetime | None = None
    tenant: str | None = None  # the Microsoft directory signed with the client (None for Google)
    role: Literal["reader", "sender"] = "reader"  # a sender is added beside a live reader (ADR-SEC-002)
    # The owner's "Also read shared mailboxes" (ADR-SEC-020) for a reader, or "Also reply from shared
    # mailboxes" (ADR-SEC-002 amendment b) for a sender: signed with the start.
    shared: bool = False


class OAuthStates:
    """The sign-ins in flight, by the hash of their state: single use, :data:`STATE_TTL` long, in memory.

    Shared by every workspace's control, so the limit of sign-ins waiting is the app's.
    """

    def __init__(self, ttl: timedelta = STATE_TTL, limit: int = MAX_PENDING) -> None:
        self._ttl = ttl
        self._limit = limit
        self._pending: dict[str, Pending] = {}

    def _drop_old(self, now: datetime) -> None:
        for key, pending in list(self._pending.items()):
            if pending.expires_at is None or pending.expires_at <= now:
                del self._pending[key]

    def put(self, pending: Pending, now: datetime) -> str | None:
        """Keep ``pending`` under a new random state; the state, or ``None`` when too many are waiting."""
        self._drop_old(now)
        if len(self._pending) >= self._limit:
            return None
        state = secrets.token_urlsafe(_STATE_BYTES)
        self._pending[_short(state)] = replace(pending, expires_at=now + self._ttl)  # the clock starts now
        return state

    def workspace_of(self, state: str, now: datetime) -> UUID | None:
        """Which workspace a live sign-in is for (not used up by asking), or ``None``."""
        found = self._pending.get(_short(state))
        if found is None or found.expires_at is None or found.expires_at <= now:
            return None
        return found.workspace_id

    def take(self, state: str, now: datetime) -> Pending | None:
        """The sign-in for ``state``, used up whatever happens next; ``None`` if unknown or expired."""
        found = self._pending.pop(_short(state), None)
        if found is None or found.expires_at is None or found.expires_at <= now:
            return None
        return found


@dataclass(frozen=True)
class OAuthOutcome:
    """What a step came to, in plain words; ``url`` is Google's sign-in page once a sign-in started."""

    verdict: OAuthVerdict
    says: str
    url: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class MailStatus:
    """A connected mailbox as its card shows it: counts only, never an email's words."""

    connector: str
    address: str | None
    read_since: int
    last_poll_at: datetime | None
    last_poll_code: str | None
    # How many emails got each class (L0-L4) since the same time (ADR-045 E3): counts only.
    classes: dict[str, int] = field(default_factory=dict)
    # Its sender beside the reader (ADR-SEC-002): its status and last check's code; None: never connected.
    sender_status: str | None = None
    sender_check_code: str | None = None
    # Whether the reader reads shared mailboxes (ADR-SEC-020) and its sender may reply from them (ADR-SEC-002
    # amendment b): the card offers "Also reply from shared mailboxes" only with the first.
    shared_read: bool = False
    sender_shared: bool = False


class OAuthControl:
    """One workspace's sign-in connections: start, finish, disconnect, remove, and the card's counts."""

    def __init__(  # noqa: PLR0913  # the store, where, and each part handed in
        self,
        db: Database,
        tenant_id: UUID,
        workspace_id: UUID,
        *,
        project: str,
        plans: OAuthPlans,
        states: OAuthStates,
        limiter: AttemptLimiter,
        sealer: Sealer | None,
        passkeys: StepUp | None,
        opener: Opener,
    ) -> None:
        self._scope = db.scoped(tenant_id, workspace_id)
        self._connections = Connections(self._scope)
        self._ledger = Ledger(db, tenant_id)
        self._tenant = tenant_id
        self._workspace = workspace_id
        self._project = project
        self._plans = plans
        self._states = states
        self._limiter = limiter
        self._sealer = sealer
        self._passkeys = passkeys
        self._opener = opener
        self._log = get_logger("agentzaaheen.email")

    @property
    def workspace_id(self) -> UUID:
        """The workspace this control works in."""
        return self._workspace

    # ---- the card

    async def mail_status(self, rows: Sequence[ConnectionRow], since: datetime) -> dict[str, MailStatus]:
        """Each sign-in connection's mailbox by connector: address, emails read since ``since``, last poll."""
        out: dict[str, MailStatus] = {}
        for row in rows:
            if self._plans(row.connector) is None or row.status == "removed":
                continue
            mailbox: MailboxRow | None = await Mailboxes(self._scope).get(row.connector)
            count = await EmailMessages(self._scope).read_since(row.connector, since)
            classes = await EmailTriageRows(self._scope).counts(since, row.connector)
            sender = await EmailSenders(self._scope).get(row.connector) if mailbox is not None else None
            out[row.connector] = MailStatus(
                connector=row.connector,
                address=None if mailbox is None else mailbox.address,
                read_since=count,
                last_poll_at=None if mailbox is None else mailbox.last_poll_at,
                last_poll_code=None if mailbox is None else mailbox.last_poll_code,
                classes=classes,
                sender_status=None if sender is None else sender.status,
                sender_check_code=None if sender is None else sender.last_check_code,
                shared_read=mailbox is not None and mailbox.shared_read,
                sender_shared=sender is not None and sender.shared_send,
            )
        return out

    # ---- start

    async def start_options(
        self,
        connector: str,
        client_id: str,
        client_secret: SecretStr,
        *,
        tenant: str | None = None,
        shared: bool = False,
    ) -> dict[str, object]:
        """Options for Windows Hello to sign starting a sign-in with exactly this client, if allowed."""
        checked = await self._checked(connector, client_id, client_secret, tenant, shared=shared)
        if isinstance(checked, OAuthVerdict):
            raise PasskeyError(checked.value)
        if self._passkeys is None or self._sealer is None:
            raise PasskeyError(OAuthVerdict.NO_VAULT.value)
        return await self._passkeys.step_up_options(
            oauth_purpose(self._workspace, connector, client_id, client_secret, checked[1], shared=shared)
        )

    async def start(  # noqa: PLR0911, PLR0913  # one return per reason; the client, the signature, who, where
        self,
        connector: str,
        client_id: str,
        client_secret: SecretStr,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        channel: Channel,
        now: datetime,
        redirect_uri: str,
        binding: str,
        tenant: str | None = None,
        shared: bool = False,
    ) -> OAuthOutcome:
        """Start a sign-in once Windows Hello signed it: the provider's page to send the browser to.

        ``shared``: the owner's "Also read shared mailboxes" (ADR-SEC-020); the owner's alone.
        """
        action, actor = "connections.oauth_start", principal.actor
        if not self._may_start(principal, channel, now, now, shared=shared):
            return await self._refused(action, OAuthVerdict.NOT_ALLOWED, actor, connector, now)
        if credential is None:
            return OAuthOutcome(OAuthVerdict.NEEDS_PASSKEY, SAYS[OAuthVerdict.NEEDS_PASSKEY])
        if not self._limiter.allow(self._tenant, now):
            return await self._refused(action, OAuthVerdict.RATE_LIMITED, actor, connector, now)
        checked = await self._checked(connector, client_id, client_secret, tenant, shared=shared)
        if isinstance(checked, OAuthVerdict):
            return await self._refused(action, checked, actor, connector, now)
        plan, directory = checked
        if self._passkeys is None or self._sealer is None:
            return await self._refused(action, OAuthVerdict.NO_VAULT, actor, connector, now)
        purpose = oauth_purpose(
            self._workspace, connector, client_id, client_secret, directory, shared=shared
        )
        signed = await self._passkeys.step_up(purpose, credential, by=principal)
        if signed is None:
            return await self._refused(action, OAuthVerdict.PASSKEY_FAILED, actor, connector, now)
        # The signature itself must be fresh now (a passkey service with a stale clock is refused). It was
        # made after this request began, so it is judged at the later of the two: never "in the future".
        if not self._may_start(principal, channel, signed, max(now, signed), shared=shared):
            return await self._refused(action, OAuthVerdict.NOT_ALLOWED, actor, connector, now)
        verifier, challenge = pkce_pair()
        pending = Pending(
            tenant_id=self._tenant, workspace_id=self._workspace, connector=connector, actor=actor,
            binding=binding, client_id=client_id, client_secret=client_secret, verifier=verifier,
            redirect_uri=redirect_uri, signed_at=signed, tenant=directory, shared=shared,
        )  # fmt: skip
        state = self._states.put(pending, now)
        if state is None:
            return await self._refused(action, OAuthVerdict.BUSY, actor, connector, now)
        url = plan.provider_for(directory).authorize_url(
            client_id=client_id,
            redirect_uri=redirect_uri,
            scopes=plan.scopes_for(shared),
            state=state,
            challenge=challenge,
        )
        await self._audit(action, OAuthVerdict.STARTED, actor, connector, now, shared=shared)
        say(self._log, "email_oauth_started", source=connector, project=self._project, actor=actor)
        return OAuthOutcome(OAuthVerdict.STARTED, says(OAuthVerdict.STARTED, plan.provider_name), url)

    def _may_start(
        self, principal: Principal, channel: Channel, signed: datetime, now: datetime, *, shared: bool
    ) -> bool:
        """Connecting is an admin's with a passkey; "Also read shared mailboxes" is the owner's too."""
        operations = [Operation.CONNECT_CONNECTOR]
        if shared:
            operations.append(Operation.ADD_SHARED_MAILBOX)
        return all(
            authorize(principal.role, op, channel, step_up_at=signed, now=now).allowed for op in operations
        )

    async def _checked(
        self, connector: str, client_id: str, client_secret: SecretStr, tenant: str | None, *, shared: bool
    ) -> tuple[OAuthPlan, str | None] | OAuthVerdict:
        """The plan and its directory (``None`` for Google), or why not; before anything is sent."""
        plan = self._plans(connector)
        if plan is None or plan.connector != connector or plan.spec.oauth is None:
            return OAuthVerdict.UNKNOWN_CONNECTOR
        if plan.spec.applies_to != "any" and self._project not in plan.spec.applies_to:
            return OAuthVerdict.NOT_FOR_PROJECT
        if shared and not plan.shared_scopes:
            return OAuthVerdict.SHARED_NOT_OFFERED
        directory = _directory(plan.provider_name, tenant)
        if client_problem(client_id, client_secret, plan.provider_name) is not None or directory is False:
            return OAuthVerdict.BAD_CLIENT
        row = await self._connections.get(connector)
        if row is not None and row.status == "live":
            return OAuthVerdict.ALREADY_CONNECTED
        return plan, directory

    # ---- finish

    async def finish(  # noqa: PLR0911, PLR0913  # one return per reason; what came back, who, where, when
        self,
        state: str,
        code: SecretStr | None,
        error: str | None,
        *,
        principal: Principal,
        channel: Channel,
        now: datetime,
        binding: str,
        reason: str | None = None,
    ) -> OAuthOutcome:
        """Finish a sign-in that came back from Google: prove it, then seal and connect (or refuse).

        ``reason`` is Microsoft's AADSTS number when it refused the sign-in: logged, audited and explained.
        """
        action, actor = "connections.oauth_finish", principal.actor
        if not authorize(
            principal.role, Operation.CONNECT_CONNECTOR, channel, step_up_at=now, now=now
        ).allowed:
            return await self._refused(action, OAuthVerdict.NOT_ALLOWED, actor, UNKNOWN, now)
        pending = self._states.take(state, now)
        if pending is None or not self._ours(pending, actor, binding):
            return await self._refused(action, OAuthVerdict.BAD_STATE, actor, UNKNOWN, now)
        connector = pending.connector
        operation = Operation.CONNECT_EMAIL_SENDER if pending.role == SENDER else Operation.CONNECT_CONNECTOR
        if not authorize(principal.role, operation, channel, step_up_at=pending.signed_at, now=now).allowed:
            return await self._refused(action, OAuthVerdict.NOT_ALLOWED, actor, connector, now)
        # "Also read shared mailboxes" is still the owner's, with the same signature (ADR-SEC-020).
        owner = authorize(
            principal.role, Operation.ADD_SHARED_MAILBOX, channel, step_up_at=pending.signed_at, now=now
        )
        if pending.shared and not owner.allowed:
            return await self._refused(action, OAuthVerdict.NOT_ALLOWED, actor, connector, now)
        plan = self._plans(connector)
        if plan is None or self._sealer is None:
            return await self._refused(action, OAuthVerdict.UNKNOWN_CONNECTOR, actor, connector, now)
        if error is not None or code is None:
            why = reason if reason is not None and MICROSOFT_REASON.match(reason) else None
            said = ":".join(part for part in (error, why) if part) or None
            return await self._refused(
                action, OAuthVerdict.DECLINED, actor, connector, now, code=said, hint=microsoft_reason(why)
            )
        try:
            answer = await plan.provider_for(pending.tenant).exchange(
                client_id=pending.client_id, client_secret=pending.client_secret, code=code,
                verifier=pending.verifier, redirect_uri=pending.redirect_uri,
            )  # fmt: skip
        except SourceError as exc:
            return await self._refused(
                action, OAuthVerdict.TOKEN_REFUSED, actor, connector, now, code=exc.reason_code
            )
        if not isinstance(answer, TokenGrant):
            return await self._refused(
                action, OAuthVerdict.TOKEN_REFUSED, actor, connector, now, code=answer.code
            )
        if pending.role == SENDER:
            return await self._proven_sender(plan, pending, answer, actor=actor, now=now)
        return await self._proven(plan, pending, answer, actor=actor, now=now)

    def _ours(self, pending: Pending, actor: str, binding: str) -> bool:
        """Whether a sign-in coming back belongs here: this tenant and workspace, person and browser."""
        return (
            pending.tenant_id == self._tenant
            and pending.workspace_id == self._workspace
            and pending.actor == actor
            and hmac.compare_digest(pending.binding, binding)
        )

    async def _proven(
        self, plan: OAuthPlan, pending: Pending, grant: TokenGrant, *, actor: str, now: datetime
    ) -> OAuthOutcome:
        """The grant's proof: exact scopes, a lasting token, then the read probe; only then sealed."""
        action, connector = "connections.oauth_finish", plan.connector
        lasting = grant.refresh_token or grant.access_token
        provider, tenant = plan.provider_name, pending.tenant
        # Exactly what this sign-in asked for, both ways (ADR-SEC-020).
        wanted = plan.scopes_for(pending.shared)
        verdict = judge_grant(provider, wanted, grant.scopes)
        if verdict is not ScopeVerdict.EXACT:
            revoked = await self._revoke(plan, lasting, connector, tenant)
            refusal = _SCOPE_REFUSALS[verdict]
            say(self._log, "email_scope_refused", source=connector, project=self._project,
                reason=verdict.value, stage="connect")  # fmt: skip
            asked, granted = compared_scopes(provider, wanted), compared_scopes(provider, grant.scopes)
            extra, missing = len(granted - asked), len(asked - granted)
            await self._audit("email.scope_refused", refusal, actor, connector, now, scopes=verdict.value,
                              revoked=revoked, extra=extra, missing=missing,
                              shared=pending.shared)  # fmt: skip
            return OAuthOutcome(refusal, says(refusal, provider))
        if grant.refresh_token is None:
            await self._revoke(plan, grant.access_token, connector, tenant)
            return await self._refused(action, OAuthVerdict.NO_REFRESH_TOKEN, actor, connector, now)
        try:
            facts = await plan.mailbox.profile(grant.access_token)
            await plan.mailbox.any_message(grant.access_token)
        except SourceError as exc:
            await self._revoke(plan, grant.refresh_token, connector, tenant)
            return await self._refused(
                action, OAuthVerdict.READ_FAILED, actor, connector, now, code=exc.reason_code
            )
        return await self._store(plan, pending, grant.refresh_token, facts, actor=actor, now=now)

    async def _store(  # noqa: PLR0913  # what was proven, then who and when
        self,
        plan: OAuthPlan,
        pending: Pending,
        refresh: SecretStr,
        facts: MailboxFacts,
        *,
        actor: str,
        now: datetime,
    ) -> OAuthOutcome:
        """Seal both secrets, connect, start the mailbox and audit: one transaction."""
        if self._sealer is None:  # pragma: no cover  # checked before the code was swapped
            raise RuntimeError("the vault is not ready")
        connector, ends = plan.connector, now + timedelta(days=TOKEN_DAYS)
        token = self._sealer.seal(
            self._slot(connector, REFRESH_SLOT), refresh, expires_at=ends, access="read_only"
        )
        secret = self._sealer.seal(
            self._slot(connector, SECRET_SLOT), pending.client_secret, expires_at=ends, access="read_only"
        )
        draft = self._draft("email.connected", OAuthVerdict.DONE, actor, connector, now,
                            scopes=ScopeVerdict.EXACT.value, shared=pending.shared)  # fmt: skip
        then = partial(
            self._start_mailbox, connector, facts.address, now, facts.history_id, shared=pending.shared
        )
        settings = {"client_id": pending.client_id}
        if pending.tenant is not None:  # Microsoft: every refresh goes to this directory's token endpoint
            settings["tenant"] = pending.tenant
        await self._connections.connect_sealed(
            connector, key=token, more_keys=(secret,), settings=settings,
            probe_codes=[ScopeVerdict.EXACT.value, *READ_PASSED], probed_at=now, by=actor, at=now,
            audit=self._ledger.chained(draft), then=then,
        )  # fmt: skip
        say(self._log, "email_connected", source=connector, project=self._project, actor=actor)
        return OAuthOutcome(OAuthVerdict.DONE, SAYS[OAuthVerdict.DONE])

    async def _start_mailbox(  # noqa: PLR0913  # which mailbox, where reading starts, the transaction, the choice
        self,
        connector: str,
        address: str,
        since: datetime,
        history_id: str | None,
        conn: Connection,
        *,
        shared: bool,
    ) -> None:
        await start_in(conn, self._scope, connector, address=address, since=since, history_id=history_id,
                       shared_read=shared)  # fmt: skip

    async def _revoke(self, plan: OAuthPlan, token: SecretStr, connector: str, tenant: object = None) -> bool:
        """Revoke a grant at the provider, best effort: a failure is logged, never raised."""
        try:
            revoked = await plan.provider_for(tenant).revoke(token)
        except SourceError:
            revoked = False
        say(self._log, "email_token_revoked", source=connector, project=self._project,
            verdict="revoked" if revoked else "not_revoked")  # fmt: skip
        return revoked

    # ---- the sender beside a reader (ADR-SEC-002 rule 1)

    async def sender_options(  # which mailbox, then the sender app's parts, named
        self,
        connector: str,
        client_id: str,
        client_secret: SecretStr,
        *,
        tenant: str | None = None,
        shared: bool = False,
    ) -> dict[str, object]:
        """Options for Windows Hello to sign adding a sender with exactly this app, if it may be added now.

        ``shared``: the owner's "Also reply from shared mailboxes" (ADR-SEC-002 amendment b), signed too.
        """
        checked = await self._sender_checked(connector, client_id, client_secret, tenant, shared=shared)
        if isinstance(checked, OAuthVerdict):
            raise PasskeyError(checked.value)
        if self._passkeys is None or self._sealer is None:
            raise PasskeyError(OAuthVerdict.NO_VAULT.value)
        _plan, directory = checked
        return await self._passkeys.step_up_options(
            sender_purpose(self._workspace, connector, client_id, client_secret, directory, shared=shared)
        )

    async def start_sender(  # noqa: PLR0911, PLR0913  # one return per reason; the app, the signature, who, where
        self,
        connector: str,
        client_id: str,
        client_secret: SecretStr,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        channel: Channel,
        now: datetime,
        redirect_uri: str,
        binding: str,
        tenant: str | None = None,
        shared: bool = False,
    ) -> OAuthOutcome:
        """Start the sender's sign-in once Windows Hello signed it: the provider's page, to send only.

        ``client_id``, ``client_secret`` and ``tenant``: the sender's own OAuth app, never the reader's
        (ADR-SEC-002 amendment c); ``tenant`` is the reader's directory when none is typed (Microsoft).
        ``shared``: the owner's "Also reply from shared mailboxes" (ADR-SEC-002 amendment b); the owner's
        alone, only beside a reader that reads shared mailboxes; the sign-in then asks for
        ``Mail.Send.Shared`` too.
        """
        action, actor = "connections.sender_start", principal.actor
        if not self._may_add_sender(principal, channel, now, now, shared=shared):
            return await self._refused(action, OAuthVerdict.NOT_ALLOWED, actor, connector, now)
        if credential is None:
            return OAuthOutcome(OAuthVerdict.NEEDS_PASSKEY, SAYS[OAuthVerdict.NEEDS_PASSKEY])
        if not self._limiter.allow(self._tenant, now):
            return await self._refused(action, OAuthVerdict.RATE_LIMITED, actor, connector, now)
        checked = await self._sender_checked(connector, client_id, client_secret, tenant, shared=shared)
        if isinstance(checked, OAuthVerdict):
            return await self._refused(action, checked, actor, connector, now)
        plan, directory = checked
        if self._passkeys is None or self._sealer is None:
            return await self._refused(action, OAuthVerdict.NO_VAULT, actor, connector, now)
        signed = await self._passkeys.step_up(
            sender_purpose(self._workspace, connector, client_id, client_secret, directory, shared=shared),
            credential, by=principal,
        )  # fmt: skip
        if signed is None:
            return await self._refused(action, OAuthVerdict.PASSKEY_FAILED, actor, connector, now)
        judged = max(now, signed)  # the signature was made after this request began: never "in the future"
        if not self._may_add_sender(principal, channel, signed, judged, shared=shared):
            return await self._refused(action, OAuthVerdict.NOT_ALLOWED, actor, connector, now)
        verifier, challenge = pkce_pair()
        pending = Pending(
            tenant_id=self._tenant, workspace_id=self._workspace, connector=connector, actor=actor,
            binding=binding, client_id=client_id, client_secret=client_secret, verifier=verifier,
            redirect_uri=redirect_uri, signed_at=signed, tenant=directory, role="sender", shared=shared,
        )  # fmt: skip
        state = self._states.put(pending, now)
        if state is None:
            return await self._refused(action, OAuthVerdict.BUSY, actor, connector, now)
        url = plan.provider_for(directory).authorize_url(
            client_id=client_id,
            redirect_uri=redirect_uri,
            scopes=sender_scopes(plan.provider_name, shared=shared),
            state=state,
            challenge=challenge,
        )
        await self._audit(action, OAuthVerdict.SENDER_STARTED, actor, connector, now, shared=shared)
        say(self._log, "email_sender_started", source=connector, project=self._project, actor=actor)
        return OAuthOutcome(
            OAuthVerdict.SENDER_STARTED, says(OAuthVerdict.SENDER_STARTED, plan.provider_name), url
        )

    def _may_add_sender(
        self, principal: Principal, channel: Channel, signed: datetime, now: datetime, *, shared: bool
    ) -> bool:
        """Adding a sender: an admin's with a passkey; "Also reply from shared mailboxes" the owner's too."""
        operations = [Operation.CONNECT_EMAIL_SENDER]
        if shared:
            operations.append(Operation.ADD_SHARED_MAILBOX)
        return all(
            authorize(principal.role, op, channel, step_up_at=signed, now=now).allowed for op in operations
        )

    async def _sender_checked(  # noqa: PLR0911  # one return per reason; the sender app's parts
        self,
        connector: str,
        client_id: str,
        client_secret: SecretStr,
        tenant: str | None,
        *,
        shared: bool = False,
    ) -> tuple[OAuthPlan, str | None] | OAuthVerdict:
        """The plan and the sender app's directory (``None`` for Google), or why a sender cannot be added now.

        The sender's app must be its own: the reader's client id is refused (ADR-SEC-002 amendment c).
        """
        plan = self._plans(connector)
        if plan is None or plan.connector != connector or plan.spec.oauth is None:
            return OAuthVerdict.UNKNOWN_CONNECTOR
        if plan.spec.applies_to != "any" and self._project not in plan.spec.applies_to:
            return OAuthVerdict.NOT_FOR_PROJECT
        if shared and not shared_send_offered(plan.provider_name):
            return OAuthVerdict.SHARED_SEND_NOT_OFFERED
        row = await self._connections.get(connector)
        reader_client = None if row is None else row.settings.get("client_id")
        mailbox = await Mailboxes(self._scope).get(connector)
        if row is None or row.status != "live" or not isinstance(reader_client, str) or mailbox is None:
            return OAuthVerdict.SENDER_NEEDS_READER
        if shared and not mailbox.shared_read:  # offered only together with "Also read shared mailboxes"
            return OAuthVerdict.SHARED_SEND_NEEDS_READ
        sender = await EmailSenders(self._scope).get(connector)
        if sender is not None and sender.status == "live":
            return OAuthVerdict.SENDER_ALREADY
        readers = row.settings.get("tenant")
        if tenant is None and plan.provider_name == MICROSOFT and isinstance(readers, str):
            tenant = readers  # none typed: the reader's own directory (the sender's app is usually beside it)
        directory = _directory(plan.provider_name, tenant)
        if client_problem(client_id, client_secret, plan.provider_name) is not None or directory is False:
            return OAuthVerdict.BAD_CLIENT
        if client_id.casefold() == reader_client.casefold():
            return OAuthVerdict.SENDER_SAME_APP
        return plan, directory

    async def _proven_sender(
        self, plan: OAuthPlan, pending: Pending, grant: TokenGrant, *, actor: str, now: datetime
    ) -> OAuthOutcome:
        """The sender's proof: exact send scopes, a lasting token, the mailbox's own address; then kept."""
        action, connector = "connections.sender_finish", plan.connector
        provider, tenant = plan.provider_name, pending.tenant
        if pending.shared and not shared_send_offered(provider):  # pragma: no cover  # refused at the start
            await self._revoke(plan, grant.refresh_token or grant.access_token, connector, tenant)
            return await self._refused(action, OAuthVerdict.SHARED_SEND_NOT_OFFERED, actor, connector, now)
        # Exactly what this sign-in asked for, both ways (ADR-SEC-002 amendment b).
        asked = sender_scopes(provider, shared=pending.shared)
        verdict = judge_grant(provider, asked, grant.scopes)
        if verdict is not ScopeVerdict.EXACT:
            revoked = await self._revoke(plan, grant.refresh_token or grant.access_token, connector, tenant)
            refused = _SENDER_SCOPE_REFUSALS[verdict]
            say(self._log, "email_scope_refused", source=connector, project=self._project,
                reason=verdict.value, stage="sender connect")  # fmt: skip
            await self._audit("email.scope_refused", refused, actor, connector, now, scopes=verdict.value,
                              revoked=revoked, role=SENDER, shared=pending.shared)  # fmt: skip
            return OAuthOutcome(refused, says(refused, provider))
        if grant.refresh_token is None:
            await self._revoke(plan, grant.access_token, connector, tenant)
            return await self._refused(action, OAuthVerdict.NO_REFRESH_TOKEN, actor, connector, now)
        address = await self._sender_address(plan, pending, grant, now)
        mailbox = await Mailboxes(self._scope).get(connector)
        refusal: OAuthVerdict | None = None
        if address is None:
            refusal = OAuthVerdict.SENDER_NO_ADDRESS
        elif mailbox is None:
            refusal = OAuthVerdict.SENDER_NEEDS_READER
        elif address != mailbox.address:
            refusal = OAuthVerdict.SENDER_MISMATCH
        elif (
            pending.shared and not mailbox.shared_read
        ):  # the reader was connected again without it meanwhile
            refusal = OAuthVerdict.SHARED_SEND_NEEDS_READ
        if refusal is not None:
            await self._revoke(plan, grant.refresh_token, connector, tenant)
            return await self._refused(action, refusal, actor, connector, now)
        return await self._store_sender(
            plan, pending, grant.refresh_token, str(address), actor=actor, now=now
        )

    async def _sender_address(
        self, plan: OAuthPlan, pending: Pending, grant: TokenGrant, now: datetime
    ) -> str | None:
        """The address the sender's grant belongs to: Google's verified sign-in token, or Graph's ``/me``."""
        if plan.provider_name != MICROSOFT:
            return id_token_email(grant.id_token, pending.client_id, now)
        try:
            return (await plan.mailbox.profile(grant.access_token)).address
        except SourceError:
            return None

    async def _store_sender(  # noqa: PLR0913  # what was proven, then who and when
        self,
        plan: OAuthPlan,
        pending: Pending,
        refresh: SecretStr,
        address: str,
        *,
        actor: str,
        now: datetime,
    ) -> OAuthOutcome:
        """Seal the sender's token and its app's secret, write it live and audit, in one transaction."""
        if self._sealer is None:  # pragma: no cover  # checked before the sign-in started
            raise RuntimeError("the vault is not ready")
        connector, ends, shared = plan.connector, now + timedelta(days=TOKEN_DAYS), pending.shared
        sealed = self._sealer.seal(
            self._slot(connector, SENDER_SLOT), refresh, expires_at=ends, access="read_write"
        )
        secret = self._sealer.seal(
            self._slot(connector, SENDER_SECRET_SLOT),
            pending.client_secret,
            expires_at=ends,
            access="read_write",
        )
        draft = self._draft("email.sender_connected", OAuthVerdict.SENDER_DONE, actor, connector, now,
                            scopes=ScopeVerdict.EXACT.value, shared=shared, own_app=True)  # fmt: skip
        kept = await EmailSenders(self._scope).connect(
            connector, address=address, sealed=sealed, more_keys=(secret,), client_id=pending.client_id,
            tenant=pending.tenant, by=actor, at=now, audit=self._ledger.chained(draft), shared_send=shared,
        )  # fmt: skip
        if not kept:  # the reader stopped meanwhile: nothing was written
            await self._revoke(plan, refresh, connector, pending.tenant)
            return await self._refused("connections.sender_finish", OAuthVerdict.SENDER_NEEDS_READER, actor,
                                       connector, now)  # fmt: skip
        say(self._log, "email_sender_connected", source=connector, project=self._project, actor=actor)
        return OAuthOutcome(OAuthVerdict.SENDER_DONE, SAYS[OAuthVerdict.SENDER_DONE])

    async def disconnect_sender(
        self, connector: str, *, principal: Principal, channel: Channel, now: datetime
    ) -> OAuthOutcome:
        """Stop sending at once: the sender's token and its app's secret deleted, audited. No passkey.

        A sender with its own app is first revoked at Google, best effort (:meth:`_revoke_sender`): its
        outcome is audited with the disconnect and never stops it. A sender on the reader's app (added before
        ADR-SEC-002 amendment c) is not: at Google that would end reading too. At Microsoft no app can revoke
        its own grant, so the words say where the person removes the app's access.
        """
        action, actor = SENDER_DISCONNECTED, principal.actor
        if not authorize(
            principal.role, Operation.DISCONNECT_EMAIL_SENDER, channel, step_up_at=None, now=now
        ).allowed:
            return await self._refused(action, OAuthVerdict.NOT_ALLOWED, actor, connector, now)
        plan = self._plans(connector)
        sender = None if plan is None else await EmailSenders(self._scope).get(connector)
        if plan is None or sender is None or sender.status == "disconnected":
            return await self._refused(action, OAuthVerdict.SENDER_NOT_CONNECTED, actor, connector, now)
        revoke = await self._revoke_sender(plan, connector, sender)
        draft = self._draft(action, OAuthVerdict.DONE, actor, connector, now, role=SENDER, revoke=revoke)
        stopped = await EmailSenders(self._scope).stop(
            connector, "disconnected", slot=self._slot(connector, SENDER_SLOT), by=actor, at=now,
            code=SENDER_DISCONNECTED, audit=self._ledger.chained(draft),
            more_slots=(self._slot(connector, SENDER_SECRET_SLOT),),
        )  # fmt: skip
        if not stopped:
            return await self._refused(action, OAuthVerdict.SENDER_NOT_CONNECTED, actor, connector, now)
        say(self._log, "email_sender_disconnected", source=connector, project=self._project, actor=actor)
        return OAuthOutcome(OAuthVerdict.DONE, SENDER_GONE_SAYS[revoke])

    async def _revoke_sender(self, plan: OAuthPlan, connector: str, sender: SenderRow) -> str:
        """Take a sender's grant away at the provider where that is safe; how it went (never raised).

        Only a sender with its own app (amendment c) at Google: its refresh token revokes that app's grant
        alone. The token is opened for this one call and never logged; the outcome code is.
        """
        row = await self._connections.get(connector)
        reader_client = None if row is None else row.settings.get("client_id")
        own_app = sender.client_id is not None and not (
            isinstance(reader_client, str) and sender.client_id.casefold() == reader_client.casefold()
        )
        if plan.provider_name == MICROSOFT:
            code = NO_REVOKE_CALL
        elif not own_app:
            code = READER_APP
        elif (token := await self._opener(self._slot(connector, SENDER_SLOT))) is None:
            code = NO_TOKEN
        else:
            try:
                code = REVOKED if await plan.provider_for(sender.tenant).revoke(token) else NOT_REVOKED
            except Exception:  # noqa: BLE001  # whatever failed, the disconnect goes on and the token is deleted
                code = NOT_REVOKED
        say(self._log, "email_sender_revoke", source=connector, project=self._project, code=code)
        return code

    # ---- disconnect and remove

    async def disconnect(
        self, connector: str, *, principal: Principal, channel: Channel, now: datetime
    ) -> OAuthOutcome:
        """Stop reading: revoke at Google where possible, delete both vault slots. No passkey."""
        return await self._take_away(connector, "disconnected", principal=principal, channel=channel, now=now)

    async def remove(
        self, connector: str, *, principal: Principal, channel: Channel, now: datetime
    ) -> OAuthOutcome:
        """End the connection for good (its row stays as history), as disconnect. No passkey."""
        return await self._take_away(connector, "removed", principal=principal, channel=channel, now=now)

    async def _take_away(
        self,
        connector: str,
        status: Literal["disconnected", "removed"],
        *,
        principal: Principal,
        channel: Channel,
        now: datetime,
    ) -> OAuthOutcome:
        operation = Operation.DISCONNECT_CONNECTOR if status == "disconnected" else Operation.REMOVE_CONNECTOR
        action = "connections.disconnect" if status == "disconnected" else "connections.remove"
        actor = principal.actor
        if not authorize(principal.role, operation, channel, step_up_at=None, now=now).allowed:
            return await self._refused(action, OAuthVerdict.NOT_ALLOWED, actor, connector, now)
        plan = self._plans(connector)
        row = await self._connections.get(connector)
        if plan is None or row is None:
            return await self._refused(action, OAuthVerdict.NOT_CONNECTED, actor, connector, now)
        # Microsoft has no revoke call for an app, so its token is not even opened: only deleted.
        revocable = row.status in _WORKING and plan.provider_name != MICROSOFT
        token = await self._opener(self._slot(connector, REFRESH_SLOT)) if revocable else None
        tenant = row.settings.get("tenant")
        revoked = await self._revoke(plan, token, connector, tenant) if token is not None else False
        # Its sender (ADR-SEC-002) goes with it, in the same transaction: no reader, no sending. A sender with
        # its own app is revoked at Google first, as when it is disconnected alone.
        sender = await EmailSenders(self._scope).get(connector)
        sender_revoke = (
            None
            if sender is None or sender.status == "disconnected"
            else await self._revoke_sender(plan, connector, sender)
        )
        slots = tuple(self._slot(connector, name) for name in (REFRESH_SLOT, SECRET_SLOT, *SENDER_SLOTS))
        draft = self._draft(action, OAuthVerdict.DONE, actor, connector, now, revoked=revoked,
                            sender_revoke=sender_revoke)  # fmt: skip
        then = partial(self._stop_sender, connector, actor, now)
        changed = await self._connections.change(
            connector, status, slots=slots, by=actor, at=now, audit=self._ledger.chained(draft), then=then
        )
        if not changed:
            return await self._refused(action, OAuthVerdict.NOT_CONNECTED, actor, connector, now)
        say(self._log, "email_disconnected", source=connector, project=self._project, actor=actor,
            verdict=status)  # fmt: skip
        return OAuthOutcome(OAuthVerdict.DONE, "Done.")

    async def _stop_sender(self, connector: str, actor: str, at: datetime, conn: Connection) -> None:
        """The mailbox's sender stops with its reader (inside the reader's own transaction)."""
        await stop_sender_in(
            conn, self._scope, connector, "disconnected", by=actor, at=at, code=SENDER_DISCONNECTED
        )

    # ---- what is kept and said

    def _slot(self, connector: str, name: str) -> SlotKey:
        return SlotKey(self._tenant, self._workspace, connector, name, ENVIRONMENT)

    async def _refused(  # noqa: PLR0913  # each is a separate audit field
        self,
        action: str,
        verdict: OAuthVerdict,
        actor: str,
        connector: str,
        now: datetime,
        *,
        code: str | None = None,
        hint: str | None = None,
    ) -> OAuthOutcome:
        """Audit and say a refusal (with the provider's own reason, when it gave one). Nothing was stored."""
        say(self._log, "email_oauth_refused", source=connector, project=self._project, reason=verdict.value,
            code=code or "none")  # fmt: skip
        await self._audit(action, verdict, actor, connector, now, code=code)
        plan = self._plans(connector)
        said = says(verdict, None if plan is None else plan.provider_name)
        return OAuthOutcome(verdict, said if hint is None else f"{said} {hint}")

    async def _audit(  # each is a separate audit field
        self,
        action: str,
        verdict: OAuthVerdict,
        actor: str,
        connector: str,
        now: datetime,
        **details: str | int | bool | None,
    ) -> None:
        await self._ledger.record(self._draft(action, verdict, actor, connector, now, **details))

    def _draft(  # each is a separate audit field
        self,
        action: str,
        verdict: OAuthVerdict,
        actor: str,
        connector: str,
        now: datetime,
        **details: str | int | bool | None,
    ) -> AuditDraft:
        good = verdict in {OAuthVerdict.DONE, OAuthVerdict.STARTED}
        return AuditDraft(
            at=now,
            actor=actor,
            action=action,
            outcome=AuditOutcome.ALLOW if good else AuditOutcome.DENY,
            reason_code=verdict.value,
            correlation_id=uuid4(),
            project_id=self._workspace,
            target_ref=f"connector:{connector}",
            details={"verdict": verdict.value, "project": self._project, **details},
        )


__all__ = [
    "CALLBACK_PATH",
    "GOOGLE_APPS",
    "MICROSOFT_PERSONAL_APPS",
    "MICROSOFT_REASON",
    "MICROSOFT_REASONS",
    "MICROSOFT_SAYS",
    "MICROSOFT_WORK_APPS",
    "NOT_REVOKED",
    "NO_REVOKE_CALL",
    "NO_TOKEN",
    "READER_APP",
    "REVOKED",
    "REVOKE_CODES",
    "SAYS",
    "SENDER_GONE_SAYS",
    "SENDER_SECRET_SLOT",
    "SENDER_SLOTS",
    "MailStatus",
    "MailboxFacts",
    "MailboxProbe",
    "OAuthControl",
    "OAuthOutcome",
    "OAuthPlan",
    "OAuthPlans",
    "OAuthProvider",
    "OAuthStates",
    "OAuthVerdict",
    "Pending",
    "client_problem",
    "microsoft_reason",
    "oauth_purpose",
    "pkce_pair",
    "says",
    "session_binding",
]
