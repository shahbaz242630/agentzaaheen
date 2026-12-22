"""Uptime probes: one GET that reads only the status line, to an allowlisted address (F03 slice 4).

The same rules as the JSON client, checked before a byte leaves: https only,
default port, a host on this probe's allowlist that is a name (never an IP
literal), no credentials, no query, a plain path. Redirects are reported, not
followed. The connection is closed as soon as the status line arrives: the
page is never read, so nothing a server sends can reach Agent Zaaheen. Only a
connect that takes too long is tried again, on a fresh connection, up to
``CONNECT_ATTEMPTS`` times inside the one time limit: nothing was sent yet, and
a fresh connection takes a new route (18 Dec 2026: about 1 in 10 connects from
our server to one Cloudflare number lost every packet, while a second connect
got through at once). Most tries are short, so a few lost ones in a row do not
use up the limit and look like an outage (22 Dec 2026); some wait longer, for
an address that is only slow. Any other failure is what the card shows.

The time reported (``elapsed_ms``) is the connect try that answered, never the tries given up before it:
those are packets lost on the way, not a slow site (22 Dec 2026: they made healthy sites look slow). They
are not hidden: the ``probe_answered`` log line and the span say how many tries it took.

Implements the SDK's ``StatusGetter``. :class:`PublicStatusProbe` is the same for addresses a
customer typed in (uptime connected from the dashboard): every number the name
points to must be public, and the connection is pinned to it.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import TracebackType
from typing import Self
from urllib.parse import urlsplit

import httpx

from agentzaaheen.core.net.client import NetPolicy, check_host, check_path
from agentzaaheen.core.net.errors import NetError, NetErrorCode
from agentzaaheen.core.net.public import Resolver, check_public, pinned_base, resolve
from agentzaaheen.core.sdk import StatusAnswer, get_logger, say, span

USER_AGENT = "AgentZaaheen-uptime/1"
DEFAULT_TIMEOUT_S = 10.0
# How long each connect attempt may take before a fresh one is started. A long one comes second, so a slow
# address with several numbers still gets it in time. Together they stay under DEFAULT_TIMEOUT_S.
CONNECT_TRIES_S = (1.0, 2.5, 1.0, 1.0, 2.5, 1.0)
CONNECT_ATTEMPTS = len(CONNECT_TRIES_S)


def check_probe_url(url: str, policy: NetPolicy) -> str:
    """Return ``url`` if it is a plain https address on the allowlist, else raise ``NetError(BLOCKED)``."""
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise NetError(NetErrorCode.BLOCKED, "only https is allowed")
    if parts.username is not None or parts.password is not None:
        raise NetError(NetErrorCode.BLOCKED, "credentials are never put in a url")
    if parts.query or parts.fragment:
        raise NetError(NetErrorCode.BLOCKED, "an uptime address carries no query or fragment")
    if parts.port is not None and parts.port != 443:
        raise NetError(NetErrorCode.BLOCKED, "only the default https port is allowed")
    host = check_host(parts.hostname, policy)
    path = check_path(parts.path or "/")
    return f"https://{host}{path}"


@dataclass(frozen=True)
class _Answered:
    """The status code, how long the try that got it took, and how many connect tries were needed."""

    status: int
    elapsed_ms: int
    tries: int


class StatusProbe:
    """Status-only GETs to the allowlisted addresses. Implements the SDK's ``StatusGetter``."""

    def __init__(
        self,
        allowed_hosts: frozenset[str],
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._policy = NetPolicy(
            allowed_hosts=allowed_hosts, read_timeout_s=timeout_s, total_timeout_s=timeout_s
        )
        self._clock = clock
        self._http = httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
            # Each connect attempt sets its own, shorter limit (_patience). The total limit still bounds
            # every check.
            timeout=timeout_s,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the connection pool."""
        await self._http.aclose()

    async def status_of(self, url: str) -> StatusAnswer:
        """The status code and how long the try that answered took; the page itself is never read."""
        checked = check_probe_url(url, self._policy)
        host = urlsplit(checked).hostname or ""
        attributes = {"server.address": host, "http.request.method": "GET"}
        with span(f"probe {host}", kind="client", attributes=attributes) as current:
            log = get_logger("agentzaaheen.net.probe", host=host)
            try:
                found = await self._status(checked)
            except NetError as exc:
                say(log, "probe_failed", host=host, code=exc.net_code.value)
                raise
            current.set_attribute("http.response.status_code", found.status)
            current.set_attribute("agentzaaheen.elapsed_ms", found.elapsed_ms)
            current.set_attribute("agentzaaheen.attempts", found.tries)
            say(
                log,
                "probe_answered",
                host=host,
                http_status=found.status,
                duration_ms=found.elapsed_ms,
                attempt=found.tries,
            )
        return StatusAnswer(status=found.status, elapsed_ms=found.elapsed_ms)

    def _patience(self, connect_s: float) -> httpx.Timeout:
        """This try's limits: a short wait to connect, then up to the whole limit for the answer."""
        whole = self._policy.total_timeout_s
        return httpx.Timeout(whole, connect=min(connect_s, whole))

    def _ms_since(self, started: float) -> int:
        return max(0, round((self._clock() - started) * 1000))

    async def _status(self, checked: str) -> _Answered:
        try:
            async with asyncio.timeout(self._policy.total_timeout_s):
                for tries, connect_s in enumerate(CONNECT_TRIES_S, start=1):
                    started = self._clock()  # each try is timed on its own
                    try:
                        status = await self._once(checked, connect_s)
                    except httpx.ConnectTimeout:
                        continue  # nothing was sent: a fresh connection takes a new route
                    return _Answered(status, self._ms_since(started), tries)
                raise TimeoutError  # every connect took too long
        except (TimeoutError, httpx.TimeoutException):
            raise NetError(NetErrorCode.TIMEOUT, "the address did not answer in time") from None
        except httpx.TransportError:
            raise NetError(NetErrorCode.UNAVAILABLE, "could not reach the address") from None

    async def _once(self, checked: str, connect_s: float) -> int:
        async with self._http.stream("GET", checked, timeout=self._patience(connect_s)) as response:
            return response.status_code


class _ConnectFailedError(Exception):
    """A connect to one number failed before anything was sent: the next number may be tried."""

    def __init__(self, error: NetError) -> None:
        super().__init__(str(error))
        self.error = error


class PublicStatusProbe(StatusProbe):
    """Status-only GETs to addresses a customer gave a connection with no key (uptime, F21).

    As :class:`StatusProbe` (https, default port, a name on this probe's allowlist, which is the
    connection's own addresses; no query; the page never read; redirects not followed), and
    before each GET every number the name points to must be public (``core.net.public``). The
    connection then goes to that exact number, the name kept for TLS and the Host header
    (**pinned**), so a name cannot point somewhere private between the check and the request.
    The time reported is that name lookup plus the connect try that answered.

    It is handed to the connector as its reader; it reads no JSON at all (those calls are refused).
    """

    def __init__(
        self,
        allowed_hosts: frozenset[str],
        *,
        resolver: Resolver = resolve,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        super().__init__(allowed_hosts, timeout_s=timeout_s, transport=transport, clock=clock)
        self._resolver = resolver

    async def get_json(self, path: str, params: Mapping[str, str]) -> dict[str, object]:  # noqa: ARG002
        """Refused: an uptime probe reads no data, only an address's status."""
        raise NetError(NetErrorCode.BLOCKED, "an uptime probe reads no data")

    async def get_json_list(self, path: str, params: Mapping[str, str]) -> list[object]:  # noqa: ARG002
        """Refused: an uptime probe reads no data, only an address's status."""
        raise NetError(NetErrorCode.BLOCKED, "an uptime probe reads no data")

    async def _status(self, checked: str) -> _Answered:
        parts = urlsplit(checked)
        host = parts.hostname or ""
        try:
            async with asyncio.timeout(self._policy.total_timeout_s):
                started = self._clock()
                numbers = sorted(await check_public(host, self._resolver), key=lambda number: ":" in number)
                lookup_ms = self._ms_since(started)  # a slow name lookup is part of a slow answer
                tries = 0
                failure = NetError(NetErrorCode.UNAVAILABLE, "could not reach the address")
                for connect_s in CONNECT_TRIES_S:
                    timed_out = False
                    for number in numbers:  # IPv4 first; only a failed connect moves on (nothing was sent)
                        tries += 1
                        started = self._clock()  # each try is timed on its own
                        try:
                            target = pinned_base(number) + (parts.path or "/")
                            status = await self._pinned(target, host, connect_s)
                        except _ConnectFailedError as exc:
                            failure = exc.error
                            timed_out = timed_out or exc.error.net_code is NetErrorCode.TIMEOUT
                            continue
                        return _Answered(status, lookup_ms + self._ms_since(started), tries)
                    if not timed_out:
                        break  # every number refused: trying again would not help
                raise failure
        except (TimeoutError, httpx.TimeoutException):
            raise NetError(NetErrorCode.TIMEOUT, "the address did not answer in time") from None

    async def _pinned(self, target: str, host: str, connect_s: float) -> int:
        try:
            async with self._http.stream(
                "GET",
                target,
                headers={"Host": host},
                extensions={"sni_hostname": host},
                timeout=self._patience(connect_s),
            ) as response:
                return response.status_code
        except httpx.ConnectTimeout:
            raise _ConnectFailedError(NetError(NetErrorCode.TIMEOUT, "the address took too long")) from None
        except httpx.ConnectError:
            raise _ConnectFailedError(
                NetError(NetErrorCode.UNAVAILABLE, "could not reach the address")
            ) from None
        except httpx.TimeoutException:
            raise NetError(NetErrorCode.TIMEOUT, "the address did not answer in time") from None
        except httpx.TransportError:
            raise NetError(NetErrorCode.UNAVAILABLE, "could not reach the address") from None
