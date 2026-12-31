"""Push messages to the Chairman's phone through ntfy (ADR-031): the core's only outbound message.

One POST of plain text to ``https://<allowlisted host>/<topic>``. The topic is
a secret (whoever knows it can read the messages), so it is a ``SecretStr``
and never appears in a url we log, an error or a log line. The text and
title must already be built from a fixed template (``core.notify``); this
client only checks their size and that they are single, printable lines
(an alert), or several printable lines under :data:`MAX_LINES_BYTES` (the
morning briefing, :meth:`PushClient.send_lines`; ntfy's own limit is 4096).
No redirects, no retries: a failed send is reported, never repeated.

A project's name may be in any script. HTTP headers carry ASCII only, so a title
with anything else goes as an RFC 2047 encoded word, which ntfy reads
(docs.ntfy.sh/publish, 31 Dec 2026). A title is never the reason an alert is lost:
marks that print nothing are taken out, and one over :data:`MAX_TITLE` characters is
shortened in its middle, so what happened, at its end, is always read.

Sends go over IPv4 only. ntfy.sh counts its free daily allowance (250
messages) per IPv4 address but per IPv6 /64 block, and a hosting provider
(OVH) puts many customers' servers in one /64: on 2 Dec 2026 the server's
IPv6 block had used 250 of 250 while it had sent 5. Over IPv4 the
allowance is ours alone.
"""

from __future__ import annotations

import base64
import re
import unicodedata
from collections.abc import Sequence
from types import TracebackType
from typing import Self

import httpx
from pydantic import SecretStr

from agentzaaheen.core.net.client import NetPolicy, check_host
from agentzaaheen.core.net.errors import NetError, NetErrorCode
from agentzaaheen.core.sdk import contains_secret, get_logger, say, span

NTFY_HOST = "ntfy.sh"
MAX_MESSAGE_BYTES = 1024
MAX_LINES_BYTES = 3584
MAX_TITLE = 120
_TOPIC = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_PRIORITY = frozenset({"default", "high"})
_OK = range(200, 300)
_RATE_LIMITED = 429
IPV4_ANY = "0.0.0.0"  # noqa: S104  # nosec B104  # the source address of an outgoing call: picks IPv4


def _refusal_code(status: int) -> NetErrorCode:
    """Why the push service said no: "slow down" and "broken on its side" are not our bug."""
    if status == _RATE_LIMITED:
        return NetErrorCode.RATE_LIMITED
    if status >= 500:
        return NetErrorCode.SERVER_ERROR
    return NetErrorCode.CLIENT_ERROR


def usable_topic(topic: str) -> bool:
    """Whether ``topic`` can be our ntfy topic: 16-64 letters, digits, ``-`` or ``_`` (hard to guess)."""
    return _TOPIC.fullmatch(topic) is not None


# Joiners print nothing but shape the letters around them (Persian, Hindi, joined emoji): kept in a text.
_JOINER = "\u200d"
_FLAG = re.compile("[\U0001f1e6-\U0001f1ff]")  # a flag is two of these
_FLAGS_END = re.compile("[\U0001f1e6-\U0001f1ff]+$")
_JOINERS = frozenset({_JOINER, "\u200c"})


def _shown(text: str) -> str:
    """``text`` without the marks that print nothing (direction marks could reorder what is read)."""
    return "".join(c for c in text if c in _JOINERS or unicodedata.category(c) != "Cf")


def _flags_before(text: str) -> int:
    """How many flag letters ``text`` ends with."""
    return len(text) - len(_FLAGS_END.sub("", text))


def _splits(text: str, at: int) -> bool:
    """Whether cutting ``text`` before ``at`` would break one written character (an accent, an emoji)."""
    after, before = text[at], text[at - 1]
    return (
        before == _JOINER
        or after in _JOINERS
        or unicodedata.category(after).startswith("M")
        or "\U0001f3fb" <= after <= "\U0001f3ff"  # an emoji's skin tone
        or (_FLAG.match(after) is not None and _flags_before(text[:at]) % 2 == 1)
    )


def title_line(title: str) -> str:
    """``title`` as one printable line of at most :data:`MAX_TITLE` characters, its start and end kept."""
    line = " ".join("".join(c if c.isprintable() or c in _JOINERS else " " for c in _shown(title)).split())
    if len(line) <= MAX_TITLE:
        return line
    head = tail = (MAX_TITLE - 1) // 2
    start = len(line) - tail
    while head > 1 and _splits(line, head):
        head -= 1
    while start < len(line) - 1 and _splits(line, start):
        start += 1
    return f"{line[:head].rstrip()}…{line[start:].lstrip()}"


def _header(line: str) -> str:
    """``line`` as an HTTP header may carry it: as it is, or as an RFC 2047 encoded word."""
    if line.isascii():
        return line
    return f"=?UTF-8?B?{base64.b64encode(line.encode()).decode('ascii')}?="


def _plain_line(text: str, limit: int) -> str:
    text = _shown(text)
    printable = all(c.isprintable() or c in _JOINERS for c in text)
    if not text or len(text.encode()) > limit or not printable:
        raise NetError(NetErrorCode.BLOCKED, "a push message must be one short printable line")
    return text


class PushClient:
    """Sends short alerts to one secret ntfy topic."""

    def __init__(
        self,
        topic: SecretStr,
        *,
        host: str = NTFY_HOST,
        allowed_hosts: frozenset[str] = frozenset({NTFY_HOST}),
        timeout_s: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not usable_topic(topic.get_secret_value()):
            raise NetError(NetErrorCode.BLOCKED, "the ntfy topic must be 16-64 letters, digits, - or _")
        self._host = check_host(host, NetPolicy(allowed_hosts=allowed_hosts))
        self._topic = topic
        if transport is None:  # IPv4 only: binding to 0.0.0.0 makes every connection IPv4 (see above)
            transport = httpx.AsyncHTTPTransport(local_address=IPV4_ANY)
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_s), follow_redirects=False, trust_env=False, transport=transport
        )
        self._log = get_logger("agentzaaheen.push", host=self._host)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the connection pool."""
        await self._http.aclose()

    async def send(self, title: str, message: str, *, priority: str = "default") -> None:
        """Send one alert. Raises ``NetError`` if it was refused or could not be sent."""
        await self._post(title, _plain_line(message, MAX_MESSAGE_BYTES), priority)

    async def send_lines(self, title: str, lines: Sequence[str], *, priority: str = "default") -> None:
        """Send one message of several printable lines (the morning briefing). Raises ``NetError``."""
        body = "\n".join(_plain_line(line, MAX_LINES_BYTES) for line in lines)
        if not lines or len(body.encode()) > MAX_LINES_BYTES:
            raise NetError(NetErrorCode.BLOCKED, "a push message must be a few short printable lines")
        await self._post(title, body, priority)

    async def _post(self, title: str, message: str, priority: str) -> None:
        if priority not in _PRIORITY:
            raise NetError(NetErrorCode.BLOCKED, "unknown push priority")
        if contains_secret(title) or contains_secret(message):  # before anything leaves (F11 slice 3)
            say(self._log, "push_secret_refused")
            raise NetError(NetErrorCode.BLOCKED, "a push message must never hold a key, token or password")
        line = title_line(title)
        if not line:
            raise NetError(NetErrorCode.BLOCKED, "a push message needs a title")
        headers = {"Title": _header(line), "Priority": priority, "Content-Type": "text/plain"}
        body = message.encode()
        url = f"https://{self._host}/{self._topic.get_secret_value()}"
        attributes = {"server.address": self._host, "http.request.method": "POST"}  # never the topic
        with span(f"POST {self._host}", kind="client", attributes=attributes) as current:
            try:
                response = await self._http.post(url, content=body, headers=headers)
            except httpx.TimeoutException:
                say(self._log, "push_failed", http_status=None, code=NetErrorCode.TIMEOUT.value)
                raise NetError(NetErrorCode.TIMEOUT, "the push service did not answer in time") from None
            except httpx.TransportError:
                say(self._log, "push_failed", http_status=None, code=NetErrorCode.UNAVAILABLE.value)
                raise NetError(NetErrorCode.UNAVAILABLE, "could not reach the push service") from None
            status = response.status_code
            current.set_attribute("http.response.status_code", status)
            if status not in _OK:
                code = _refusal_code(status)
                say(self._log, "push_failed", http_status=status, code=code.value)
                raise NetError(code, "the push service refused it", status=status)
        say(self._log, "push_sent", bytes=len(body), priority=priority)
