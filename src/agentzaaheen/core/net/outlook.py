"""Reading an Outlook mailbox through Microsoft Graph with a ``Mail.Read`` token, cut down (ADR-045 slice E2).

:class:`OutlookClient` makes GETs only, to :data:`~agentzaaheen.core.net.microsoft.GRAPH_HOST`
only, through :class:`~agentzaaheen.core.net.microsoft.MicrosoftHttp` (pinned
public https, no redirects, size caps). The access token is handed in for each
call and never kept.

- :meth:`OutlookClient.profile`: the signed-in mailbox's address (``/me``, the
  read-only profile ``User.Read`` allows). Graph has no history id: a delta read
  starts from the connect time instead.
- :meth:`OutlookClient.any_message`: lists at most one Inbox message id (the
  second half of the read probe).
- :meth:`OutlookClient.delta`: one page of Inbox messages **created** since the
  last read (Graph's delta query with ``changeType=created``), from a saved state
  token, or from a time on the first read; ``None`` when Microsoft no longer knows
  the token. Only the state token is kept (:data:`~agentzaaheen.core.sdk.email.SYNC_CURSOR`),
  checked to come from Graph's own delta address; the next address is rebuilt
  here, so a link in an answer is never followed.
- :meth:`OutlookClient.message`: one email as a
  :class:`~agentzaaheen.core.sdk.email.MailMessage`. Only what ADR-045 keeps:
  ids, arrival time, the sender's bare address (and the Reply-To's, with a flag
  when it named several), the subject, a plain-text body (asked for as text;
  HTML is turned to text in code by the ``web.read`` converter) of at most
  100 KB, attachment names, types and sizes (listed, never downloaded), the
  SPF/DKIM/DMARC verdicts Microsoft's own receiving servers wrote, and the loop
  headers.

**Shared mailboxes (ADR-SEC-020).** :meth:`~OutlookClient.any_message`,
:meth:`~OutlookClient.delta` and :meth:`~OutlookClient.message` take an optional
``mailbox``: ``None`` reads the signed-in mailbox (``/v1.0/me/...``); an address
reads that shared mailbox (``/v1.0/users/{address}/...``, the address checked
strictly by :func:`~agentzaaheen.core.sdk.email.shared_mailbox_address` and
url-quoted into one path segment). A delta link is kept only when its path is the
one of the mailbox being read: a ``/users/{x}`` link never counts for mailbox
``y``, nor for ``me``, and a ``/me`` link never for a shared one.

**Replies from a shared mailbox (ADR-SEC-002 amendment b).** A
:class:`~agentzaaheen.core.sdk.email_send.ReplyMail` naming a ``mailbox`` is sent by
:class:`OutlookSender` with ``POST /v1.0/users/{address}/messages/{id}/reply`` (the same strict
address check), with a ``Mail.Send.Shared`` token; Graph's 403 there is
:data:`~agentzaaheen.core.sdk.email_send.SHARED_SEND_AS_REFUSED` (no Send As in Exchange), never
retried. :meth:`OutlookClient.sent_since` reads that mailbox's Sent Items the same way.

**A shared mailbox's display name (V1 review, migration 0070).** :meth:`OutlookClient.shared_name` reads the
``from`` of one message in that mailbox's own Sent Items: Exchange writes the mailbox's display name there
when mail leaves as it (our replies from it are kept there). Mail a person sent as it from Outlook (Send As)
is kept in their own Sent Items instead, so the signed-in account's Sent Items are asked next.
``Mail.Read.Shared`` allows nothing else that
names it (``/users/{address}`` needs ``User.ReadBasic.All``, which the reader never asks for), so a mailbox
that has sent nothing yet has no name here, and the address is shown alone. The name is cleaned and never
logged.

An email's words are someone else's: they are never logged here, and only
counts leave this module in log lines.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import parse_qsl, quote, unquote, urlsplit

from pydantic import SecretStr, ValidationError

from agentzaaheen.core.net.errors import NetError, NetErrorCode
from agentzaaheen.core.net.microsoft import GRAPH_HOST, MicrosoftHttp
from agentzaaheen.core.net.oauth_http import HttpAnswer
from agentzaaheen.core.net.web_read import MAX_PARSED, page_text
from agentzaaheen.core.sdk.email import (
    AUTH_RESULTS,
    MAX_ATTACHMENTS,
    MAX_NAME_CHARS,
    MESSAGE_ID,
    SYNC_CURSOR,
    Attachment,
    AuthResult,
    MailMessage,
    capped_body,
    mailbox_name,
    message_id_header,
    one_line,
    plain_address,
    reply_to_of,
    shared_mailbox_address,
)
from agentzaaheen.core.sdk.email_send import (
    SHARED_SEND_AS_REFUSED,
    ReplyMail,
    SendAnswer,
    answer_for,
    unanswered,
)

ME = "/v1.0/me"
INBOX_MESSAGES = "/v1.0/me/mailFolders/inbox/messages"
DELTA = "/v1.0/me/mailFolders/inbox/messages/delta"
MESSAGES = "/v1.0/me/messages"
SENT_ITEMS = "/v1.0/me/mailFolders/sentitems/messages"
MAX_THREAD_ITEMS = 50  # our replies in one conversation looked at, newest first
PAGE = 50  # messages one delta page asks for (Graph's page size is a hint: at most MAX_PAGE are read)
MAX_PAGE = 200
MAX_LIST_BYTES = 1024 * 1024
MAX_MESSAGE_BYTES = 8 * 1024 * 1024
MAX_ATTACHMENT_LIST_BYTES = 256 * 1024
MESSAGE_FIELDS = (
    "id,conversationId,receivedDateTime,from,replyTo,subject,body,hasAttachments,internetMessageHeaders,"
    "internetMessageId"
)
ATTACHMENT_FIELDS = "name,contentType,size"
PREFER_TEXT = 'outlook.body-content-type="text"'
PREFER_PAGE = f"odata.maxpagesize={PAGE}"
USERS = "/v1.0/users"
# Graph's own delta address, as its links write it: the mailbox (``me``, or ``users`` and one segment, plain
# or as ``users('...')``), the folder by name or id, the function plain or qualified. The mailbox segment is
# then compared with the one being read (:func:`_same_mailbox`).
_DELTA_PATH = re.compile(
    r"^/v1\.0/(?:me|users/(?P<plain>[^/()']{1,400})|users\('(?P<quoted>[^/()']{1,400})'\))"
    r"/mailFolders(?:/[A-Za-z0-9_=-]{1,256}|\('[A-Za-z0-9_=-]{1,256}'\))"
    r"/messages/(?:microsoft\.graph\.)?delta(?:\(\))?$"
)
_TOKEN = re.compile(r"^[A-Za-z0-9._~=+/-]{1,4000}$")
_OBJECT_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_CURSOR = re.compile(SYNC_CURSOR)
_ID = re.compile(MESSAGE_ID)
_VERDICT = re.compile(r"\b(spf|dkim|dmarc)=([a-z]+)", re.IGNORECASE)
# Exchange Online's own name at the head of its verdict, with an optional version number (RFC 8601).
_MICROSOFT_AUTHSERV = re.compile(r"mx\.microsoft\.com(?:\s+\d+)?", re.IGNORECASE)
_LOST_TOKEN = frozenset({"syncstatenotfound", "syncstateinvalid", "resyncrequired"})
_GONE = 410
_BAD_REQUEST = 400
_NOT_FOUND = 404
_FORBIDDEN = 403
_OK = 200


@dataclass(frozen=True)
class Mailbox:
    """The connected mailbox: its address. Graph keeps no history id (reads go on from a state token)."""

    address: str
    history_id: str | None = None


@dataclass(frozen=True)
class DeltaPage:
    """One delta page: Inbox message ids to read, the cursor to go on from, and whether more are waiting."""

    ids: tuple[str, ...]
    cursor: str
    more: bool = False
    over: int = 0  # ids beyond what one page reads (counted as skipped, never silently lost)


def _checked(answer: HttpAnswer) -> Mapping[str, object]:
    """The body of a 200; otherwise a ``NetError`` with our own words (never Microsoft's)."""
    status = answer.status
    if status == _OK:
        return answer.body
    if status in {401, 403}:
        raise NetError(NetErrorCode.AUTH, "Microsoft Graph refused the token", status=status)
    if status == 429:
        raise NetError(NetErrorCode.RATE_LIMITED, "Microsoft Graph asked us to slow down", status=status)
    if status >= 500:
        raise NetError(NetErrorCode.SERVER_ERROR, "Microsoft Graph had an error", status=status)
    raise NetError(NetErrorCode.CLIENT_ERROR, "Microsoft Graph refused the request", status=status)


def _error_code(body: Mapping[str, object]) -> str:
    found = body.get("error")
    code = found.get("code") if isinstance(found, dict) else None
    return code.lower() if isinstance(code, str) else ""


def mailbox_path(mailbox: str | None) -> str:
    """A mailbox's Graph path: ``/v1.0/me`` (the signed-in one) or ``/v1.0/users/{address}`` (a shared one).

    The address must already be exactly as :func:`~agentzaaheen.core.sdk.email.shared_mailbox_address` keeps
    it (lowercase, strict); it is url-quoted into one path segment (its ``@`` too). Anything else is
    ``BLOCKED``.
    """
    if mailbox is None:
        return ME
    if shared_mailbox_address(mailbox) != mailbox:
        raise NetError(NetErrorCode.BLOCKED, "not a shared mailbox's address")
    return f"{USERS}/{quote(mailbox, safe='')}"


def _same_mailbox(match: re.Match[str], mailbox: str | None) -> bool:
    """Whether a delta link's mailbox segment is the one being read (``me`` only for the signed-in one)."""
    segment = match.group("plain") or match.group("quoted")
    if segment is None:
        return mailbox is None
    if mailbox is None:
        return False
    named = unquote(segment).strip().lower()
    # Graph may name the shared mailbox by its directory object id instead of its address. Only the state
    # token is kept and the next address is rebuilt from ``mailbox`` itself, so an id is never followed.
    return named == mailbox or _OBJECT_ID.fullmatch(named) is not None


def cursor_from(link: object, kind: str, mailbox: str | None = None) -> str | None:
    """The state token of Graph's own ``nextLink`` (``skip``) or ``deltaLink`` (``delta``), as a cursor.

    ``None`` unless the link is https to :data:`GRAPH_HOST` exactly, on Graph's Inbox delta address **of the
    mailbox being read** (``me`` when ``mailbox`` is ``None``, else ``users`` and that address), holding a
    plain ``$skiptoken`` (or ``$deltatoken``). Nothing else of the link is kept, so it is never followed.
    """
    if not isinstance(link, str) or len(link) > MAX_PARSED:
        return None
    try:
        parts = urlsplit(link)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or parts.hostname != GRAPH_HOST or port is not None or parts.username:
        return None
    found = _DELTA_PATH.fullmatch(parts.path)
    if found is None or parts.fragment or not _same_mailbox(found, mailbox):
        return None
    name = "$skiptoken" if kind == "skip" else "$deltatoken"
    tokens = [value for key, value in parse_qsl(parts.query, keep_blank_values=True) if key == name]
    if len(tokens) != 1 or not _TOKEN.fullmatch(tokens[0]):
        return None
    return f"{kind}:{tokens[0]}"


def _ids(items: object) -> list[str]:
    """The usable ids of the messages in a delta page, in order, each once (removals are left out)."""
    out: list[str] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or "@removed" in item:
            continue
        found = item.get("id")
        if isinstance(found, str) and _ID.fullmatch(found) and found not in out:
            out.append(found)
    return out


class OutlookClient:
    """GETs to Microsoft Graph with a read-only token handed in for each call; nothing kept."""

    def __init__(self, http: MicrosoftHttp) -> None:
        self._http = http

    async def _get(
        self, path: str, token: SecretStr, params: Mapping[str, str], limit: int, prefer: str | None = None
    ) -> HttpAnswer:
        return await self._http.get_json(GRAPH_HOST, path, params=params, bearer=token, limit=limit,
                                         prefer=prefer)  # fmt: skip

    async def profile(self, token: SecretStr) -> Mailbox:
        """The signed-in mailbox's address; ``NetError`` if Graph refuses or answers oddly."""
        body = _checked(await self._get(ME, token, {"$select": "mail,userPrincipalName"}, MAX_LIST_BYTES))
        mail, name = body.get("mail"), body.get("userPrincipalName")
        address = plain_address(mail) if isinstance(mail, str) else None
        if address is None and isinstance(name, str):
            address = plain_address(name)
        if address is None:
            raise NetError(NetErrorCode.BAD_RESPONSE, "Microsoft Graph's profile had no usable address")
        return Mailbox(address=address)

    async def any_message(self, token: SecretStr, *, mailbox: str | None = None) -> int:
        """How many Inbox message ids one listing of at most one gives (0 or 1): the token can list mail.

        With ``mailbox``, that shared mailbox's Inbox (the probe before an owner's address is kept): Graph's
        403 or 404 there means the signed-in person has no Full Access to it (``NetError`` with the status).
        """
        params = {"$top": "1", "$select": "id"}
        path = f"{mailbox_path(mailbox)}/mailFolders/inbox/messages"
        body = _checked(await self._get(path, token, params, MAX_LIST_BYTES))
        return len(_ids(body.get("value")))

    async def delta(
        self, token: SecretStr, cursor: str | None, since: datetime, *, mailbox: str | None = None
    ) -> DeltaPage | None:
        """One page of Inbox messages created since ``cursor`` (or ``since``); ``None`` if it is lost.

        ``mailbox``: a shared mailbox's address (ADR-SEC-020), or ``None`` for the signed-in one.
        """
        if cursor is None:
            when = since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            params = {"changeType": "created", "$select": "id,receivedDateTime",
                      "$filter": f"receivedDateTime ge {when}"}  # fmt: skip
        elif _CURSOR.fullmatch(cursor):
            kind, value = cursor.split(":", 1)
            params = {"$skiptoken" if kind == "skip" else "$deltatoken": value}
        else:
            raise NetError(NetErrorCode.BLOCKED, "not a Graph delta cursor")
        path = f"{mailbox_path(mailbox)}/mailFolders/inbox/messages/delta"
        answer = await self._get(path, token, params, MAX_LIST_BYTES, PREFER_PAGE)
        if answer.status == _GONE or (
            answer.status == _BAD_REQUEST and _error_code(answer.body) in _LOST_TOKEN
        ):
            return None
        body = _checked(answer)
        ids = _ids(body.get("value"))
        following = cursor_from(body.get("@odata.nextLink"), "skip", mailbox)
        finished = cursor_from(body.get("@odata.deltaLink"), "delta", mailbox)
        found = following or finished
        if found is None:
            raise NetError(NetErrorCode.BAD_RESPONSE, "Microsoft Graph's delta page had no usable next step")
        return DeltaPage(ids=tuple(ids[:MAX_PAGE]), cursor=found, more=following is not None,
                         over=max(0, len(ids) - MAX_PAGE))  # fmt: skip

    async def message(
        self, token: SecretStr, message_id: str, *, mailbox: str | None = None
    ) -> MailMessage | None:
        """One email, cut down; ``None`` if gone or not kept. Attachments are listed, never downloaded.

        ``mailbox``: a shared mailbox's address (ADR-SEC-020), or ``None`` for the signed-in one.
        """
        if not _ID.fullmatch(message_id):
            raise NetError(NetErrorCode.BLOCKED, "not a Graph message id")
        path = f"{mailbox_path(mailbox)}/messages/{message_id}"
        answer = await self._get(path, token, {"$select": MESSAGE_FIELDS}, MAX_MESSAGE_BYTES, PREFER_TEXT)
        if answer.status == _NOT_FOUND:
            return None
        body = _checked(answer)
        attachments: list[Attachment] = []
        if body.get("hasAttachments") is True:
            params = {"$select": ATTACHMENT_FIELDS, "$top": str(MAX_ATTACHMENTS)}
            listed = await self._get(f"{path}/attachments", token, params, MAX_ATTACHMENT_LIST_BYTES)
            attachments = attachment_facts(_checked(listed).get("value"))
        return await cut_down(body, attachments)

    async def sent_since(
        self, token: SecretStr, thread_id: str, after: datetime, *, mailbox: str | None = None
    ) -> bool | None:
        """Whether our mailbox sent a message in this conversation after ``after`` (ADR-SEC-002).

        Reads only the Sent Items folder, filtered to the conversation: ids and sent times (never a word).
        Graph keeps no "gone" answer for a conversation, so this is never ``None``. ``mailbox``: a shared
        mailbox's address (its own Sent Items, ADR-SEC-002 amendment b), or ``None`` for the signed-in one.
        """
        if not _ID.fullmatch(thread_id):
            raise NetError(NetErrorCode.BLOCKED, "not a Graph conversation id")
        params = {"$filter": f"conversationId eq '{thread_id}'", "$select": "id,sentDateTime,isDraft",
                  "$top": str(MAX_THREAD_ITEMS)}  # fmt: skip
        path = SENT_ITEMS if mailbox is None else f"{mailbox_path(mailbox)}/mailFolders/sentitems/messages"
        body = _checked(await self._get(path, token, params, MAX_LIST_BYTES))
        items = body.get("value")
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict) or item.get("isDraft") is True:
                continue
            when = _received(item.get("sentDateTime"))
            if when is not None and when > after:
                return True
        return False

    async def shared_name(self, token: SecretStr, *, mailbox: str) -> str | None:
        """A shared mailbox's display name, from the ``from`` of one message in its own Sent Items.

        Mail a person sends as the mailbox from Outlook itself (Send As) is kept in that person's own Sent
        Items, not the mailbox's, so when its own has none the signed-in account's Sent Items are asked for
        one message from exactly that address. ``None`` when neither has one, or the name is empty or an
        address. ``NetError`` if Graph refuses.
        """
        params = {"$top": "1", "$select": "from"}
        own = f"{mailbox_path(mailbox)}/mailFolders/sentitems/messages"
        found = self._sent_name(_checked(await self._get(own, token, params, MAX_LIST_BYTES)), mailbox)
        if found is not None:
            return found
        # The address is strict (checked by ``mailbox_path`` above): no quote can reach the filter.
        mine = {**params, "$filter": f"from/emailAddress/address eq '{mailbox}'"}
        body = _checked(await self._get(f"{ME}/mailFolders/sentitems/messages", token, mine, MAX_LIST_BYTES))
        return self._sent_name(body, mailbox)

    @staticmethod
    def _sent_name(body: Mapping[str, object], mailbox: str) -> str | None:
        """The ``from`` name of the first message in a Sent Items page, if it is from ``mailbox`` itself."""
        items = body.get("value")
        first = items[0] if isinstance(items, list) and items else None
        found = first.get("from") if isinstance(first, dict) else None
        if _sender(found) != mailbox:
            return None
        named = found.get("emailAddress") if isinstance(found, dict) else None
        return mailbox_name(named.get("name")) if isinstance(named, dict) else None


class OutlookSender:
    """The one reply Graph is asked for, with a ``Mail.Send`` token handed in (ADR-SEC-002).

    ``POST /v1.0/me/messages/{id}/reply`` on the stored email: Graph threads it itself. The approved body
    goes as the message's body with ``contentType`` exactly ``Text`` (never ``comment``, which Graph reads
    as HTML: markup in it would render, and a link in a tag would slip past the text link check). The
    recipient is set by code to the one frozen in the draft (``toRecipients``, so a Reply-To on the
    original is never followed) and no copies (empty CC and BCC). One attempt, never retried: a request
    that left without an answer is ``maybe``, settled later by the reader.

    A reply naming a shared ``mailbox`` (ADR-SEC-002 amendment b) goes to
    ``/v1.0/users/{address}/messages/{id}/reply`` instead (a ``Mail.Send.Shared`` token): it leaves from that
    mailbox and its copy stays in that mailbox's Sent Items. Graph's 403 there means the signed-in person
    holds no Send As on it: ``email.shared_send_as_refused``, never tried another way.
    """

    def __init__(self, http: MicrosoftHttp) -> None:
        self._http = http

    async def send(self, token: SecretStr, reply: ReplyMail) -> SendAnswer:
        """Send ``reply`` once; how it ended (sent, failed, or maybe). Graph gives no id for a reply."""
        if not _ID.fullmatch(reply.message_ref):
            raise NetError(NetErrorCode.BLOCKED, "not a Graph message id")
        recipient = plain_address(reply.recipient)
        if recipient is None or recipient != reply.recipient:
            raise ValueError("a reply goes to one bare address")
        body = {
            "message": {
                "toRecipients": [{"emailAddress": {"address": recipient}}],
                "ccRecipients": [],
                "bccRecipients": [],
                "body": {"contentType": "Text", "content": reply.body},  # plain text only, never HTML
            },
        }
        messages = MESSAGES if reply.mailbox is None else f"{mailbox_path(reply.mailbox)}/messages"
        try:
            answer = await self._http.post_json(GRAPH_HOST, f"{messages}/{reply.message_ref}/reply", body,
                                                bearer=token)  # fmt: skip
        except NetError as exc:
            return unanswered(exc.went_out or exc.status is not None)
        if reply.mailbox is not None and answer.status == _FORBIDDEN:
            return SendAnswer("failed", "yes", SHARED_SEND_AS_REFUSED)
        return answer_for(answer.status)


def attachment_facts(items: object) -> list[Attachment]:
    """Each attachment's name, type and size: one plain line each and a number, never its content."""
    out: list[Attachment] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or len(out) >= MAX_ATTACHMENTS:
            continue
        name, kind, size = item.get("name"), item.get("contentType"), item.get("size")
        out.append(
            Attachment(
                name=one_line(name if isinstance(name, str) else "", 255) or "(no name)",
                mime_type=one_line(kind.lower() if isinstance(kind, str) else "", 127),
                size=size if isinstance(size, int) and not isinstance(size, bool) and size >= 0 else 0,
            )
        )
    return out


async def cut_down(body: Mapping[str, object], attachments: Sequence[Attachment] = ()) -> MailMessage | None:
    """Only what ADR-045 keeps from one Graph message; ``None`` if a needed part is missing or odd."""
    message_id, thread_id = body.get("id"), body.get("conversationId")
    received = _received(body.get("receivedDateTime"))
    sender = _sender(body.get("from"))
    if not isinstance(message_id, str) or not isinstance(thread_id, str):
        return None
    if received is None or sender is None:
        return None
    kept, cut = capped_body(await _text(body.get("body")))
    headers = _headers(body.get("internetMessageHeaders"))
    verdicts = auth_verdicts(headers.get("authentication-results", []))
    subject = body.get("subject")
    reply_to, reply_flag = reply_to_of(_reply_to(body.get("replyTo")))
    try:
        return MailMessage(
            message_id=message_id,
            thread_id=thread_id,
            received_at=received,
            sender=sender,
            sender_name=_sender_name(
                body.get("from")
            ),  # the customer-name check, and the reply's greeting (0054)
            subject=one_line(subject if isinstance(subject, str) else "", 998),
            body=kept,
            body_cut=cut,
            attachments=tuple(attachments[:MAX_ATTACHMENTS]),
            spf=verdicts["spf"],
            dkim=verdicts["dkim"],
            dmarc=verdicts["dmarc"],
            auto_submitted=_line(headers, "auto-submitted"),
            list_id=_line(headers, "list-id"),
            precedence=_line(headers, "precedence"),
            reply_to=reply_to,
            reply_to_flag=reply_flag,
            internet_message_id=message_id_header(body.get("internetMessageId")),
        )
    except ValidationError:
        return None


def _received(value: object) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when.astimezone(UTC) if when.tzinfo is not None else None


def _sender_name(value: object) -> str | None:
    """The name the sender gave (``from.emailAddress.name``); ``None`` if none, or if it is an address."""
    found = value.get("emailAddress") if isinstance(value, dict) else None
    name = found.get("name") if isinstance(found, dict) else None
    kept = one_line(name, MAX_NAME_CHARS) if isinstance(name, str) else ""
    return kept if kept and "@" not in kept else None


def _sender(value: object) -> str | None:
    found = value.get("emailAddress") if isinstance(value, dict) else None
    address = found.get("address") if isinstance(found, dict) else None
    return plain_address(address) if isinstance(address, str) else None


def _reply_to(value: object) -> list[str | None]:
    """Graph's ``replyTo`` recipients as addresses; ``None`` for an entry that holds no address."""
    if not isinstance(value, list):
        return []
    out: list[str | None] = []
    for item in value:
        found = item.get("emailAddress") if isinstance(item, dict) else None
        address = found.get("address") if isinstance(found, dict) else None
        out.append(address if isinstance(address, str) and address.strip() else None)
    return out


async def _text(value: object) -> str:
    """The body as plain text: text as it is; HTML parsed off the event loop, at most MAX_PARSED chars."""
    if not isinstance(value, dict) or not isinstance(value.get("content"), str):
        return ""
    content = str(value["content"])
    if str(value.get("contentType") or "").lower() == "html":
        return (await asyncio.to_thread(page_text, content[:MAX_PARSED]))[1]
    return content


def _headers(found: object) -> dict[str, list[str]]:
    """The message's headers by lowercase name, each name's values in order (top first)."""
    out: dict[str, list[str]] = {}
    for header in found if isinstance(found, list) else []:
        if (
            isinstance(header, dict)
            and isinstance(header.get("name"), str)
            and isinstance(header.get("value"), str)
        ):
            out.setdefault(str(header["name"]).lower(), []).append(str(header["value"]))
    return out


def _line(headers: Mapping[str, Sequence[str]], name: str) -> str | None:
    values = headers.get(name)
    return None if not values else one_line(values[0], 200) or None


def auth_verdicts(values: Sequence[str]) -> dict[str, AuthResult]:
    """SPF, DKIM and DMARC as Microsoft's own receiving servers judged them; ``unknown`` if they did not say.

    Exchange Online writes its verdict as the **topmost** ``Authentication-Results`` header. Since at
    least Dec 2026 it names itself first (``mx.microsoft.com 1; spf=pass (...) ...; dmarc=pass ...``,
    seen on both a work and an outlook.com mailbox, 18 Dec 2026); the older form had no name at all.
    Only that header counts, and only with no name or Microsoft's own: one lower down, or one naming
    another server, is a sender's own and is ignored (Exchange renames a sender's copy to
    ``Authentication-Results-Original``).
    """
    verdicts: dict[str, AuthResult] = {"spf": "unknown", "dkim": "unknown", "dmarc": "unknown"}
    if not values:
        return verdicts
    first = values[0].split(";", 1)[0]
    if "=" not in first and not _MICROSOFT_AUTHSERV.fullmatch(first.strip()):
        return verdicts
    seen: set[str] = set()
    for method, result in _VERDICT.findall(values[0]):
        kind, said = method.lower(), result.lower()
        if kind in seen:
            continue
        seen.add(kind)
        verdicts[kind] = said if said in AUTH_RESULTS else "unknown"  # one of AUTH_RESULTS, checked
    return verdicts


__all__ = [
    "DeltaPage",
    "Mailbox",
    "OutlookClient",
    "OutlookSender",
    "attachment_facts",
    "auth_verdicts",
    "cursor_from",
    "cut_down",
    "mailbox_path",
]
