"""Reading a customer's own mailbox (ADR-045 slice E1): the shapes, and the OAuth scope proof.

A customer connects their mailbox with their **own** OAuth app (ADR-045
decision 1). What may be stored is decided here, in pure code:

- :func:`judge_scopes`: the scopes Google granted must equal the scopes asked
  for **exactly** (ADR-SEC-016 amendment b). One more scope (a wider grant the
  customer ticked) is the worst finding; one fewer means the reader cannot work.
  Either way nothing is stored. Checked at connect and at every refresh.
- :class:`TokenGrant` / :class:`TokenRefused`: what a token endpoint answered.
  The tokens are ``SecretStr`` and never printed; a refusal keeps only the
  status and the provider's short error code.
- :class:`MailMessage`: one email as kept, already cut down by code: ids, when
  it arrived, the sender's address, the subject, a plain-text body of at most
  :data:`MAX_BODY_BYTES`, attachment names, types and sizes only (never their
  content), the SPF/DKIM/DMARC verdicts and the loop headers. Every email is
  ``customer-pii`` and untrusted; its body is blanked :data:`BODY_DAYS` after
  it arrived.

No network, no secrets kept, no store: the core's net module builds these and
the store keeps them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr, field_validator

MAX_BODY_BYTES = 100 * 1024
BODY_DAYS = 30
BODY_KEPT = timedelta(days=BODY_DAYS)
MAX_ATTACHMENTS = 50
MAX_SUBJECT_CHARS = 998  # the longest line a mail header may be (RFC 5322)
MAX_ADDRESS_CHARS = 320
MAX_HEADER_CHARS = 200
PROVIDER_ID = r"^[A-Za-z0-9_-]{1,128}$"
HISTORY_ID = r"^[0-9]{1,20}$"
OAUTH_CODE = r"^[a-z0-9][a-z0-9_.\-]{0,63}$"
_OAUTH_CODE = re.compile(OAUTH_CODE)
# Control characters: C0, DEL and C1, and the line and paragraph separators. The database refuses a
# header with any (``[[:cntrl:]]``) and cannot store NUL at all, so they are dropped here: one odd email
# must never stop a mailbox's reads by failing its whole batch.
_SEPARATORS = chr(0x2028) + chr(0x2029)  # the Unicode line and paragraph separators
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f" + _SEPARATORS + "]")
_HEADER_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f" + _SEPARATORS + "]")
_ADDRESS = re.compile(r"^[^@\s<>]{1,64}@[^@\s<>]{1,255}$")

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


def scope_set(text: object) -> frozenset[str]:
    """The scopes in a token answer's space-separated ``scope`` field (nothing if it is not text)."""
    if not isinstance(text, str):
        return frozenset()
    return frozenset(part for part in text.split(" ") if part)


@dataclass(frozen=True)
class TokenGrant:
    """A token endpoint's yes: the tokens (secret, never printed) and the scopes it granted."""

    access_token: SecretStr = field(repr=False)
    scopes: frozenset[str]
    refresh_token: SecretStr | None = field(default=None, repr=False)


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

    message_id: str = Field(pattern=PROVIDER_ID)
    thread_id: str = Field(pattern=PROVIDER_ID)
    received_at: AwareDatetime
    sender: str = Field(min_length=3, max_length=MAX_ADDRESS_CHARS)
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

    @field_validator("sender")
    @classmethod
    def _an_address(cls, value: str) -> str:
        if not _ADDRESS.fullmatch(value) or _HEADER_CONTROL.search(value):
            raise ValueError("the sender is a bare address")
        return value

    @field_validator("subject", "auto_submitted", "list_id", "precedence")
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
    "HISTORY_ID",
    "MAX_BODY_BYTES",
    "Attachment",
    "AuthResult",
    "MailMessage",
    "ScopeVerdict",
    "TokenAnswer",
    "TokenGrant",
    "TokenRefused",
    "capped_body",
    "judge_scopes",
    "oauth_code",
    "one_line",
    "plain_address",
    "scope_set",
]
