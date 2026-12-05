"""The key probe client: a pasted connector key's two test requests, and nothing else (F21 slice 4).

Before a customer's key is stored, its connector proves it can read and cannot
write (``core.sdk.connect``): one GET it already uses, and one POST with a
required field left out, which a read-only key must be refused. This client
sends exactly those two, and only them:

- it is made for **one host**, the connector's own (the first host in its
  manifest's ``egress``), https on the default port, never an IP literal;
- it knows the **routes** the manifest's ``connect:`` block declares
  (``read_probe: GET /path``, and ``write_probe: POST /path`` or, for a vendor
  whose keys hold a permission per resource, each of ``write_probes``), with any
  ``{setting}`` already filled from the connection's checked settings
  (``ConnectSpec.probe_routes``), or only the read route when the vendor
  allows no write probe; any other method or path (another repository, say) is
  refused before a byte leaves. A GET carries no body; a POST body is a small
  JSON object;
- a host with several addresses is reached on whichever answers first:
  httpx connects through anyio's ``connect_tcp``, which races the IPv6 and
  IPv4 addresses ("happy eyeballs", 0.25 s apart), so one unreachable IPv6
  address does not stall the probe until it times out;
- **one attempt**, short timeouts, no retries (a write is never sent twice),
  **no redirects** (a 3xx comes back as its status, not followed);
- the key travels only in the secret headers. It is never in a url, an
  error, a span or a log line, and the client keeps no copy beyond its
  headers. Close it (``async with``) as soon as the two probes are done.

Unlike :class:`~agentzaaheen.core.net.client.JsonClient`, any status comes back
(:class:`~agentzaaheen.core.sdk.ProbeAnswer`): a 403 is the answer a write probe
hopes for. Only a request that got no answer (timeout, connection refused)
raises :class:`NetError`. The body and headers are the vendor's words: the
connector picks a code or a date out of them and they go nowhere else.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Iterable, Mapping
from types import TracebackType
from typing import Self
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr

from agentzaaheen.core.net.client import NetPolicy, check_base_url, check_path
from agentzaaheen.core.net.errors import NetError, NetErrorCode
from agentzaaheen.core.sdk import ProbeAnswer, elapsed_ms, get_logger, say, span
from agentzaaheen.core.sdk.connect import ProbeMethod

MAX_ROUTES = 17  # the read route and at most 16 write routes (a connect block's write_probes)
MAX_PARAMS = 8
MAX_PARAM_CHARS = 64
MAX_BODY_BYTES = 4096
MAX_ANSWER_BYTES = 256 * 1024
MAX_HEADERS = 64
MAX_HEADER_CHARS = 512
_KINDS: Mapping[str, str] = {"GET": "read", "POST": "write"}
_PARAM_NAME = re.compile(r"^[A-Za-z0-9_.\[\]-]{1,32}$")
_REDIRECT_MIN, _REDIRECT_MAX = 300, 399
CONNECT_TIMEOUT_S = 5.0
READ_TIMEOUT_S = 10.0
TOTAL_TIMEOUT_S = 15.0


def check_route(route: str) -> tuple[str, str]:
    """``("GET", "/v1/balance")`` from ``"GET /v1/balance"``, if it is a GET or POST to a plain path."""
    method, _, path = route.partition(" ")
    if method not in _KINDS:
        raise NetError(NetErrorCode.BLOCKED, "a probe route is a GET or a POST")
    try:
        check_path(path)
    except NetError:
        raise NetError(NetErrorCode.BLOCKED, "a probe route's path is not a plain absolute path") from None
    return method, path


class ProbeClient:
    """Sends one connector's two probe requests to its one host. Implements the SDK's ``ProbeHttp``."""

    def __init__(  # noqa: PLR0913  # each is a separate, explicit knob
        self,
        host: str,
        *,
        routes: Iterable[str],
        secret_headers: Mapping[str, SecretStr],
        headers: Mapping[str, str] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        policy: NetPolicy | None = None,
    ) -> None:
        policy = policy or NetPolicy(
            allowed_hosts=frozenset({host.lower()}),
            connect_timeout_s=CONNECT_TIMEOUT_S,
            read_timeout_s=READ_TIMEOUT_S,
            total_timeout_s=TOTAL_TIMEOUT_S,
            max_attempts=1,
        )
        self._base = check_base_url(f"https://{host}", policy)
        if urlsplit(self._base).path:
            raise NetError(NetErrorCode.BLOCKED, "a probe host is a bare host name")
        allowed = frozenset(check_route(route) for route in routes)
        reads = sum(1 for method, _ in allowed if method == "GET")
        if reads != 1 or len(allowed) > MAX_ROUTES:
            raise NetError(
                NetErrorCode.BLOCKED, "a probe client knows one read route and its declared write routes"
            )
        if not secret_headers:
            raise NetError(NetErrorCode.BLOCKED, "a probe sends the key being tested")
        self._routes = allowed
        self._policy = policy
        self._host = urlsplit(self._base).hostname or ""
        all_headers = {"Accept": "application/json", **(headers or {})}
        for name, value in secret_headers.items():
            all_headers[name] = value.get_secret_value()
        self._http = httpx.AsyncClient(
            headers=all_headers,
            timeout=httpx.Timeout(policy.read_timeout_s, connect=policy.connect_timeout_s),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )
        self._log = get_logger("agentzaaheen.net", host=self._host)

    def __repr__(self) -> str:
        return f"ProbeClient(host={self._host!r}, routes={len(self._routes)})"

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the connection pool (and with it the only place the key was kept)."""
        await self._http.aclose()

    async def probe(
        self,
        method: ProbeMethod,
        path: str,
        *,
        params: Mapping[str, str],
        body: Mapping[str, object] | None,
    ) -> ProbeAnswer:
        """Send one declared probe once and return its answer, whatever the status.

        Raises :class:`NetError` ``BLOCKED`` (nothing sent) for anything but a declared
        route with plain parameters, and ``TIMEOUT``/``UNAVAILABLE`` when no answer came.
        """
        if (method, path) not in self._routes:
            raise NetError(NetErrorCode.BLOCKED, "not one of this connector's probe routes").at(
                "probe (refused route)"
            )
        payload = _checked_body(method, body)
        query = _checked_params(params)
        kind = _KINDS[method]
        started = time.monotonic()
        attributes = {"server.address": self._host, "http.request.method": method}
        with span(f"{method} {self._host} (key probe)", kind="client", attributes=attributes) as current:
            try:
                async with asyncio.timeout(self._policy.total_timeout_s):
                    answer = await self._send(method, self._base + path, query, payload)
            except TimeoutError:
                failed = NetError(NetErrorCode.TIMEOUT, "the probe took too long in total")
                raise self._failed(failed, method, path, started) from None
            except NetError as exc:
                raise self._failed(exc, method, path, started) from None
            current.set_attribute("http.response.status_code", answer.status)
        say(
            self._log,
            "net_key_probe_answered",
            kind=kind,
            host=self._host,
            http_status=answer.status,
            duration_ms=elapsed_ms(started),
        )
        return answer

    async def _send(
        self, method: str, url: str, params: dict[str, str], payload: bytes | None
    ) -> ProbeAnswer:
        extra = {"Content-Type": "application/json"} if payload is not None else None
        try:
            async with self._http.stream(
                method, url, params=params, content=payload, headers=extra
            ) as response:
                status = response.status_code
                headers = _kept_headers(response.headers)
                if _REDIRECT_MIN <= status <= _REDIRECT_MAX:
                    return ProbeAnswer(status=status, headers=headers)  # never followed, never read
                return ProbeAnswer(status=status, body=await _read_body(response), headers=headers)
        except httpx.TimeoutException:
            raise NetError(NetErrorCode.TIMEOUT, "the probe timed out") from None
        except httpx.TransportError:
            raise NetError(NetErrorCode.UNAVAILABLE, "could not reach the host") from None

    def _failed(self, exc: NetError, method: str, path: str, started: float) -> NetError:
        exc.at(f"{method} {path} (key probe)", 1, 1)
        say(
            self._log,
            "net_failed",
            host=self._host,
            attempt=1,
            duration_ms=elapsed_ms(started),
            http_status=exc.status,
            code=exc.net_code.value,
        )
        return exc


def _checked_body(method: str, body: Mapping[str, object] | None) -> bytes | None:
    if method == "GET":
        if body is not None:
            raise NetError(NetErrorCode.BLOCKED, "a read probe carries no body").at("probe (refused body)")
        return None
    try:
        payload = json.dumps(dict(body or {}), ensure_ascii=True, allow_nan=False).encode("ascii")
    except (TypeError, ValueError):
        raise NetError(NetErrorCode.BLOCKED, "a write probe's body is plain JSON").at(
            "probe (refused body)"
        ) from None
    if len(payload) > MAX_BODY_BYTES:
        raise NetError(NetErrorCode.BLOCKED, "a write probe's body is small").at("probe (refused body)")
    return payload


def _checked_params(params: Mapping[str, str]) -> dict[str, str]:
    plain = len(params) <= MAX_PARAMS and all(
        isinstance(name, str)
        and _PARAM_NAME.fullmatch(name)
        and isinstance(value, str)
        and len(value) <= MAX_PARAM_CHARS
        and value.isprintable()
        for name, value in params.items()
    )
    if not plain:
        raise NetError(NetErrorCode.BLOCKED, "probe parameters must be a few plain values").at(
            "probe (refused parameters)"
        )
    return dict(params)


def _kept_headers(headers: httpx.Headers) -> dict[str, str]:
    """The answer's headers, names in lowercase; long values and any past the cap are dropped."""
    kept: dict[str, str] = {}
    for name, value in headers.items():
        if len(kept) >= MAX_HEADERS:
            break
        if len(value) <= MAX_HEADER_CHARS:
            kept[name.lower()] = value
    return kept


async def _read_body(response: httpx.Response) -> dict[str, object]:
    """The answer's JSON object, or empty when it is not one or is too big (the status still counts)."""
    declared = response.headers.get("Content-Length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_ANSWER_BYTES:
        return {}
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > MAX_ANSWER_BYTES:
            return {}
        chunks.append(chunk)
    try:
        value = json.loads(b"".join(chunks))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}
