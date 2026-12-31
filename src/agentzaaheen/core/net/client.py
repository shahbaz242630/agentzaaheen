"""The one outbound HTTP client: read-only JSON GETs (and named read queries) to an allowlisted host.

Every rule is checked in code before a byte leaves (SECURITY NET-1):
https only, the host must be on this client's allowlist and must be a name,
never an IP literal; no credentials in the URL; redirects are refused, not
followed (one exception, :meth:`JsonClient.get_redirected_bytes`, ADR-029);
responses are size-capped and must be a JSON object. Retries
(429, 5xx, timeouts, dropped connections, and a 403 that carries ``Retry-After``)
back off with full jitter and obey ``Retry-After``; a 403 saying the hourly
allowance is used up is reported as rate-limited, not as a refused key.
Errors carry a code and status only, never a body or header. Each call is
one client span named after the host (never the path, which can hold names),
with the final status, the attempts made and one event per retry (ADR-032).

One API reads only by ``POST`` (Cloudflare D1's SQL query). For it a client is
made with ``read_queries``: the exact SQL texts it may send, each a single
``SELECT`` written in code (no ``;``, no comment). :meth:`JsonClient.query_json`
sends only one of those, with a few plain number or text parameters; any other
text is refused before a byte leaves. The key itself must also be read-only,
so even a query that slipped through could not write (ADR-032, 27 Oct addendum).
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import random
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from types import TracebackType
from typing import Self
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr

from agentzaaheen.core.net.errors import NetError, NetErrorCode
from agentzaaheen.core.sdk import elapsed_ms, event, get_logger, note, say, span

_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
# The codes a retry's log line gives (each has plain words in the error catalogue).
RETRY_BUSY = "net.retry_busy"  # 429, or a vendor's 403 "slow down"
RETRY_SERVER_ERROR = "net.retry_server_error"  # 500, 502, 503, 504
_AUTH_STATUSES = frozenset({401, 403})
# Some vendors (GitHub) answer 403 when slowing a caller down; its headers tell it from a refused key.
_FORBIDDEN = 403
_MAX_PATH = 512
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_MAX_QUERY = 1024
_MAX_PARAMS = 8
_MAX_PARAM_CHARS = 64

Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class NetPolicy:
    """Limits for one client. The defaults suit a vendor's read API."""

    allowed_hosts: frozenset[str]
    connect_timeout_s: float = 5.0
    read_timeout_s: float = 20.0
    total_timeout_s: float = 60.0
    max_response_bytes: int = 5 * 1024 * 1024
    max_attempts: int = 4
    base_delay_s: float = 0.5
    max_delay_s: float = 30.0
    # False: "too many requests" is not tried again here but reported at once, with how long the vendor asked
    # to wait. For a caller that keeps its own pauses (``core.runner.pacing``).
    retry_busy: bool = True


@dataclass(frozen=True)
class DownloadPolicy:
    """Where one signed download link may point, and how much may be read from it (ADR-029).

    ``host_pattern`` must match the whole host name. The link is followed with
    no credentials at all: it is pre-signed by the vendor.
    """

    host_pattern: re.Pattern[str]
    max_bytes: int = 5 * 1024 * 1024
    timeout_s: float = 30.0


def check_host(host: str | None, policy: NetPolicy) -> str:
    """Return the lower-cased host if it is an allowlisted name (never an IP literal), else raise."""
    if not host:
        raise NetError(NetErrorCode.BLOCKED, "the url has no host")
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        raise NetError(NetErrorCode.BLOCKED, "ip-literal hosts are not allowed")
    if host.lower() not in policy.allowed_hosts:
        raise NetError(NetErrorCode.BLOCKED, "the host is not on this client's allowlist")
    return host.lower()


def check_base_url(base_url: str, policy: NetPolicy) -> str:
    """Return the cleaned base url, or raise ``NetError(BLOCKED)``."""
    parts = urlsplit(base_url)
    if parts.scheme != "https":
        raise NetError(NetErrorCode.BLOCKED, "only https is allowed")
    if parts.username is not None or parts.password is not None:
        raise NetError(NetErrorCode.BLOCKED, "credentials are never put in a url")
    if parts.query or parts.fragment:
        raise NetError(NetErrorCode.BLOCKED, "a base url carries no query or fragment")
    if parts.port is not None and parts.port != 443:
        raise NetError(NetErrorCode.BLOCKED, "only the default https port is allowed")
    host = check_host(parts.hostname, policy)
    return f"https://{host}{parts.path.rstrip('/')}"


def check_path(path: str) -> str:
    """Return ``path`` if it is a plain absolute path, else raise ``NetError(BLOCKED)``."""
    bad = (
        not path.startswith("/")
        or path.startswith("//")
        or len(path) > _MAX_PATH
        or any(ch in path for ch in "?#\\@ \t\r\n")
        or ".." in path.split("/")
        or "://" in path
    )
    if bad:
        raise NetError(NetErrorCode.BLOCKED, "the path is not a plain absolute path")
    return path


class JsonClient:
    """Read-only JSON GETs against one base url. Implements the SDK's ``JsonGetter``.

    ``secret_headers`` (e.g. ``Authorization``) are only ever placed in the
    request headers; they never appear in errors or log lines.
    """

    def __init__(  # noqa: PLR0913  # each is a separate, explicit knob
        self,
        base_url: str,
        *,
        policy: NetPolicy,
        headers: Mapping[str, str] | None = None,
        secret_headers: Mapping[str, SecretStr] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Sleep = asyncio.sleep,
        jitter: Callable[[], float] = random.random,
        download: DownloadPolicy | None = None,
        read_queries: frozenset[str] = frozenset(),
    ) -> None:
        self._base = check_base_url(base_url, policy)
        for sql in read_queries:
            check_read_query(sql)
        self._read_queries = read_queries
        self._policy = policy
        self._download = download
        self._transport = transport
        self._sleep = sleep
        self._jitter = jitter
        all_headers = {"Accept": "application/json", **(headers or {})}
        for name, value in (secret_headers or {}).items():
            all_headers[name] = value.get_secret_value()
        self._http = httpx.AsyncClient(
            headers=all_headers,
            timeout=httpx.Timeout(policy.read_timeout_s, connect=policy.connect_timeout_s),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )
        self._host = urlsplit(self._base).hostname or ""
        self._log = get_logger("agentzaaheen.net", host=self._host)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the connection pool."""
        await self._http.aclose()

    async def get_json(self, path: str, params: Mapping[str, str]) -> dict[str, object]:
        """GET ``path`` with ``params``; return the JSON object, retrying where it is safe.

        A failure carries ``GET <path>`` and the attempt it gave up on (``NetError.at``).
        """
        body = await self._send("GET", path, params)
        return _decode(body)

    async def query_json(self, path: str, sql: str, params: Sequence[int | str]) -> dict[str, object]:
        """POST one of this client's ``read_queries`` with ``params`` to ``path``; return the JSON object.

        Any other text is refused (``BLOCKED``) before a byte leaves. Retried like a GET: it only reads.
        """
        if sql not in self._read_queries:
            raise NetError(NetErrorCode.BLOCKED, "not one of this client's read queries").at("POST (refused)")
        if len(params) > _MAX_PARAMS or not all(_plain_param(value) for value in params):
            raise NetError(NetErrorCode.BLOCKED, "query parameters must be a few plain values").at(
                "POST (refused)"
            )
        body = await self._send("POST", path, {}, {"sql": sql, "params": list(params)})
        return _decode(body)

    async def get_json_list(self, path: str, params: Mapping[str, str]) -> list[object]:
        """Like :meth:`get_json`, for an endpoint that answers with a JSON array."""
        body = await self._send("GET", path, params)
        return _decode_list(body)

    async def _send(
        self, method: str, path: str, params: Mapping[str, str], body: dict[str, object] | None = None
    ) -> bytes:
        """The body of a 200 answer to ``method`` ``path``, retrying where it is safe (reads only)."""
        started = time.monotonic()
        attributes = {**self._span_attributes(), "http.request.method": method}
        with span(f"{method} {self._host}", kind="client", attributes=attributes) as current:
            try:
                answer, attempts = await self._send_retrying(method, path, params, body)
            except NetError as exc:
                current.set_attribute("agentzaaheen.attempts", exc.attempt or 0)
                if exc.status is not None:
                    current.set_attribute("http.response.status_code", exc.status)
                say(
                    self._log,
                    "net_failed",
                    host=self._host,
                    attempt=exc.attempt,
                    duration_ms=elapsed_ms(started),
                    http_status=exc.status,
                    code=exc.net_code.value,
                )
                raise
            current.set_attribute("http.response.status_code", 200)
            say(
                self._log,
                "net_answered",
                host=self._host,
                attempt=attempts,
                duration_ms=elapsed_ms(started),
                http_status=200,
            )
            return answer

    def _span_attributes(self) -> dict[str, str | int]:
        return {"server.address": self._host, "http.request.method": "GET"}

    async def _send_retrying(
        self, method: str, path: str, params: Mapping[str, str], body: dict[str, object] | None
    ) -> tuple[bytes, int]:
        """The body of a 200 answer and the attempt that got it."""
        try:
            url = self._base + check_path(path)
        except NetError as exc:
            raise exc.at(f"{method} (refused path)") from None  # never echo a path we refused
        attempt = 0
        try:
            check_host(urlsplit(url).hostname, self._policy)
            for attempt in range(1, self._policy.max_attempts + 1):
                last = attempt == self._policy.max_attempts
                try:
                    async with asyncio.timeout(self._policy.total_timeout_s):
                        outcome = await self._attempt(method, url, params, body)
                except TimeoutError:  # our own whole-response deadline, not httpx's per-read one
                    if last:
                        raise NetError(NetErrorCode.TIMEOUT, "the response took too long in total") from None
                    await self._back_off(attempt, None, path, NetErrorCode.TIMEOUT.value)
                    continue
                except NetError as exc:
                    if last or exc.net_code not in {NetErrorCode.TIMEOUT, NetErrorCode.UNAVAILABLE}:
                        raise
                    await self._back_off(attempt, None, path, exc.net_code.value)
                    continue
                if isinstance(outcome, bytes):
                    note("agentzaaheen.attempts", attempt)
                    return outcome, attempt
                status, retry_after = outcome
                busy = status in {_FORBIDDEN, 429}
                if last or (busy and not self._policy.retry_busy):
                    code = NetErrorCode.RATE_LIMITED if busy else NetErrorCode.SERVER_ERROR
                    error = NetError(code, "gave up after retries", status=status)
                    error.retry_after_s = _seconds(retry_after)
                    raise error
                await self._back_off(attempt, retry_after, path, f"http_{status}", status=status)
        except NetError as exc:
            exc.at(f"{method} {path}", attempt or None, self._policy.max_attempts)
            raise
        raise AssertionError("unreachable: the last attempt always returns or raises")  # pragma: no cover

    async def _attempt(
        self, method: str, url: str, params: Mapping[str, str], body: dict[str, object] | None
    ) -> bytes | tuple[int, str | None]:
        """One request: the body of a 200 answer, or ``(status, Retry-After)`` when a retry may help."""
        try:
            async with self._http.stream(method, url, params=dict(params), json=body) as response:
                status = response.status_code
                if status in _RETRY_STATUSES:
                    return status, response.headers.get("Retry-After")
                if status == _FORBIDDEN and response.headers.get("Retry-After") is not None:
                    return status, response.headers.get("Retry-After")  # a vendor's 403 "slow down" (GitHub)
                if status == _FORBIDDEN and response.headers.get("X-RateLimit-Remaining") == "0":
                    raise NetError(
                        NetErrorCode.RATE_LIMITED, "the hourly request allowance is used up", status=status
                    )
                self._refuse_status(status)
                answer = await self._read_capped(response)
        except httpx.TimeoutException:
            raise NetError(NetErrorCode.TIMEOUT, "the request timed out") from None
        except httpx.TransportError:
            raise NetError(NetErrorCode.UNAVAILABLE, "could not reach the host") from None
        except httpx.DecodingError:
            raise NetError(NetErrorCode.BAD_RESPONSE, "the answer could not be unpacked") from None
        return answer

    async def get_redirected_bytes(self, path: str, params: Mapping[str, str]) -> bytes:
        """GET ``path`` (with our headers), expect a redirect to a signed link, and read that link.

        One redirect only; the link must be https, on the default port, carry no
        credentials and match this client's ``DownloadPolicy``. Our headers
        (the token) are never sent to it. Not retried: the caller asks again.
        """
        if self._download is None:
            raise NetError(NetErrorCode.BLOCKED, "this client has no download policy").at("GET (download)")
        try:
            url = self._base + check_path(path)
        except NetError as exc:
            raise exc.at("GET (refused path)") from None
        where = f"GET {path} (download)"
        with span(f"GET {self._host} (download)", kind="client", attributes=self._span_attributes()):
            try:
                async with asyncio.timeout(self._policy.total_timeout_s):
                    link = await self._signed_link(url, params)
                return await self._read_link(link, self._download)
            except TimeoutError:
                raise NetError(NetErrorCode.TIMEOUT, "the download took too long").at(where) from None
            except NetError as exc:
                raise exc.at(where) from None

    async def _signed_link(self, url: str, params: Mapping[str, str]) -> str:
        try:
            async with self._http.stream("GET", url, params=dict(params)) as response:
                status = response.status_code
                location: str = response.headers.get("Location", "")
        except httpx.TimeoutException:
            raise NetError(NetErrorCode.TIMEOUT, "the request timed out") from None
        except httpx.TransportError:
            raise NetError(NetErrorCode.UNAVAILABLE, "could not reach the host") from None
        if status not in _REDIRECTS:
            if status == 200:
                raise NetError(NetErrorCode.BAD_RESPONSE, "expected a download link", status=status)
            refuse_status(status)
        if not location:
            raise NetError(NetErrorCode.BAD_RESPONSE, "the redirect has no link", status=status)
        return location

    async def _read_link(self, link: str, download: DownloadPolicy) -> bytes:
        check_download_link(link, download)
        async with httpx.AsyncClient(
            headers={"Accept": "*/*"},
            timeout=httpx.Timeout(download.timeout_s, connect=self._policy.connect_timeout_s),
            follow_redirects=False,
            trust_env=False,
            transport=self._transport,
        ) as plain:
            try:
                async with asyncio.timeout(download.timeout_s), plain.stream("GET", link) as response:
                    refuse_status(response.status_code)
                    body = await read_capped(response, download.max_bytes)
            except TimeoutError:
                raise NetError(NetErrorCode.TIMEOUT, "the download took too long") from None
            except httpx.TimeoutException:
                raise NetError(NetErrorCode.TIMEOUT, "the download timed out") from None
            except httpx.TransportError:
                raise NetError(NetErrorCode.UNAVAILABLE, "could not reach the download host") from None
        say(self._log, "net_download", download_host=urlsplit(link).hostname, bytes=len(body))
        return body

    @staticmethod
    def _refuse_status(status: int) -> None:
        refuse_status(status)

    async def _read_capped(self, response: httpx.Response) -> bytes:
        return await read_capped(response, self._policy.max_response_bytes)

    async def _back_off(
        self, attempt: int, retry_after: str | None, path: str, reason: str, *, status: int | None = None
    ) -> None:
        delay = self._jitter() * min(self._policy.max_delay_s, self._policy.base_delay_s * 2 ** (attempt - 1))
        delay = max(delay, _seconds(retry_after) or 0.0)
        delay = min(delay, self._policy.max_delay_s)
        if status is None:
            say(self._log, "net_retry", path=path, attempt=attempt, reason=reason, delay_s=round(delay, 2))
        else:  # the log names a code with plain words (and the status); the trace keeps "http_<status>"
            said = RETRY_BUSY if status in {_FORBIDDEN, 429} else RETRY_SERVER_ERROR
            say(
                self._log,
                "net_retry",
                path=path,
                attempt=attempt,
                reason=said,
                http_status=status,
                delay_s=round(delay, 2),
            )
        event("retry", {"agentzaaheen.attempt": attempt, "agentzaaheen.reason": reason})
        await self._sleep(delay)


def _seconds(retry_after: str | None) -> float | None:
    """A ``Retry-After`` header's whole seconds (``None``: none given, or a date, which we do not read)."""
    text = (retry_after or "").strip()
    return float(text) if text.isascii() and text.isdigit() else None


def check_read_query(sql: str) -> str:
    """Return ``sql`` if it is one plain ``SELECT`` (no ``;``, no comment, not too long), else raise."""
    if (
        not sql.startswith("SELECT ")
        or len(sql) > _MAX_QUERY
        or any(mark in sql for mark in (";", "--", "/*"))
        or not sql.isprintable()
    ):
        raise ValueError("a read query is one plain SELECT, written in code")
    return sql


def _plain_param(value: object) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, str) and len(value) <= _MAX_PARAM_CHARS and value.isprintable()


def check_download_link(link: str, download: DownloadPolicy) -> None:
    """Raise ``NetError(BLOCKED)`` unless ``link`` is a plain https link to an allowed download host."""
    parts = urlsplit(link)
    if (
        parts.scheme != "https"
        or parts.username is not None
        or parts.password is not None
        or parts.port not in {None, 443}
        or not download.host_pattern.fullmatch(parts.hostname or "")
    ):
        raise NetError(NetErrorCode.BLOCKED, "the download link points somewhere not allowed")


def refuse_status(status: int) -> None:
    """Raise unless ``status`` is a plain 200: redirects, auth refusals and errors all stop here."""
    if 300 <= status < 400:  # the 3xx range
        raise NetError(NetErrorCode.BLOCKED, "redirects are never followed", status=status)
    if status in _AUTH_STATUSES:
        raise NetError(NetErrorCode.AUTH, "the credential was refused", status=status)
    if status != 200:  # only a plain OK carries a body we trust
        raise NetError(NetErrorCode.CLIENT_ERROR, "the request was refused", status=status)


async def read_capped(response: httpx.Response, limit: int) -> bytes:
    """The body, refused as soon as it is (or says it will be) over ``limit`` bytes."""
    declared = response.headers.get("Content-Length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        raise NetError(NetErrorCode.TOO_LARGE, "the response is over the size cap", status=200)
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > limit:
            raise NetError(NetErrorCode.TOO_LARGE, "the response is over the size cap", status=200)
        chunks.append(chunk)
    return b"".join(chunks)


def decode_object(body: bytes) -> dict[str, object]:
    """The body as a JSON object, or ``NetError(BAD_RESPONSE)``."""
    return _decode(body)


def _decode_list(body: bytes) -> list[object]:
    try:
        value = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise NetError(NetErrorCode.BAD_RESPONSE, "the response is not JSON", status=200) from None
    if not isinstance(value, list):
        raise NetError(NetErrorCode.BAD_RESPONSE, "the response is not a JSON array", status=200)
    return value


def _decode(body: bytes) -> dict[str, object]:
    try:
        value = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise NetError(NetErrorCode.BAD_RESPONSE, "the response is not JSON", status=200) from None
    if not isinstance(value, dict):
        raise NetError(NetErrorCode.BAD_RESPONSE, "the response is not a JSON object", status=200)
    return value
