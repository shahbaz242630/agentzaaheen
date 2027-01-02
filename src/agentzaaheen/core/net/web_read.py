"""Read one public web page as plain text (F15 slice 2, ADR-SEC-013).

:func:`read_page` fetches one ``https`` page for an agent's ``web.read`` tool.
Before a byte leaves, the address is checked (https only, port 443, a public
name, never an IP number, no user or password, at most :data:`MAX_URL`
characters; the fragment is dropped) and every DNS answer must be public; the
connection goes to that exact IP number, with the name kept for TLS and Host
(**pinned**, as for custom MCP servers). At most :data:`MAX_REDIRECTS`
redirects are followed, each new address checked and pinned again. The site's
``robots.txt`` is honoured. Only status 200 and ``text/html``, ``text/plain``
or ``application/xhtml+xml`` are read, at most :data:`MAX_BYTES`, within
:data:`DEADLINE_S` seconds.

Nothing of ours goes with the request but a fixed user agent: no cookies, no
key, no name. HTML becomes plain text in code (scripts, styles and hidden
parts dropped). Prices that stand only in such hidden data are left out on
purpose: they can be out of date (mem0.ai, 1 Jan 2027: two plans its page no
longer sells). The text is someone else's words: the door shows it to the
model wrapped as untrusted. Log lines name the host and a code only, never
the path, the query or the page's text.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from agentzaaheen.core.net.errors import NetError, NetErrorCode
from agentzaaheen.core.net.public import (
    LOCAL_SUFFIXES,
    METADATA_NAMES,
    Resolver,
    check_public,
    is_ip_literal,
    pinned_base,
    resolve,
)
from agentzaaheen.core.sdk import elapsed_ms, get_logger, say

USER_AGENT = "AgentZaaheenReader/1.0"
DEADLINE_S = 15.0
MAX_URL = 512
MAX_REDIRECTS = 3
MAX_BYTES = 2 * 1024 * 1024
MAX_ROBOTS_BYTES = 256 * 1024
MAX_TEXT = 20_000
MAX_PARSED = 512 * 1024  # characters of HTML parsed at most
MAX_TITLE = 200
KINDS = frozenset({"text/html", "text/plain", "application/xhtml+xml"})
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
# A host ending in a number is an IP number in another form ("127.1", "2130706433", "0x7f000001").
_NUMBER_HOST = re.compile(r"(?:[a-z0-9._-]*\.)?(?:\d+|0x[0-9a-f]*)")
_NUMBERS = re.compile(r"(?:(?:\d+|0x[0-9a-f]*)(?:\.|$))+")  # nothing but numbers
_NOT_IN_A_HOST = re.compile(r"[^a-z0-9.:_-]")  # (the colon is for an IPv6 number)
_DOTS = ".\u3002\uff0e\uff61"  # the dot, and the three other dots an international name may be written with
_SPACES = re.compile(r"[ \t\f\v]+")
_BLANKS = re.compile(r"\n{3,}")
_SKIPPED = frozenset({"script", "style", "noscript", "template", "svg", "iframe", "object", "head"})
_BLOCKS = frozenset(
    {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "header",
     "footer", "nav", "main", "aside", "pre", "blockquote", "table", "ul", "ol", "dd", "dt", "hr"}
)  # fmt: skip
_VOID = frozenset(
    {"br", "hr", "img", "input", "meta", "link", "area", "base", "col", "embed", "source", "wbr"}
)


@dataclass(frozen=True)
class Page:
    """One page read: where it ended up, its title, its text (``cut``: only the start is here)."""

    url: str
    title: str
    text: str
    cut: bool


class BadlyWrittenAddressError(NetError):
    """The address is only written wrong, so writing it right may help: no safety rule was broken.

    Any other refusal (an IP number, a local name, a user or password, another port) is a plain
    :class:`NetError`: nobody is ever told to put such an address right.
    """

    def __init__(self, message: str) -> None:
        super().__init__(NetErrorCode.BLOCKED, message)


def _refuse_forbidden(host: str) -> None:
    """Refuse an IP number or a local name, also one that would be there once its odd characters are out."""
    bare = _NOT_IN_A_HOST.sub("", host).rstrip(".")
    if is_ip_literal(host) or is_ip_literal(bare) or _NUMBER_HOST.fullmatch(host) or _NUMBERS.fullmatch(bare):
        raise NetError(NetErrorCode.BLOCKED, "an address must be a name, not an IP number")
    for name in (host, bare):
        if name == "localhost" or name in METADATA_NAMES or name.endswith(LOCAL_SUFFIXES):
            raise NetError(NetErrorCode.BLOCKED, "only public addresses are allowed")


def check_page_url(url: str) -> str:
    """The cleaned address (no fragment), or ``NetError(BLOCKED)`` saying why in plain words.

    The safety rules come first, so an address that breaks one is never called only badly written.
    """
    if len(url) > MAX_URL:
        raise BadlyWrittenAddressError("the address is too long")
    try:
        parts = urlsplit(url.strip())
    except ValueError:  # e.g. an open bracket in the host name
        raise BadlyWrittenAddressError("the address is not written correctly") from None
    if parts.username is not None or parts.password is not None:
        raise NetError(NetErrorCode.BLOCKED, "an address may not carry a user or password")
    try:  # an international name in its ASCII form (also refuses empty or over-long labels)
        host = (parts.hostname or "").rstrip(_DOTS).encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError:
        raise BadlyWrittenAddressError("the address has an unusable host name") from None
    _refuse_forbidden(host)
    try:
        port = parts.port
    except ValueError:
        raise BadlyWrittenAddressError("the address has a bad port") from None
    if port is not None and port != 443:  # the https port
        raise NetError(NetErrorCode.BLOCKED, "only the default https port is allowed")
    if parts.scheme != "https":
        raise BadlyWrittenAddressError("only https addresses are allowed")
    if _NOT_IN_A_HOST.search(host):
        raise BadlyWrittenAddressError("the host name has a space or another character no host name has")
    if not host or "." not in host:
        raise BadlyWrittenAddressError("the address needs a full public host name")
    path = parts.path or "/"
    if any(ch == "\\" or ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in path + parts.query):
        raise BadlyWrittenAddressError("the address has odd characters")
    return f"https://{host}{path}" + (f"?{parts.query}" if parts.query else "")


def _named_host(url: str) -> str | None:
    """The host an address names, for the log; ``None`` unless it is written as a host: never free text."""
    try:
        host = urlsplit(url.strip()).hostname or ""
    except ValueError:
        return None
    return host[:253] if host and not _NOT_IN_A_HOST.search(host) else None  # 253: the longest there is


class _Text(HTMLParser):
    """Plain text from HTML: visible words only, blocks on their own lines, the title apart."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title: list[str] = []
        self._skipped: list[str] = []  # the open tags whose contents are not shown (closed by name)
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        names = {name for name, _ in attrs}
        hidden = (
            "hidden" in names
            or any(name == "aria-hidden" and value == "true" for name, value in attrs)
            or any(
                name == "style" and value and "display:none" in value.replace(" ", "")
                for name, value in attrs
            )
        )
        if tag == "title":
            self._in_title = True
        elif (tag in _SKIPPED or hidden) and tag not in _VOID and tag != "head":
            self._skipped.append(tag)
        if tag in _BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        elif tag in self._skipped:  # close up to the matching open tag (bad HTML never hides the rest)
            while self._skipped and self._skipped.pop() != tag:
                pass
        if tag in _BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title.append(data)
        elif not self._skipped:
            self.parts.append(data)


def page_text(html: str) -> tuple[str, str]:
    """``(title, text)`` of an HTML page: what a reader sees, as plain text."""
    parser = _Text()
    parser.feed(html)
    parser.close()
    return _clean(" ".join(parser.title))[:MAX_TITLE], _clean("".join(parser.parts))


def _clean(text: str) -> str:
    lines = (_SPACES.sub(" ", line).strip() for line in _CONTROL.sub("", text).split("\n"))
    return _BLANKS.sub("\n\n", "\n".join(lines)).strip()


async def read_page(
    url: str,
    *,
    resolver: Resolver = resolve,
    transport: httpx.AsyncBaseTransport | None = None,
    deadline_s: float = DEADLINE_S,
) -> Page:
    """Read one public page as text; ``NetError`` (with our own words) if it may not or cannot be read."""
    log = get_logger("agentzaaheen.net.web_read")
    started = time.monotonic()
    try:
        address = check_page_url(url)
    except NetError as exc:
        say(
            log,
            "web_read_failed",
            host=_named_host(url),
            code=exc.net_code.value,
            duration_ms=elapsed_ms(started),
        )
        raise
    host = urlsplit(address).hostname or ""
    try:
        async with asyncio.timeout(deadline_s):
            page = await _follow(address, resolver, transport)
    except TimeoutError:
        error = NetError(NetErrorCode.TIMEOUT, "the page did not finish loading in time")
        say(log, "web_read_failed", host=host, code=error.net_code.value, duration_ms=elapsed_ms(started))
        raise error from None
    except NetError as exc:
        say(log, "web_read_failed", host=host, code=exc.net_code.value, duration_ms=elapsed_ms(started))
        raise
    except Exception:  # noqa: BLE001  # whatever a hostile page does, it is a failed read, never a crashed run
        error = NetError(NetErrorCode.BAD_RESPONSE, "the page could not be read")
        say(log, "web_read_failed", host=host, code=error.net_code.value, duration_ms=elapsed_ms(started))
        raise error from None
    final = urlsplit(page.url).hostname or ""
    say(log, "web_read_done", host=final, chars=len(page.text), duration_ms=elapsed_ms(started))
    return page


async def _follow(address: str, resolver: Resolver, transport: httpx.AsyncBaseTransport | None) -> Page:
    for _ in range(MAX_REDIRECTS + 1):
        if not await _robots_allow(address, resolver, transport):
            raise NetError(NetErrorCode.BLOCKED, "the site asks robots not to read that page")
        status, kind, charset, location, body = await _get(address, resolver, transport, MAX_BYTES)
        if 300 <= status < 400:  # the 3xx range
            if not location:
                raise NetError(NetErrorCode.BAD_RESPONSE, "a redirect without an address", status=status)
            address = check_page_url(urljoin(address, location))
            continue
        _refuse(status)
        if kind not in KINDS:
            raise NetError(NetErrorCode.BAD_RESPONSE, "the page is not text or HTML", status=status)
        words = _decoded(body, charset)
        if kind == "text/plain":
            title, text = "", _clean(words)
        else:  # parsed off the event loop, and at most MAX_PARSED characters of it (hostile HTML can be slow)
            title, text = await asyncio.to_thread(page_text, words[:MAX_PARSED])
        unread = kind != "text/plain" and len(words) > MAX_PARSED  # the page goes on past what was parsed
        return Page(url=address, title=title, text=text[:MAX_TEXT], cut=unread or len(text) > MAX_TEXT)
    raise NetError(NetErrorCode.BLOCKED, "too many redirects")


async def _robots_allow(address: str, resolver: Resolver, transport: httpx.AsyncBaseTransport | None) -> bool:
    """Whether the site's robots.txt lets us read ``address`` (no usable robots.txt: yes)."""
    parts = urlsplit(address)
    robots = f"https://{parts.hostname}/robots.txt"
    try:
        status, kind, charset, _, body = await _get(robots, resolver, transport, MAX_ROBOTS_BYTES)
    except NetError as exc:
        if exc.net_code is NetErrorCode.BLOCKED:
            raise
        return True  # a site with no reachable robots.txt sets no rules
    if status >= 500:  # the site is broken: read nothing for now (RFC 9309)
        return False
    if status != 200 or kind not in {"text/plain", ""}:  # HTTP OK; anything else sets no rules
        return True
    rules = RobotFileParser()
    rules.parse(_decoded(body, charset).splitlines())
    return rules.can_fetch(USER_AGENT, address)


async def _get(
    address: str, resolver: Resolver, transport: httpx.AsyncBaseTransport | None, limit: int
) -> tuple[int, str, str | None, str | None, bytes]:
    """One GET to the pinned address: (status, kind, charset, redirect target, body up to ``limit``).

    Every checked number of the name is tried in turn, IPv4 first, until one connects: a site's
    first number can be unreachable from here (seen 5 Dec: one of zaaheen.com's two IPv6 numbers),
    which browsers quietly step past. Only a failed connect moves on; nothing was sent by then.
    """
    parts = urlsplit(address)
    host = parts.hostname or ""
    numbers = sorted(await check_public(host, resolver), key=lambda number: ":" in number)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    failure = NetError(NetErrorCode.UNAVAILABLE, "could not reach the site")
    for number in numbers:
        try:
            return await _get_from(pinned_base(number) + path, host, transport, limit)
        except _ConnectFailedError as exc:
            failure = exc.error
    raise failure


class _ConnectFailedError(Exception):
    """A connect to one number failed before anything was sent: the next number may be tried."""

    def __init__(self, error: NetError) -> None:
        super().__init__(str(error))
        self.error = error


async def _get_from(
    target: str, host: str, transport: httpx.AsyncBaseTransport | None, limit: int
) -> tuple[int, str, str | None, str | None, bytes]:
    headers = {
        "Host": host,
        "User-Agent": USER_AGENT,
        "Accept": "text/html, text/plain;q=0.9",
        "Accept-Encoding": "identity",  # no compression: the size cap counts what really arrives
    }
    async with httpx.AsyncClient(
        headers=headers,
        timeout=httpx.Timeout(DEADLINE_S, connect=5.0),
        follow_redirects=False,
        trust_env=False,
        transport=transport,
    ) as http:
        try:
            async with http.stream("GET", target, extensions={"sni_hostname": host}) as response:
                content_type = response.headers.get("Content-Type", "")
                kind = content_type.split(";")[0].strip().lower()
                charset = _charset(content_type)
                location = response.headers.get("Location")
                body = b"" if response.status_code != 200 else await _capped(response, limit)
                return response.status_code, kind, charset, location, body
        except httpx.ConnectTimeout:
            raise _ConnectFailedError(NetError(NetErrorCode.TIMEOUT, "the site took too long")) from None
        except httpx.ConnectError:
            raise _ConnectFailedError(
                NetError(NetErrorCode.UNAVAILABLE, "could not reach the site")
            ) from None
        except httpx.TimeoutException:
            raise NetError(NetErrorCode.TIMEOUT, "the site took too long") from None
        except httpx.TransportError:
            raise NetError(NetErrorCode.UNAVAILABLE, "could not reach the site") from None
        except (httpx.RequestError, httpx.InvalidURL, UnicodeError):
            raise NetError(NetErrorCode.BAD_RESPONSE, "the site's answer could not be read") from None


def _charset(content_type: str) -> str | None:
    match = re.search(r"charset=([A-Za-z0-9_\-]{1,40})", content_type)
    return None if match is None else match.group(1)


def _decoded(body: bytes, charset: str | None) -> str:
    """The body as text in its declared charset; UTF-8 (with replacements) if that is unknown or unusable."""
    try:
        return body.decode(charset or "utf-8", errors="replace")
    except (LookupError, UnicodeError):
        return body.decode("utf-8", errors="replace")


async def _capped(response: httpx.Response, limit: int) -> bytes:
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > limit:
            raise NetError(NetErrorCode.TOO_LARGE, "the page is over the size cap", status=200)
        chunks.append(chunk)
    return b"".join(chunks)


def _refuse(status: int) -> None:
    if status == 200:  # only a plain OK carries a page
        return
    if status in {401, 403}:
        raise NetError(NetErrorCode.PAGE_CLOSED, "the site does not let us read that page", status=status)
    if status == 429:
        raise NetError(NetErrorCode.RATE_LIMITED, "the site is busy", status=status)
    if status >= 500:  # the site's own errors
        raise NetError(NetErrorCode.SERVER_ERROR, "the site had an error", status=status)
    raise NetError(NetErrorCode.CLIENT_ERROR, "the site refused the request", status=status)


__all__ = ["BadlyWrittenAddressError", "Page", "check_page_url", "page_text", "read_page"]
