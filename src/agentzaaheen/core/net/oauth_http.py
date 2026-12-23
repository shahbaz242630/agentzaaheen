"""Pinned https to one OAuth provider's fixed hosts (ADR-045): Google's (E1) and Microsoft's (E2).

:class:`FixedHttp` is the one way out to a provider: https on port 443, the
host compared **exactly** with the provider's fixed set (never a substring),
every DNS answer checked public and the connection **pinned** to that IP number
with the name kept for TLS and Host (``core.net.public``), no redirects
followed, no proxy from the environment, one attempt, short timeouts, a size
cap. Any status comes back with its JSON object, because a 400 from a token
endpoint is an answer (``invalid_grant``), not a crash; only a request with no
answer raises :class:`~agentzaaheen.core.net.NetError`.

Each provider module makes its own subclass with its hosts, its name for our
own error words, its logger and its query rules (``core.net.google``,
``core.net.microsoft``). Tokens, codes and secrets travel only in a POST body
or an ``Authorization`` header: never in a url we send, an error or a log line.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlencode

import httpx
from pydantic import SecretStr

from agentzaaheen.core.net.client import check_path
from agentzaaheen.core.net.errors import NetError, NetErrorCode
from agentzaaheen.core.net.public import Resolver, check_public, pinned_base, resolve
from agentzaaheen.core.sdk import elapsed_ms, get_logger, say

TIMEOUT_S = 15.0
CONNECT_TIMEOUT_S = 5.0
MAX_TOKEN_BYTES = 64 * 1024
MAX_PARAMS = 8
MAX_PARAM_CHARS = 200
PARAM_NAME = re.compile(r"^[A-Za-z0-9_]{1,32}$")
_REDIRECT_MIN, _REDIRECT_MAX = 300, 399


@dataclass(frozen=True)
class HttpAnswer:
    """One answer from a provider: its status and JSON object (its words: never logged or shown)."""

    status: int
    body: Mapping[str, object] = field(default_factory=dict, repr=False)
    # Only the headers a client asked to keep (``FixedHttp.KEPT_HEADERS``), names in lowercase.
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class QueryRules:
    """Which query parameters a provider's calls may carry: a few plain ones, each short."""

    names: re.Pattern[str] = PARAM_NAME
    max_chars: int = MAX_PARAM_CHARS
    max_params: int = MAX_PARAMS

    def check(self, params: Mapping[str, str]) -> dict[str, str]:
        """``params`` if they are a few plain values; ``NetError(BLOCKED)`` otherwise."""
        plain = len(params) <= self.max_params and all(
            self.names.fullmatch(name) and len(value) <= self.max_chars and value.isprintable()
            for name, value in params.items()
        )
        if not plain:
            raise NetError(NetErrorCode.BLOCKED, "query parameters must be a few plain values")
        return dict(params)


@dataclass(frozen=True)
class _Request:
    """One request to a pinned number: the name stays for TLS and Host. Its headers may hold a token."""

    method: str
    target: str
    host: str
    params: dict[str, str]
    content: bytes | None = field(repr=False)
    headers: dict[str, str] = field(repr=False)


class _ConnectFailedError(Exception):
    """A connect to one number failed before anything was sent: the next number may be tried."""

    def __init__(self, error: NetError) -> None:
        super().__init__(str(error))
        self.error = error


class FixedHttp:
    """Pinned https to one provider's fixed hosts only: one attempt, no redirects, a size cap."""

    KEPT_HEADERS: frozenset[str] = frozenset()  # answer headers handed on (none, unless a client names some)

    def __init__(  # noqa: PLR0913  # the provider's facts, then the outside world handed in for tests
        self,
        *,
        hosts: frozenset[str],
        vendor: str,
        logger: str,
        rules: QueryRules | None = None,
        resolver: Resolver = resolve,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = TIMEOUT_S,
    ) -> None:
        self._hosts = hosts
        self._vendor = vendor
        self._rules = rules or QueryRules()
        self._resolver = resolver
        self._transport = transport
        self._timeout_s = timeout_s
        self._log = get_logger(logger)

    def __repr__(self) -> str:
        return f"{type(self).__name__}()"

    async def post_form(
        self, host: str, path: str, form: Mapping[str, str | SecretStr], *, limit: int = MAX_TOKEN_BYTES
    ) -> HttpAnswer:
        """POST ``form`` (secret values opened only here) to one fixed host; any status comes back."""
        body = urlencode(
            {k: v.get_secret_value() if isinstance(v, SecretStr) else v for k, v in form.items()}
        ).encode("ascii")
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        return await self._send("POST", host, path, params={}, content=body, headers=headers, limit=limit)

    async def post_json(  # where, what, the body, the token and the cap
        self,
        host: str,
        path: str,
        body: Mapping[str, object],
        *,
        bearer: SecretStr,
        limit: int = MAX_TOKEN_BYTES,
    ) -> HttpAnswer:
        """POST a JSON object to one fixed host with a bearer token (a send, ADR-SEC-002); any status back.

        One attempt, never retried here: a request that left and got no answer raises a ``NetError`` with
        ``went_out`` set, so the caller can say the send may have happened.
        """
        content = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = {"Authorization": f"Bearer {bearer.get_secret_value()}", "Content-Type": "application/json"}
        return await self._send("POST", host, path, params={}, content=content, headers=headers, limit=limit)

    async def get_json(  # noqa: PLR0913  # where, what, the token, the cap and the provider's extra headers
        self,
        host: str,
        path: str,
        *,
        params: Mapping[str, str],
        bearer: SecretStr,
        limit: int,
        prefer: str | None = None,
    ) -> HttpAnswer:
        """GET one fixed host's JSON with a bearer token (and ``Prefer`` if given); any status comes back."""
        headers = {"Authorization": f"Bearer {bearer.get_secret_value()}"}
        if prefer is not None:
            if not prefer.isprintable() or len(prefer) > MAX_PARAM_CHARS:
                raise NetError(NetErrorCode.BLOCKED, "a Prefer header is one short plain line")
            headers["Prefer"] = prefer
        return await self._send("GET", host, path, params=params, content=None, headers=headers, limit=limit)

    async def _send(  # noqa: PLR0913  # what, where, and the request's parts
        self,
        method: str,
        host: str,
        path: str,
        *,
        params: Mapping[str, str],
        content: bytes | None,
        headers: dict[str, str],
        limit: int,
    ) -> HttpAnswer:
        if host not in self._hosts:  # an exact name, never a substring
            raise NetError(NetErrorCode.BLOCKED, f"only {self._vendor}'s fixed hosts are allowed")
        check_path(path)
        query = self._rules.check(params)
        started = time.monotonic()
        try:
            numbers = sorted(await check_public(host, self._resolver), key=lambda number: ":" in number)
            failure = NetError(NetErrorCode.UNAVAILABLE, f"could not reach {self._vendor}")
            for number in numbers:
                try:
                    request = _Request(method, pinned_base(number) + path, host, query, content, headers)
                    return await self._one(request, limit)
                except _ConnectFailedError as exc:
                    failure = exc.error
            raise failure
        except NetError as exc:
            say(self._log, "net_failed", host=host, attempt=1, duration_ms=elapsed_ms(started),
                http_status=exc.status, code=exc.net_code.value)  # fmt: skip
            raise

    async def _one(self, request: _Request, limit: int) -> HttpAnswer:
        host, vendor = request.host, self._vendor
        sent = {"Host": host, "Accept": "application/json", "Accept-Encoding": "identity", **request.headers}
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout_s, connect=CONNECT_TIMEOUT_S),
            follow_redirects=False,
            trust_env=False,
            transport=self._transport,
        ) as http:
            try:
                async with http.stream(
                    request.method,
                    request.target,
                    params=request.params,
                    content=request.content,
                    headers=sent,
                    extensions={"sni_hostname": host},
                ) as response:
                    status = response.status_code
                    if _REDIRECT_MIN <= status <= _REDIRECT_MAX:  # never followed
                        raise NetError(
                            NetErrorCode.BAD_RESPONSE, f"{vendor} answered with a redirect", status=status
                        )
                    kept = {n: response.headers[n] for n in self.KEPT_HEADERS if n in response.headers}
                    return HttpAnswer(status=status, body=await self._json(response, limit), headers=kept)
            except httpx.ConnectTimeout:
                raise _ConnectFailedError(NetError(NetErrorCode.TIMEOUT, f"{vendor} took too long")) from None
            except httpx.ConnectError:
                raise _ConnectFailedError(
                    NetError(NetErrorCode.UNAVAILABLE, f"could not reach {vendor}")
                ) from None
            except httpx.TimeoutException:  # connected: the request may have left
                raise NetError(NetErrorCode.TIMEOUT, f"{vendor} took too long", went_out=True) from None
            except httpx.TransportError:  # connected: the request may have left
                raise NetError(NetErrorCode.UNAVAILABLE, f"could not reach {vendor}", went_out=True) from None

    async def _json(self, response: httpx.Response, limit: int) -> dict[str, object]:
        """The answer's JSON object; ``TOO_LARGE`` over ``limit``; empty when it is not one."""
        chunks: list[bytes] = []
        size = 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > limit:
                raise NetError(
                    NetErrorCode.TOO_LARGE,
                    f"{self._vendor}'s answer is over the size cap",
                    status=response.status_code,
                )
            chunks.append(chunk)
        try:
            value = json.loads(b"".join(chunks))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {}
        return self._object(value)

    def _object(self, value: object) -> dict[str, object]:
        """The decoded answer as an object: empty when it is not one."""
        return value if isinstance(value, dict) else {}


__all__ = ["CONNECT_TIMEOUT_S", "MAX_TOKEN_BYTES", "TIMEOUT_S", "FixedHttp", "HttpAnswer", "QueryRules"]
