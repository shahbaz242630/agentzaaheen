"""Sending an approved email reply: the pure parts (ADR-SEC-002, ADR-045 slice E5).

No network, no store, no secrets kept. The core's sender (``core.policy.email_send``)
uses these, and so do the providers' clients (``core.net.gmail``, ``core.net.outlook``):

- :data:`SENDER_SCOPES`: what a sender's grant must hold, **exactly** (rule 1):
  Gmail ``gmail.send`` and the sign-in scopes ``openid email`` (only to learn the
  sender's address); Outlook ``Mail.Send``, ``User.Read`` (the address) and
  ``offline_access``. Never a read or modify scope: the sender cannot read mail.
  :func:`sender_scopes`: the same, plus Outlook's delegated ``Mail.Send.Shared`` for a
  sender added with "Also reply from shared mailboxes" (ADR-SEC-002 amendment b).
- :func:`reply_subject`: ``Re: `` and the original subject, control characters
  removed, at most :data:`MAX_SUBJECT_CHARS` characters (rule 4).
- :func:`content_hash` and :func:`send_purpose`: what one person's passkey signs,
  ``step:email:{action-id}:{sha256(recipient, subject, body, thread ref)}``, so one
  touch sends exactly that email once (rule 3).
- :func:`id_token_email`: the Gmail sender's address from Google's sign-in token
  (``email`` with ``email_verified``), checked for this client and not expired.
- :func:`gmail_raw`: the reply as an RFC 5322 message built by Python's ``email``
  library with the strict SMTP policy (a header holding a line break is refused, so
  no header can be injected), plain text only, ``In-Reply-To`` and ``References``
  from the stored Message-ID (rule 5), base64url for Gmail's ``raw`` field.

An email's words are someone else's: nothing here logs.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.policy import SMTP
from typing import Literal
from uuid import UUID

from pydantic import SecretStr

from agentzaaheen.core.sdk.email import message_id_header, plain_address

GMAIL_SEND = "https://www.googleapis.com/auth/gmail.send"
GRAPH_MAIL_SEND = "https://graph.microsoft.com/Mail.Send"
GRAPH_MAIL_SEND_SHARED = "https://graph.microsoft.com/Mail.Send.Shared"
# Exactly what a sender's grant must hold (ADR-SEC-002 rule 1), fixed in code: no manifest can widen it.
SENDER_SCOPES: dict[str, frozenset[str]] = {
    "google": frozenset({GMAIL_SEND, "openid", "email"}),
    "microsoft": frozenset({GRAPH_MAIL_SEND, "https://graph.microsoft.com/User.Read", "offline_access"}),
}
# The one more scope "Also reply from shared mailboxes" adds, per provider (ADR-SEC-002 amendment b):
# delegated Mail.Send.Shared sends only as a mailbox the signed-in person holds Send As (or on Behalf) on.
SHARED_SENDER_SCOPES: dict[str, frozenset[str]] = {"microsoft": frozenset({GRAPH_MAIL_SEND_SHARED})}
MAX_SEND_CHARS = 5_000  # a reply's body, at send (rule 4)
MAX_SUBJECT_CHARS = 200
PROPOSAL_DAYS = 7  # a draft older than this is stale at send (rule 4)
PROPOSAL_KEPT = timedelta(days=PROPOSAL_DAYS)
WORKSPACE_DAILY_CAP = 50  # sends per workspace per day (rule 7)
RECIPIENT_DAILY_CAP = 3  # sends to one recipient per day
DAY = timedelta(days=1)
GOOGLE_ISSUERS = frozenset({"https://accounts.google.com", "accounts.google.com"})
MAX_ID_TOKEN_CHARS = 8_192
_SEPARATORS = chr(0x2028) + chr(0x2029)
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f" + _SEPARATORS + "]")
_REPLY_PREFIX = re.compile(r"^(?:\s*re\s*:\s*)+", re.IGNORECASE)
_HASH = re.compile(r"^[0-9a-f]{64}$")

# approved -> sending -> sent | failed | maybe (rule 6); maybe -> sent | failed, settled by the reader.
type SendState = Literal["approved", "sending", "sent", "failed", "maybe"]
SEND_STATES: frozenset[str] = frozenset({"approved", "sending", "sent", "failed", "maybe"})
IN_FLIGHT: frozenset[str] = frozenset({"approved", "sending", "maybe"})  # at most one per thread
# Whether a finished send reached the provider: yes (it answered), maybe (it went out, no answer), no.
type Reached = Literal["yes", "maybe", "no"]


SENT = "email.sent"
PROVIDER_REFUSED = "email.provider_refused"  # it answered no (4xx): nothing was sent
PROVIDER_AUTH = "email.provider_auth"  # it refused the sender's token: nothing was sent
PROVIDER_BUSY = "email.provider_busy"  # it asked us to slow down (429): nothing was sent
NO_ANSWER = "email.no_answer"  # it went out and no clear answer came back: it may have been sent
NOT_SENT = "email.not_sent"  # it never left (the provider could not be reached)
# Microsoft refused a reply from a shared mailbox (403): the signed-in person may not send as it (SEC-002 b)
SHARED_SEND_AS_REFUSED = "email.shared_send_as_refused"


@dataclass(frozen=True)
class SendAnswer:
    """How one send ended at the provider: its state, whether it reached it, a code and the provider's ref."""

    state: Literal["sent", "failed", "maybe"]
    reached: Reached
    code: str
    provider_ref: str | None = None  # the sent message's id (Gmail); Graph's reply gives none


def answer_for(status: int, provider_ref: str | None = None) -> SendAnswer:
    """A provider's http answer to a send: 2xx sent; 401/403, 429 and other 4xx refused; 5xx maybe."""
    if 200 <= status < 300:  # the 2xx range
        return SendAnswer("sent", "yes", SENT, provider_ref)
    if status in {401, 403}:
        return SendAnswer("failed", "yes", PROVIDER_AUTH)
    if status == 429:  # Too Many Requests
        return SendAnswer("failed", "yes", PROVIDER_BUSY)
    if 400 <= status < 500:  # the 4xx range
        return SendAnswer("failed", "yes", PROVIDER_REFUSED)
    return SendAnswer("maybe", "maybe", NO_ANSWER)  # 5xx or odd: it may have acted; the reader settles it


def sender_scopes(kind: str, *, shared: bool) -> frozenset[str]:
    """Exactly what a sender's grant must hold: the send scopes, plus ``Mail.Send.Shared`` when opted in.

    ``KeyError`` for a provider with no sender; ``ValueError`` for the shared choice where none is offered.
    """
    base = SENDER_SCOPES[kind]
    if not shared:
        return base
    extra = SHARED_SENDER_SCOPES.get(kind)
    if extra is None:
        raise ValueError("this provider cannot reply from shared mailboxes")
    return base | extra


def shared_send_offered(kind: str) -> bool:
    """Whether a provider's sender may opt in to replying from shared mailboxes (Outlook only)."""
    return kind in SHARED_SENDER_SCOPES


def unanswered(went_out: bool) -> SendAnswer:
    """A send with no answer: ``maybe`` if the request had left, else ``failed`` (it never reached them)."""
    return SendAnswer("maybe", "maybe", NO_ANSWER) if went_out else SendAnswer("failed", "no", NOT_SENT)


def reply_subject(original: str) -> str:
    """``Re: `` and ``original``, control characters removed (one ``Re:`` only), at most 200 characters."""
    plain = " ".join(_CONTROL.sub(" ", original).split())
    rest = _REPLY_PREFIX.sub("", plain).strip()
    return f"Re: {rest}"[:MAX_SUBJECT_CHARS].rstrip() if rest else "Re:"


def content_hash(recipient: str, subject: str, body: str, thread_ref: str, mailbox: str | None = None) -> str:
    """The SHA-256 of exactly what would be sent (recipient, subject, body, thread), as 64 hex characters.

    A reply from a shared mailbox (ADR-SEC-002 amendment b) signs that mailbox too: the passkey then approves
    exactly which address it leaves from. Without one the hash is what it always was.
    """
    parts = [recipient, subject, body, thread_ref]
    if mailbox is not None:
        parts.append(mailbox)
    exact = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(exact.encode("utf-8")).hexdigest()


def send_purpose(action_id: UUID, digest: str) -> str:
    """What one person's passkey signs to send one reply: this proposal and exactly this content."""
    if not _HASH.fullmatch(digest):
        raise ValueError("a content hash is 64 lowercase hex characters")
    return f"step:email:{action_id}:{digest}"


def recipient_hash(address: str) -> str:
    """A recipient as the daily cap counts it: the SHA-256 of the lowercased address (never the address)."""
    return hashlib.sha256(f"email-recipient:{address.strip().lower()}".encode()).hexdigest()


def _segment(part: str) -> dict[str, object] | None:
    try:
        raw = base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
        value = json.loads(raw)
    except (binascii.Error, ValueError):
        return None
    return value if isinstance(value, dict) else None


def id_token_email(token: SecretStr | None, client_id: str, now: datetime) -> str | None:
    """The verified address in Google's sign-in token for ``client_id``, or ``None``.

    The token came straight from Google's fixed token endpoint over pinned https, so its signature need not be
    checked again here (OpenID Connect Core 3.1.3.7); its issuer, audience, expiry and ``email_verified`` are.
    """
    if token is None:
        return None
    raw = token.get_secret_value()
    parts = raw.split(".")
    if len(raw) > MAX_ID_TOKEN_CHARS or len(parts) != 3:  # header, claims, signature
        return None
    claims = _segment(parts[1])
    if claims is None:
        return None
    expires, audience = claims.get("exp"), claims.get("aud")
    fresh = isinstance(expires, int | float) and not isinstance(expires, bool) and expires > now.timestamp()
    ours = audience == client_id or (isinstance(audience, list) and client_id in audience)
    verified = claims.get("email_verified") is True
    if claims.get("iss") not in GOOGLE_ISSUERS or not ours or not fresh or not verified:
        return None
    email = claims.get("email")
    return plain_address(email) if isinstance(email, str) else None


@dataclass(frozen=True)
class ReplyMail:
    """One reply exactly as it will leave: built by code from the stored email and the approved draft."""

    sender: str  # the connected mailbox (From)
    recipient: str  # the stored email's sender, frozen in the draft and read again at send
    subject: str
    body: str
    thread_ref: str  # the provider's thread (Gmail ``threadId``, Graph ``conversationId``)
    message_ref: str  # the provider's id of the email answered
    in_reply_to: str | None  # its Message-ID header, for Gmail's threading
    # The shared mailbox it leaves from (ADR-SEC-002 amendment b): always the one the email was recorded
    # coming to, read from the store by code. None: the connected mailbox itself.
    mailbox: str | None = None

    def __repr__(self) -> str:  # never an address or a word of the reply
        return f"ReplyMail(thread={self.thread_ref!r}, chars={len(self.body)})"

    __str__ = __repr__

    @property
    def digest(self) -> str:
        """What the approver's passkey signs: :func:`content_hash` of this reply."""
        return content_hash(self.recipient, self.subject, self.body, self.thread_ref, self.mailbox)


def gmail_raw(reply: ReplyMail, now: datetime | None = None) -> str:
    """The reply as one RFC 5322 message, base64url (Gmail's ``raw``); ``ValueError`` if it cannot be one.

    Built by the ``email`` library with the strict SMTP policy: a header value with a line break raises, so
    nothing a customer wrote can add a header. Plain text (UTF-8) only: no HTML part, no attachment.
    """
    sender, recipient = plain_address(reply.sender), plain_address(reply.recipient)
    if sender is None or recipient is None or sender != reply.sender or recipient != reply.recipient:
        raise ValueError("a reply goes from one bare address to one bare address")
    in_reply_to = message_id_header(reply.in_reply_to)
    if reply.mailbox is not None:
        raise ValueError("Gmail has no shared mailboxes to reply from")
    if in_reply_to is None or in_reply_to != reply.in_reply_to:
        raise ValueError("a Gmail reply needs the original's Message-ID to thread")
    message = EmailMessage(policy=SMTP)
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = reply.subject
    message["In-Reply-To"] = in_reply_to
    message["References"] = in_reply_to
    message["Date"] = (now or datetime.now(UTC)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    message.set_content(reply.body, subtype="plain", charset="utf-8")
    return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")


__all__ = [
    "DAY",
    "GMAIL_SEND",
    "GRAPH_MAIL_SEND",
    "GRAPH_MAIL_SEND_SHARED",
    "IN_FLIGHT",
    "MAX_SEND_CHARS",
    "MAX_SUBJECT_CHARS",
    "NOT_SENT",
    "NO_ANSWER",
    "PROPOSAL_DAYS",
    "PROPOSAL_KEPT",
    "PROVIDER_AUTH",
    "PROVIDER_BUSY",
    "PROVIDER_REFUSED",
    "RECIPIENT_DAILY_CAP",
    "SENDER_SCOPES",
    "SEND_STATES",
    "SENT",
    "SHARED_SENDER_SCOPES",
    "SHARED_SEND_AS_REFUSED",
    "WORKSPACE_DAILY_CAP",
    "Reached",
    "ReplyMail",
    "SendAnswer",
    "SendState",
    "answer_for",
    "content_hash",
    "gmail_raw",
    "id_token_email",
    "recipient_hash",
    "reply_subject",
    "send_purpose",
    "sender_scopes",
    "shared_send_offered",
    "unanswered",
]
