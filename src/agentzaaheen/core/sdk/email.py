"""Reading a customer's own mailbox (ADR-045 slices E1-E2): the shapes, and the OAuth scope proof.

A customer connects their mailbox with their **own** OAuth app (ADR-045
decision 1). What may be stored is decided here, in pure code:

- :func:`judge_scopes`: the scopes Google granted must equal the scopes asked
  for **exactly** (ADR-SEC-016 amendment b). One more scope (a wider grant the
  customer ticked) is the worst finding; one fewer means the reader cannot work.
  Either way nothing is stored. Checked at connect and at every refresh.
- :func:`judge_grant`: the same proof per provider. Google's scopes are
  compared as they are; Microsoft's first pass :func:`graph_scopes` (E2), which
  only drops Graph's resource prefix and letter case and the sign-in scopes
  that grant no mail access (:data:`MICROSOFT_SIGN_IN`).
- :func:`microsoft_tenant`: the directory a customer typed for their own Entra
  app (``common``, ``organizations``, ``consumers``, a GUID or a domain), or
  ``None``.
- :class:`TokenGrant` / :class:`TokenRefused`: what a token endpoint answered.
  The tokens are ``SecretStr`` and never printed; a refusal keeps only the
  status and the provider's short error code.
- :class:`MailMessage`: one email as kept, already cut down by code: ids, when
  it arrived, the sender's address and the name the sender gave
  (:func:`display_name`: fingerprinted for the customer-name check, and kept
  with the body so a reply greets them by it), the subject, a plain-text body of at most
  :data:`MAX_BODY_BYTES`, attachment names, types and sizes only (never their
  content), the SPF/DKIM/DMARC verdicts and the loop headers. Every email is
  ``customer-pii`` and untrusted; its body, and the sender's name with it, is
  blanked :data:`BODY_DAYS` after it arrived.
- :func:`reply_to_of`: the Reply-To an email named (E3's ``high.reply_to_differs``
  rule reads it): one bare address, and a flag when it named several or one that
  could not be read (both count as differing from the sender).

No network, no secrets kept, no store: the core's net module builds these and
the store keeps them.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal
from urllib.parse import unquote_plus

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

MAX_BODY_BYTES = 100 * 1024
BODY_DAYS = 30
BODY_KEPT = timedelta(days=BODY_DAYS)
MAX_ATTACHMENTS = 50
MAX_SUBJECT_CHARS = 998  # the longest line a mail header may be (RFC 5322)
MAX_ADDRESS_CHARS = 320
MAX_HEADER_CHARS = 200
MAX_NAME_CHARS = 200  # the longest sender's name kept in memory (SDK 1.18.0)
PROVIDER_ID = r"^[A-Za-z0-9_-]{1,128}$"  # Gmail's ids
# Any provider's message and thread ids as kept: Gmail's, and Microsoft Graph's longer url-safe base64 ones
# (``AAMkAG...AAA=``), which may end in padding. Never a '/', '?' or '.', so an id is always one path segment.
MESSAGE_ID = r"^[A-Za-z0-9_-]{1,256}={0,2}$"
HISTORY_ID = r"^[0-9]{1,20}$"
# Where a Graph delta read goes on from (ADR-045 E2): only the state token Microsoft gave, never its link,
# marked ``skip:`` (the round has more pages) or ``delta:`` (the round is done). The address is code's own.
SYNC_CURSOR = r"^(delta|skip):[A-Za-z0-9._~=+/-]{1,4000}$"
OAUTH_CODE = r"^[a-z0-9][a-z0-9_.\-]{0,63}$"
_OAUTH_CODE = re.compile(OAUTH_CODE)
# Control characters: C0, DEL and C1, and the line and paragraph separators. The database refuses a
# header with any (``[[:cntrl:]]``) and cannot store NUL at all, so they are dropped here: one odd email
# must never stop a mailbox's reads by failing its whole batch.
_SEPARATORS = chr(0x2028) + chr(0x2029)  # the Unicode line and paragraph separators
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f" + _SEPARATORS + "]")
_HEADER_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f" + _SEPARATORS + "]")
_ADDRESS = re.compile(r"^[^@\s<>]{1,64}@[^@\s<>]{1,255}$")
# Microsoft Graph, the one resource an Outlook reader's scopes may name (written in full or as a short name).
GRAPH_RESOURCE = "https://graph.microsoft.com/"
# Scopes Microsoft may echo or add on its own that open no mail: the refresh token (asked for, proven by the
# refresh token itself) and the OpenID sign-in scopes. Left out of both sides before the exact comparison.
MICROSOFT_SIGN_IN: frozenset[str] = frozenset({"offline_access", "openid", "profile", "email"})
MICROSOFT_TENANTS: frozenset[str] = frozenset({"common", "organizations", "consumers"})
# Google's short OpenID scope names and the full ones its token answers carry (the Gmail sender's sign-in).
GOOGLE_SHORT_SCOPES: dict[str, str] = {
    "email": "https://www.googleapis.com/auth/userinfo.email",
    "profile": "https://www.googleapis.com/auth/userinfo.profile",
}
# An email's own Message-ID header (RFC 5322 msg-id), kept so a reply can thread (ADR-SEC-002 rule 5): angle
# brackets around printable ASCII with no space and no other angle bracket, at most 998 characters.
INTERNET_MESSAGE_ID = r"^<[!-;=?-~]{1,996}>$"
_INTERNET_MESSAGE_ID = re.compile(INTERNET_MESSAGE_ID)
_GUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_DOMAIN = re.compile(r"^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
# A shared mailbox's address as an owner may add it (ADR-SEC-020): plain letters, digits and ``._+-`` before
# the ``@``, a domain name after it, lowercase. Strict on purpose: it becomes one segment of a Graph path.
SHARED_MAILBOX = (
    r"^[a-z0-9](?:[a-z0-9._+-]{0,62}[a-z0-9])?"
    r"@(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)
_SHARED_MAILBOX = re.compile(SHARED_MAILBOX)
MAX_SHARED_MAILBOXES = 10  # per Outlook connection (ADR-SEC-020 decision 3)

# A Reply-To that named more than one address, or one that could not be read: either way a reply could go
# somewhere other than the sender, so it counts as differing (E3's ``high.reply_to_differs``).
type ReplyToFlag = Literal["several", "unreadable"]
REPLY_TO_FLAGS: frozenset[str] = frozenset({"several", "unreadable"})
MAX_REPLY_TO_ITEMS = 50  # addresses read from one email's Reply-To (more is "several" anyway)
MAX_REPLY_TO_CHARS = 4000  # of one Reply-To header read (a longer one is cut, never parsed whole)

type AuthResult = Literal["pass", "fail", "softfail", "neutral", "none", "temperror", "permerror", "unknown"]
AUTH_RESULTS: frozenset[str] = frozenset(
    {"pass", "fail", "softfail", "neutral", "none", "temperror", "permerror", "unknown"}
)


class ScopeVerdict(StrEnum):
    """How a token's granted scopes compare with the ones asked for. Safe to log, store and show."""

    EXACT = "oauth.scopes_exact"
    EXTRA = "oauth.scopes_extra"  # wider than asked: refused, and the token revoked
    MISSING = "oauth.scopes_missing"  # narrower than asked: the reader could not work


def judge_scopes(asked: frozenset[str], granted: frozenset[str]) -> ScopeVerdict:
    """``EXACT`` only when ``granted`` equals ``asked``; any extra scope is the worst finding."""
    if granted - asked:
        return ScopeVerdict.EXTRA
    if asked - granted:
        return ScopeVerdict.MISSING
    return ScopeVerdict.EXACT


def graph_scopes(scopes: frozenset[str]) -> frozenset[str]:
    """Microsoft scopes as compared (ADR-045 E2): Graph's prefix and case dropped, sign-in ones left out.

    Microsoft treats ``https://graph.microsoft.com/Mail.Read``, ``Mail.Read`` and ``mail.read`` as one
    scope (a short name means Graph), may percent-encode the list, and may echo ``offline_access`` or add
    the OpenID sign-in scopes (:data:`MICROSOFT_SIGN_IN`), which open no mail. Nothing else is changed: a
    scope of another resource (``https://outlook.office.com/...``, Graph's app id form) or ``.default``
    keeps its whole name, so it can only ever count as one more scope, and is refused.
    """
    out: set[str] = set()
    for scope in scopes:
        for part in unquote_plus(scope).split():
            name = part.lower()
            if name.startswith(GRAPH_RESOURCE) and len(name) > len(GRAPH_RESOURCE):
                name = name[len(GRAPH_RESOURCE) :]
            if name not in MICROSOFT_SIGN_IN:
                out.add(name)
    return frozenset(out)


def google_scopes(scopes: frozenset[str]) -> frozenset[str]:
    """Google scopes as compared: the short sign-in names written as Google answers them (ADR-SEC-002).

    Asked for as ``email`` and ``profile``, Google answers ``.../auth/userinfo.email`` and
    ``.../auth/userinfo.profile``: one scope each way. Nothing else changes (a reader asks for neither).
    """
    return frozenset(GOOGLE_SHORT_SCOPES.get(scope, scope) for scope in scopes)


def compared_scopes(provider: str, scopes: frozenset[str]) -> frozenset[str]:
    """``scopes`` as :func:`judge_grant` compares them for ``provider``."""
    return graph_scopes(scopes) if provider == "microsoft" else google_scopes(scopes)


def judge_grant(provider: str, asked: frozenset[str], granted: frozenset[str]) -> ScopeVerdict:
    """:func:`judge_scopes` for one provider: both sides as :func:`compared_scopes` gives them."""
    return judge_scopes(compared_scopes(provider, asked), compared_scopes(provider, granted))


def asked_scopes(base: frozenset[str], shared: frozenset[str], *, opted_in: bool) -> frozenset[str]:
    """What a reader's grant must hold exactly: its base scopes, plus the shared-mailbox ones if opted in.

    ADR-SEC-020: a connection remembers whether its owner chose "Also read shared mailboxes". Without that
    choice the grant must be the base set (``Mail.Read.Shared`` is then one scope too many and refused); with
    it, the base set and ``Mail.Read.Shared`` exactly (one missing is refused as missing).
    """
    return base | shared if opted_in else base


def shared_mailbox_address(value: object) -> str | None:
    """A shared mailbox's address as typed, trimmed and lowercased, or ``None`` if it cannot be one."""
    if not isinstance(value, str):
        return None
    address = value.strip().lower()
    return address if len(address) <= MAX_ADDRESS_CHARS and _SHARED_MAILBOX.fullmatch(address) else None


def microsoft_tenant(value: object) -> str | None:
    """The directory of a customer's own Entra app, lowercased, or ``None`` if it cannot be one.

    ``common``, ``organizations`` or ``consumers``, a directory GUID, or a verified domain
    (``contoso.onmicrosoft.com``). It becomes one segment of the sign-in address's path: nothing else passes.
    """
    if not isinstance(value, str):
        return None
    tenant = value.strip().lower()
    if tenant in MICROSOFT_TENANTS or _GUID.fullmatch(tenant) or _DOMAIN.fullmatch(tenant):
        return tenant
    return None


def scope_set(text: object) -> frozenset[str]:
    """The scopes in a token answer's space-separated ``scope`` field (nothing if it is not text)."""
    if not isinstance(text, str):
        return frozenset()
    return frozenset(part for part in text.split(" ") if part)


@dataclass(frozen=True)
class TokenGrant:
    """A token endpoint's yes: the tokens (secret, never printed) and the scopes it granted.

    ``id_token`` is the OpenID sign-in token Google adds when ``openid email`` was asked (the Gmail sender,
    ADR-SEC-002): only its ``email`` and ``email_verified`` are read, to learn the sender's address.
    """

    access_token: SecretStr = field(repr=False)
    scopes: frozenset[str]
    refresh_token: SecretStr | None = field(default=None, repr=False)
    id_token: SecretStr | None = field(default=None, repr=False)


@dataclass(frozen=True)
class TokenRefused:
    """A token endpoint's no: its http status and the provider's short error code (``invalid_grant``)."""

    status: int
    code: str | None = None

    def __post_init__(self) -> None:
        if self.code is not None and not _OAUTH_CODE.fullmatch(self.code):
            raise ValueError("a refusal keeps only a short lowercase error code")


type TokenAnswer = TokenGrant | TokenRefused


def oauth_code(value: object) -> str | None:
    """A provider's error code, if it is a short plain code (never its sentences)."""
    if not isinstance(value, str):
        return None
    code = value.strip().lower()
    return code if _OAUTH_CODE.fullmatch(code) else None


class _Shape(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def one_line(text: str, limit: int) -> str:
    """``text`` on one line with no control characters, at most ``limit`` characters."""
    return " ".join(_HEADER_CONTROL.sub(" ", text).split())[:limit]


def plain_address(text: str) -> str | None:
    """The bare address in a ``From`` header (``Name <a@b.example>`` → ``a@b.example``), lowercased."""
    found = re.findall(r"<([^<>]*)>", text)
    candidate = (found[-1] if found else text).strip().strip('"').lower()
    usable = len(candidate) <= MAX_ADDRESS_CHARS and not _HEADER_CONTROL.search(candidate)
    return candidate if usable and _ADDRESS.fullmatch(candidate) else None


def display_name(text: str) -> str | None:
    """The name in a ``From`` header (``"Name" <a@b.example>`` → ``Name``); ``None`` if there is none.

    Fingerprinted for the customer-name check (SDK 1.18.0), and kept with the email's body for as long as
    the body (migration 0054) so a reply greets the sender by it; never logged. A "name" that is an
    address is no name.
    """
    if "<" not in text:
        return None
    name = text[: text.rfind("<")].strip()
    if len(name) >= 2 and name[0] == name[-1] == '"':  # a quoted name (RFC 5322): its escapes undone
        name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    name = one_line(name, MAX_NAME_CHARS)
    return name if name and "@" not in name else None


def mailbox_name(text: object) -> str | None:
    """A shared mailbox's display name as Microsoft Graph gave it, made safe to keep and show.

    Untrusted text from outside: on one line with no control characters, at most :data:`MAX_NAME_CHARS`
    characters; ``None`` when nothing is left, or when it is an address (no name). Shown as plain text only,
    never logged (migration 0070).
    """
    name = one_line(text, MAX_NAME_CHARS) if isinstance(text, str) else ""
    return name if name and "@" not in name else None


def address_items(value: str) -> list[str]:
    """The addresses one header lists (``Name <a@x>, b@y``), split on commas outside quotes and ``<>``.

    Each item is as written (a name and its address); blank items are dropped. Only the first
    :data:`MAX_REPLY_TO_CHARS` characters are read.
    """
    items: list[str] = []
    current: list[str] = []
    quoted = escaped = angle = False
    for char in value[:MAX_REPLY_TO_CHARS]:
        if quoted:
            quoted = escaped or char != '"'
            escaped = not escaped and char == "\\"
        elif char == '"':
            quoted = True
        elif char in "<>":
            angle = char == "<"
        elif char == "," and not angle:
            items.append("".join(current))
            current = []
            continue
        current.append(char)
    items.append("".join(current))
    return [item.strip() for item in items if item.strip()]


def reply_to_of(items: Sequence[str | None]) -> tuple[str | None, ReplyToFlag | None]:
    """The Reply-To an email named: its first bare address (lowercased), and a flag.

    ``items`` are the addresses as the provider gave them (``None``: an entry that was not an address
    at all); blank ones are skipped. No Reply-To at all is ``(None, None)``. One address, maybe written
    more than once, is ``(address, None)``. More than one address, or an entry that could not be read
    beside a good one, is ``(first, "several")``; nothing readable is ``(None, "unreadable")``.
    """
    named = [item for item in items if item is None or item.strip()][:MAX_REPLY_TO_ITEMS]
    if not named:
        return None, None
    found = [None if item is None else plain_address(item) for item in named]
    distinct = list(dict.fromkeys(address for address in found if address is not None))
    if not distinct:
        return None, "unreadable"
    if len(distinct) > 1 or None in found:
        return distinct[0], "several"
    return distinct[0], None


def message_id_header(value: object) -> str | None:
    """An email's Message-ID as kept (``<id@host>``, surrounding space dropped), or ``None`` if it is not one.

    Only a value that is one msg-id passes: no space, no line break, no second angle bracket, so it can be
    written back into a reply's ``In-Reply-To`` and ``References`` headers as it is.
    """
    if not isinstance(value, str):
        return None
    found = value.strip()
    return found if _INTERNET_MESSAGE_ID.fullmatch(found) else None


def capped_body(text: str) -> tuple[str, bool]:
    """``text`` with no control characters, cut to :data:`MAX_BODY_BYTES` of UTF-8; and whether it was cut."""
    clean = _CONTROL.sub("", text.replace("\r\n", "\n"))
    raw = clean.encode("utf-8")
    if len(raw) <= MAX_BODY_BYTES:
        return clean, False
    return raw[:MAX_BODY_BYTES].decode("utf-8", errors="ignore"), True


class Attachment(_Shape):
    """An attachment's name, type and size only. Its content is never downloaded."""

    name: str = Field(max_length=255)
    mime_type: str = Field(max_length=127)
    size: int = Field(ge=0)

    @field_validator("name", "mime_type")
    @classmethod
    def _one_line(cls, value: str) -> str:
        if _HEADER_CONTROL.search(value):
            raise ValueError("an attachment's name and type are one plain line")
        return value


class MailMessage(_Shape):
    """One email as kept: cut down by code, ``customer-pii`` and untrusted (ADR-045 decision 2)."""

    message_id: str = Field(pattern=MESSAGE_ID)
    thread_id: str = Field(pattern=MESSAGE_ID)
    received_at: AwareDatetime
    sender: str = Field(min_length=3, max_length=MAX_ADDRESS_CHARS)
    # The name the sender gave (SDK 1.18.0): fingerprinted for the customer-name check, and kept with the body
    # (blanked with it, migration 0054) so a reply greets them by it. Never logged, not in the repr.
    sender_name: str | None = Field(default=None, max_length=MAX_NAME_CHARS, repr=False)
    subject: str = Field(max_length=MAX_SUBJECT_CHARS)
    body: str
    body_cut: bool = False
    attachments: tuple[Attachment, ...] = Field(default=(), max_length=MAX_ATTACHMENTS)
    spf: AuthResult = "unknown"
    dkim: AuthResult = "unknown"
    dmarc: AuthResult = "unknown"
    auto_submitted: str | None = Field(default=None, max_length=MAX_HEADER_CHARS)
    list_id: str | None = Field(default=None, max_length=MAX_HEADER_CHARS)
    precedence: str | None = Field(default=None, max_length=MAX_HEADER_CHARS)
    # The Reply-To (:func:`reply_to_of`): kept like the sender (``customer-pii``, deleted with the workspace).
    reply_to: str | None = Field(default=None, min_length=3, max_length=MAX_ADDRESS_CHARS)
    reply_to_flag: ReplyToFlag | None = None
    # Its own Message-ID header (:func:`message_id_header`), so an approved reply threads (ADR-SEC-002).
    internet_message_id: str | None = Field(default=None, pattern=INTERNET_MESSAGE_ID)

    @field_validator("sender", "reply_to")
    @classmethod
    def _an_address(cls, value: str | None) -> str | None:
        if value is not None and (not _ADDRESS.fullmatch(value) or _HEADER_CONTROL.search(value)):
            raise ValueError("a sender or reply-to is a bare address")
        return value

    @model_validator(mode="after")
    def _reply_to_fits_its_flag(self) -> MailMessage:
        # "unreadable" has no address; "several" keeps the first one.
        if self.reply_to_flag is not None and (self.reply_to_flag == "unreadable") != (self.reply_to is None):
            raise ValueError("an unreadable reply-to has no address; several keep the first")
        return self

    @field_validator("subject", "sender_name", "auto_submitted", "list_id", "precedence")
    @classmethod
    def _header_line(cls, value: str | None) -> str | None:
        if value is not None and _HEADER_CONTROL.search(value):
            raise ValueError("a header is kept as one plain line")
        return value

    @field_validator("body")
    @classmethod
    def _body_capped(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_BODY_BYTES:
            raise ValueError(f"a body is at most {MAX_BODY_BYTES} bytes")
        return value

    def body_expires_at(self) -> datetime:
        """When its body is blanked: :data:`BODY_DAYS` after it arrived."""
        return self.received_at + BODY_KEPT


__all__ = [
    "AUTH_RESULTS",
    "BODY_DAYS",
    "BODY_KEPT",
    "GOOGLE_SHORT_SCOPES",
    "HISTORY_ID",
    "INTERNET_MESSAGE_ID",
    "MAX_BODY_BYTES",
    "MAX_NAME_CHARS",
    "MAX_SHARED_MAILBOXES",
    "MESSAGE_ID",
    "MICROSOFT_SIGN_IN",
    "REPLY_TO_FLAGS",
    "SHARED_MAILBOX",
    "SYNC_CURSOR",
    "Attachment",
    "AuthResult",
    "MailMessage",
    "ReplyToFlag",
    "ScopeVerdict",
    "TokenAnswer",
    "TokenGrant",
    "TokenRefused",
    "address_items",
    "asked_scopes",
    "capped_body",
    "compared_scopes",
    "display_name",
    "google_scopes",
    "graph_scopes",
    "judge_grant",
    "judge_scopes",
    "mailbox_name",
    "message_id_header",
    "microsoft_tenant",
    "oauth_code",
    "one_line",
    "plain_address",
    "reply_to_of",
    "scope_set",
    "shared_mailbox_address",
]
