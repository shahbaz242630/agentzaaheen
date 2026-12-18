"""Reading a Gmail mailbox with a ``gmail.readonly`` token, and cutting each email down (ADR-045 slice E1).

:class:`GmailClient` makes GETs only, to :data:`~agentzaaheen.core.net.google.GMAIL_HOST`
only, through :class:`~agentzaaheen.core.net.google.GoogleHttp` (pinned public
https, no redirects, size caps). The access token is handed in for each call
and never kept.

- :meth:`GmailClient.profile`: the mailbox's address and its newest history id
  (the read probe, and where the poller starts).
- :meth:`GmailClient.any_message`: lists at most one Inbox message id (the
  second half of the read probe).
- :meth:`GmailClient.history`: Inbox messages added since a history id, one
  page at a time; ``None`` when that id is too old (Google answers 404).
- :meth:`GmailClient.since`: Inbox message ids newer than a time (the fallback).
- :meth:`GmailClient.message`: one email as a
  :class:`~agentzaaheen.core.sdk.email.MailMessage`. Only what ADR-045 keeps:
  ids, arrival time, the sender's bare address (and the Reply-To's, with a flag
  when it named several), the subject, a plain-text body
  (HTML turned to text in code by the ``web.read`` converter, hidden parts
  dropped) of at most 100 KB, attachment names, types and sizes (never
  downloaded), the SPF/DKIM/DMARC verdicts Google's own server wrote, and the
  loop headers. Everything else in the answer is dropped here.

An email's words are someone else's: they are never logged here, and only
counts leave this module in log lines.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from pydantic import SecretStr, ValidationError

from agentzaaheen.core.net.errors import NetError, NetErrorCode
from agentzaaheen.core.net.google import GMAIL_HOST, GoogleAnswer, GoogleHttp
from agentzaaheen.core.net.web_read import MAX_PARSED, page_text
from agentzaaheen.core.sdk.email import (
    AUTH_RESULTS,
    PROVIDER_ID,
    Attachment,
    AuthResult,
    MailMessage,
    address_items,
    capped_body,
    display_name,
    message_id_header,
    one_line,
    plain_address,
    reply_to_of,
)
from agentzaaheen.core.sdk.email_send import ReplyMail, SendAnswer, answer_for, gmail_raw, unanswered

PROFILE = "/gmail/v1/users/me/profile"
MESSAGES = "/gmail/v1/users/me/messages"
HISTORY = "/gmail/v1/users/me/history"
THREADS = "/gmail/v1/users/me/threads"
SEND = "/gmail/v1/users/me/messages/send"
INBOX = "INBOX"
SENT_LABEL = "SENT"
PAGE = 50  # message ids read per poll at most
MAX_LIST_BYTES = 1024 * 1024
MAX_MESSAGE_BYTES = 8 * 1024 * 1024
MAX_PARTS = 200
MAX_DEPTH = 12
# Only the verdicts Google's own receiving server wrote count; a sender can write any header it likes.
GOOGLE_AUTHSERV = "mx.google.com"
_ID = re.compile(PROVIDER_ID)
_HISTORY = re.compile(r"^[0-9]{1,20}$")
_VERDICT = re.compile(r"\b(spf|dkim|dmarc)=([a-z]+)", re.IGNORECASE)
_CHARSET = re.compile(r"charset=\"?([A-Za-z0-9_\-]{1,40})", re.IGNORECASE)
_NOT_FOUND = 404
_OK = 200


@dataclass(frozen=True)
class Mailbox:
    """The connected mailbox: its address and its newest history id."""

    address: str
    history_id: str


@dataclass(frozen=True)
class NewMail:
    """Inbox message ids to read, the history id to start from next time, and whether more are waiting."""

    ids: tuple[str, ...]
    history_id: str | None
    more: bool = False


def _checked(answer: GoogleAnswer) -> Mapping[str, object]:
    """The body of a 200; otherwise a ``NetError`` with our own words (never Google's)."""
    status = answer.status
    if status == _OK:
        return answer.body
    if status in {401, 403}:
        raise NetError(NetErrorCode.AUTH, "Gmail refused the token", status=status)
    if status == 429:
        raise NetError(NetErrorCode.RATE_LIMITED, "Gmail asked us to slow down", status=status)
    if status >= 500:
        raise NetError(NetErrorCode.SERVER_ERROR, "Gmail had an error", status=status)
    raise NetError(NetErrorCode.CLIENT_ERROR, "Gmail refused the request", status=status)


def _ids(items: object) -> list[str]:
    """The usable message ids in a list of ``{"id": ...}`` objects, in order, each once."""
    out: list[str] = []
    for item in items if isinstance(items, list) else []:
        found = item.get("id") if isinstance(item, dict) else None
        if isinstance(found, str) and _ID.fullmatch(found) and found not in out:
            out.append(found)
    return out


def _history_id(value: object) -> str | None:
    text = str(value) if isinstance(value, str | int) else ""
    return text if _HISTORY.fullmatch(text) else None


class GmailClient:
    """GETs to Gmail's API with a read-only token handed in for each call; nothing kept."""

    def __init__(self, http: GoogleHttp) -> None:
        self._http = http

    async def _get(self, path: str, token: SecretStr, params: Mapping[str, str], limit: int) -> GoogleAnswer:
        return await self._http.get_json(GMAIL_HOST, path, params=params, bearer=token, limit=limit)

    async def profile(self, token: SecretStr) -> Mailbox:
        """The mailbox's address and newest history id; ``NetError`` if Gmail refuses or answers oddly."""
        body = _checked(await self._get(PROFILE, token, {}, MAX_LIST_BYTES))
        address = plain_address(str(body.get("emailAddress") or ""))
        history = _history_id(body.get("historyId"))
        if address is None or history is None:
            raise NetError(NetErrorCode.BAD_RESPONSE, "Gmail's profile had no usable address or history id")
        return Mailbox(address=address, history_id=history)

    async def any_message(self, token: SecretStr) -> int:
        """How many Inbox message ids one listing of at most one gives (0 or 1): the token can list mail."""
        params = {"maxResults": "1", "labelIds": INBOX}
        body = _checked(await self._get(MESSAGES, token, params, MAX_LIST_BYTES))
        return len(_ids(body.get("messages")))

    async def history(self, token: SecretStr, start: str) -> NewMail | None:
        """Inbox messages added after history id ``start`` (one page); ``None`` if ``start`` is too old."""
        params = {"startHistoryId": start, "labelId": INBOX, "historyTypes": "messageAdded",
                  "maxResults": str(PAGE)}  # fmt: skip
        answer = await self._get(HISTORY, token, params, MAX_LIST_BYTES)
        if answer.status == _NOT_FOUND:
            return None
        body = _checked(answer)
        records = body.get("history")
        ids: list[str] = []
        last: str | None = None
        for record in records if isinstance(records, list) else []:
            if not isinstance(record, dict):
                continue
            last = _history_id(record.get("id")) or last
            added = record.get("messagesAdded")
            messages = (
                [a.get("message") for a in added if isinstance(a, dict)] if isinstance(added, list) else []
            )
            ids += [found for found in _ids(messages) if found not in ids]
        more = isinstance(body.get("nextPageToken"), str)
        cursor = last if more and last is not None else _history_id(body.get("historyId")) or start
        return NewMail(ids=tuple(ids[:PAGE]), history_id=cursor, more=more)

    async def since(self, token: SecretStr, after: datetime) -> NewMail:
        """Inbox message ids newer than ``after`` (at most one page), for when the history id is too old."""
        params = {"labelIds": INBOX, "maxResults": str(PAGE), "q": f"after:{int(after.timestamp())}"}
        body = _checked(await self._get(MESSAGES, token, params, MAX_LIST_BYTES))
        return NewMail(ids=tuple(_ids(body.get("messages"))), history_id=None,
                       more=isinstance(body.get("nextPageToken"), str))  # fmt: skip

    async def message(self, token: SecretStr, message_id: str) -> MailMessage | None:
        """One Inbox email, cut down; ``None`` if it is gone, not in the Inbox, or cannot be kept."""
        if not _ID.fullmatch(message_id):
            raise NetError(NetErrorCode.BLOCKED, "not a Gmail message id")
        answer = await self._get(f"{MESSAGES}/{message_id}", token, {"format": "full"}, MAX_MESSAGE_BYTES)
        if answer.status == _NOT_FOUND:
            return None
        body = _checked(answer)
        labels = body.get("labelIds")
        if not isinstance(labels, list) or INBOX not in labels:
            return None
        return await cut_down(body)

    async def sent_since(
        self, token: SecretStr, thread_id: str, after: datetime, *, mailbox: str | None = None
    ) -> bool | None:
        """Whether our mailbox sent a message in this thread after ``after``; ``None`` if the thread is gone.

        Read with ``format=minimal`` (ids, labels and times only, never a word): a message labelled ``SENT``
        is one this mailbox sent. ADR-SEC-002 asks it twice: before a send ("already answered?") and to
        settle a send that may have gone out ("maybe"). Gmail has no shared mailboxes: ``mailbox`` is refused.
        """
        if mailbox is not None:
            raise NetError(NetErrorCode.BLOCKED, "Gmail has no shared mailboxes")
        if not _ID.fullmatch(thread_id):
            raise NetError(NetErrorCode.BLOCKED, "not a Gmail thread id")
        answer = await self._get(f"{THREADS}/{thread_id}", token, {"format": "minimal"}, MAX_MESSAGE_BYTES)
        if answer.status == _NOT_FOUND:
            return None
        messages = _checked(answer).get("messages")
        for item in messages if isinstance(messages, list) else []:
            if not isinstance(item, dict):
                continue
            labels, when = item.get("labelIds"), _received(item.get("internalDate"))
            if isinstance(labels, list) and SENT_LABEL in labels and when is not None and when > after:
                return True
        return False


class GmailSender:
    """The one send Gmail is asked for, with a ``gmail.send`` token handed in (ADR-SEC-002).

    ``POST /gmail/v1/users/me/messages/send`` with the RFC 5322 reply built by code
    (:func:`~agentzaaheen.core.sdk.email_send.gmail_raw`) and the thread's id. One attempt, never
    retried: a request that left without an answer is ``maybe``, settled later by the reader.
    """

    def __init__(self, http: GoogleHttp) -> None:
        self._http = http

    async def send(self, token: SecretStr, reply: ReplyMail) -> SendAnswer:
        """Send ``reply`` once; how it ended (sent with Gmail's message id, failed, or maybe)."""
        if not _ID.fullmatch(reply.thread_ref):
            raise NetError(NetErrorCode.BLOCKED, "not a Gmail thread id")
        body = {"raw": gmail_raw(reply), "threadId": reply.thread_ref}
        try:
            answer = await self._http.post_json(GMAIL_HOST, SEND, body, bearer=token)
        except NetError as exc:
            return unanswered(exc.went_out or exc.status is not None)
        found = answer.body.get("id")
        return answer_for(answer.status, found if isinstance(found, str) and _ID.fullmatch(found) else None)


async def cut_down(body: Mapping[str, object]) -> MailMessage | None:  # one return per gap
    """Only what ADR-045 keeps from one ``format=full`` message; ``None`` if a needed part is missing."""
    message_id, thread_id = body.get("id"), body.get("threadId")
    payload = body.get("payload")
    if not isinstance(message_id, str) or not isinstance(thread_id, str) or not isinstance(payload, dict):
        return None
    received = _received(body.get("internalDate"))
    if received is None:
        return None
    headers = _headers(payload)
    sent_by = _first(headers, "from") or ""
    sender = plain_address(sent_by)
    if sender is None:
        return None
    plain, html, attachments = _walk(payload)
    if plain:
        text = "\n\n".join(plain)
    elif html:  # parsed off the event loop, and at most MAX_PARSED characters (hostile HTML can be slow)
        text = (await asyncio.to_thread(page_text, "\n".join(html)[:MAX_PARSED]))[1]
    else:
        text = ""
    kept, cut = capped_body(text)
    verdicts = auth_verdicts(headers.get("authentication-results", []))
    # Every Reply-To header's addresses (two headers are read as one list: more than one address is odd).
    named = [item for value in headers.get("reply-to", []) for item in address_items(value)]
    reply_to, reply_flag = reply_to_of(named)
    try:
        return MailMessage(
            message_id=message_id,
            thread_id=thread_id,
            received_at=received,
            sender=sender,
            sender_name=display_name(sent_by),  # the customer-name check, and the reply's greeting (0054)
            subject=one_line(_first(headers, "subject") or "", 998),
            body=kept,
            body_cut=cut,
            attachments=tuple(attachments[:50]),
            spf=verdicts["spf"],
            dkim=verdicts["dkim"],
            dmarc=verdicts["dmarc"],
            auto_submitted=_line(headers, "auto-submitted"),
            list_id=_line(headers, "list-id"),
            precedence=_line(headers, "precedence"),
            reply_to=reply_to,
            reply_to_flag=reply_flag,
            internet_message_id=message_id_header(_first(headers, "message-id")),
        )
    except ValidationError:
        return None


def _received(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.isdigit() or len(value) > 16:
        return None
    return datetime.fromtimestamp(int(value) / 1000, tz=UTC)


def _headers(part: Mapping[str, object]) -> dict[str, list[str]]:
    """A part's headers by lowercase name, each name's values in order."""
    out: dict[str, list[str]] = {}
    found = part.get("headers")
    for header in found if isinstance(found, list) else []:
        if (
            isinstance(header, dict)
            and isinstance(header.get("name"), str)
            and isinstance(header.get("value"), str)
        ):
            out.setdefault(str(header["name"]).lower(), []).append(str(header["value"]))
    return out


def _first(headers: Mapping[str, Sequence[str]], name: str) -> str | None:
    values = headers.get(name)
    return values[0] if values else None


def _line(headers: Mapping[str, Sequence[str]], name: str) -> str | None:
    value = _first(headers, name)
    return None if value is None else one_line(value, 200) or None


def auth_verdicts(values: Sequence[str]) -> dict[str, AuthResult]:
    """SPF, DKIM and DMARC as Google's own receiving server judged them; ``unknown`` when it did not say.

    Only an ``Authentication-Results`` header whose server is :data:`GOOGLE_AUTHSERV` counts (the
    first such); one a sender wrote into its own email is ignored.
    """
    verdicts: dict[str, AuthResult] = {"spf": "unknown", "dkim": "unknown", "dmarc": "unknown"}
    ours = next((v for v in values if v.split(";", 1)[0].strip().lower() == GOOGLE_AUTHSERV), None)
    if ours is None:
        return verdicts
    seen: set[str] = set()
    for method, result in _VERDICT.findall(ours):
        kind, said = method.lower(), result.lower()
        if kind in seen:
            continue
        seen.add(kind)
        verdicts[kind] = said if said in AUTH_RESULTS else "unknown"  # one of AUTH_RESULTS, checked
    return verdicts


def _walk(payload: Mapping[str, object]) -> tuple[list[str], list[str], list[Attachment]]:
    """The plain-text parts, the HTML parts and the attachments (name, type, size) of one message."""
    plain: list[str] = []
    html: list[str] = []
    attachments: list[Attachment] = []
    stack: list[tuple[Mapping[str, object], int]] = [(payload, 0)]
    seen = 0
    while stack and seen < MAX_PARTS:
        part, depth = stack.pop()
        seen += 1
        mime = str(part.get("mimeType") or "").lower()
        found = part.get("body")
        body: Mapping[str, object] = found if isinstance(found, dict) else {}
        name = part.get("filename")
        if (isinstance(name, str) and name) or body.get("attachmentId"):
            size = body.get("size")
            attachments.append(  # one plain line each and a size: never the content
                Attachment(
                    name=one_line(str(name or ""), 255) or "(no name)",
                    mime_type=one_line(mime, 127),
                    size=size if isinstance(size, int) and size >= 0 else 0,
                )
            )
            continue
        if mime in {"text/plain", "text/html"} and isinstance(body.get("data"), str):
            text = _decoded(str(body["data"]), _charset(_headers(part)))
            (plain if mime == "text/plain" else html).append(text)
        children = part.get("parts")
        if isinstance(children, list) and depth < MAX_DEPTH:
            stack.extend((child, depth + 1) for child in reversed(children) if isinstance(child, dict))
    return plain, html, attachments


def _charset(headers: Mapping[str, Sequence[str]]) -> str | None:
    match = _CHARSET.search(_first(headers, "content-type") or "")
    return None if match is None else match.group(1)


def _decoded(data: str, charset: str | None) -> str:
    """A part's base64url data as text in its charset (UTF-8 with replacements when unknown or broken)."""
    try:
        raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    except (binascii.Error, ValueError):
        return ""
    try:
        return raw.decode(charset or "utf-8", errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


__all__ = [
    "GOOGLE_AUTHSERV",
    "INBOX",
    "GmailClient",
    "GmailSender",
    "Mailbox",
    "NewMail",
    "auth_verdicts",
    "cut_down",
]
