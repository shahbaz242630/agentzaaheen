"""Google's sign-in, token and revoke calls for a customer's own OAuth app (ADR-045 slice E1).

Every address here is **fixed in code**, never read from a manifest or a
setting: the sign-in page :data:`GOOGLE_AUTH_URL` (the customer's browser goes
there, not us), the token and revoke endpoints on :data:`GOOGLE_TOKEN_HOST`,
and Gmail's API on :data:`GMAIL_HOST` (``core.net.gmail``).

:class:`GoogleHttp` is the one way out to those two hosts: https on port 443,
the host compared **exactly** (never a substring), every DNS answer checked
public and the connection **pinned** to that IP number with the name kept for
TLS and Host (``core.net.public``), no redirects followed, no proxy from the
environment, one attempt, short timeouts, a size cap. Any status comes back
with its JSON object, because a 400 from the token endpoint is an answer
(``invalid_grant``), not a crash; only a request with no answer raises
:class:`~agentzaaheen.core.net.NetError`.

:class:`GoogleOAuth` speaks the authorization-code flow with PKCE (S256):
:func:`authorize_url` for the browser, :meth:`GoogleOAuth.exchange` and
:meth:`GoogleOAuth.refresh` for tokens (each a
:class:`~agentzaaheen.core.sdk.email.TokenGrant` or
:class:`~agentzaaheen.core.sdk.email.TokenRefused`), and
:meth:`GoogleOAuth.revoke`. Tokens, the code, the verifier and the client
secret travel only in a POST body or an ``Authorization`` header: never in a
url we send, an error or a log line.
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
from agentzaaheen.core.sdk.email import TokenAnswer, TokenGrant, TokenRefused, oauth_code, scope_set

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_HOST = "oauth2.googleapis.com"  # noqa: S105  # nosec B105  # a host name, not a secret
GMAIL_HOST = "gmail.googleapis.com"
TOKEN_PATH = "/token"  # noqa: S105  # nosec B105  # a path, not a secret
REVOKE_PATH = "/revoke"
HOSTS = frozenset({GOOGLE_TOKEN_HOST, GMAIL_HOST})
TIMEOUT_S = 15.0
CONNECT_TIMEOUT_S = 5.0
MAX_TOKEN_BYTES = 64 * 1024
MAX_PARAMS = 8
MAX_PARAM_CHARS = 200
_PARAM_NAME = re.compile(r"^[A-Za-z0-9_]{1,32}$")
_REDIRECT_MIN, _REDIRECT_MAX = 300, 399
_OK = 200


@dataclass(frozen=True)
class GoogleAnswer:
    """One answer from Google: its status and JSON object (the provider's words: never logged or shown)."""

    status: int
    body: Mapping[str, object] = field(default_factory=dict, repr=False)


def _params(params: Mapping[str, str]) -> dict[str, str]:
    plain = len(params) <= MAX_PARAMS and all(
        _PARAM_NAME.fullmatch(name) and len(value) <= MAX_PARAM_CHARS and value.isprintable()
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


class GoogleHttp:
    """Pinned https to Google's fixed hosts only: one attempt, no redirects, a size cap."""

    def __init__(
        self,
        *,
        resolver: Resolver = resolve,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = TIMEOUT_S,
    ) -> None:
        self._resolver = resolver
        self._transport = transport
        self._timeout_s = timeout_s
        self._log = get_logger("agentzaaheen.net.google")

    def __repr__(self) -> str:
        return "GoogleHttp()"

    async def post_form(
        self, host: str, path: str, form: Mapping[str, str | SecretStr], *, limit: int = MAX_TOKEN_BYTES
    ) -> GoogleAnswer:
        """POST ``form`` (secret values opened only here) to one fixed host; any status comes back."""
        body = urlencode(
            {k: v.get_secret_value() if isinstance(v, SecretStr) else v for k, v in form.items()}
        ).encode("ascii")
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        return await self._send("POST", host, path, params={}, content=body, headers=headers, limit=limit)

    async def get_json(
        self, host: str, path: str, *, params: Mapping[str, str], bearer: SecretStr, limit: int
    ) -> GoogleAnswer:
        """GET one fixed host's JSON with a bearer token; any status comes back."""
        headers = {"Authorization": f"Bearer {bearer.get_secret_value()}"}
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
    ) -> GoogleAnswer:
        if host not in HOSTS:  # an exact name, never a substring
            raise NetError(NetErrorCode.BLOCKED, "only Google's fixed sign-in and Gmail hosts are allowed")
        check_path(path)
        query = _params(params)
        started = time.monotonic()
        try:
            numbers = sorted(await check_public(host, self._resolver), key=lambda number: ":" in number)
            failure = NetError(NetErrorCode.UNAVAILABLE, "could not reach Google")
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

    async def _one(self, request: _Request, limit: int) -> GoogleAnswer:
        host = request.host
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
                            NetErrorCode.BAD_RESPONSE, "Google answered with a redirect", status=status
                        )
                    return GoogleAnswer(status=status, body=await _json(response, limit))
            except httpx.ConnectTimeout:
                raise _ConnectFailedError(NetError(NetErrorCode.TIMEOUT, "Google took too long")) from None
            except httpx.ConnectError:
                raise _ConnectFailedError(
                    NetError(NetErrorCode.UNAVAILABLE, "could not reach Google")
                ) from None
            except httpx.TimeoutException:
                raise NetError(NetErrorCode.TIMEOUT, "Google took too long") from None
            except httpx.TransportError:
                raise NetError(NetErrorCode.UNAVAILABLE, "could not reach Google") from None


async def _json(response: httpx.Response, limit: int) -> dict[str, object]:
    """The answer's JSON object; ``TOO_LARGE`` over ``limit``; empty when it is not one."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > limit:
            raise NetError(
                NetErrorCode.TOO_LARGE, "Google's answer is over the size cap", status=response.status_code
            )
        chunks.append(chunk)
    try:
        value = json.loads(b"".join(chunks))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def authorize_url(
    *, client_id: str, redirect_uri: str, scopes: frozenset[str], state: str, challenge: str
) -> str:
    """Google's sign-in page for the customer's browser: code flow, PKCE S256, offline, consent asked.

    ``include_granted_scopes`` is left off, so the grant holds only what is asked now.
    """
    query = urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(sorted(scopes)),
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent",
        }
    )
    return f"{GOOGLE_AUTH_URL}?{query}"


def _token_answer(answer: GoogleAnswer) -> TokenAnswer:
    if answer.status != _OK:
        return TokenRefused(status=answer.status, code=oauth_code(answer.body.get("error")))
    access = answer.body.get("access_token")
    if not isinstance(access, str) or not access:
        raise NetError(
            NetErrorCode.BAD_RESPONSE, "Google's token answer had no access token", status=answer.status
        )
    refresh = answer.body.get("refresh_token")
    return TokenGrant(
        access_token=SecretStr(access),
        scopes=scope_set(answer.body.get("scope")),
        refresh_token=SecretStr(refresh) if isinstance(refresh, str) and refresh else None,
    )


class GoogleOAuth:
    """The authorization-code flow with PKCE against Google's fixed token endpoint."""

    def __init__(self, http: GoogleHttp) -> None:
        self._http = http

    def authorize_url(
        self, *, client_id: str, redirect_uri: str, scopes: frozenset[str], state: str, challenge: str
    ) -> str:
        """Google's sign-in page for the customer's browser (:func:`authorize_url`)."""
        return authorize_url(
            client_id=client_id, redirect_uri=redirect_uri, scopes=scopes, state=state, challenge=challenge
        )

    async def exchange(  # each part of the code exchange, named
        self,
        *,
        client_id: str,
        client_secret: SecretStr,
        code: SecretStr,
        verifier: SecretStr,
        redirect_uri: str,
    ) -> TokenAnswer:
        """Swap the one-time code (with its PKCE verifier) for tokens."""
        form: dict[str, str | SecretStr] = {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
        }
        return _token_answer(await self._http.post_form(GOOGLE_TOKEN_HOST, TOKEN_PATH, form))

    async def refresh(
        self, *, client_id: str, client_secret: SecretStr, refresh_token: SecretStr
    ) -> TokenAnswer:
        """A fresh access token (in memory, for one round of reads) from the sealed refresh token."""
        form: dict[str, str | SecretStr] = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
            "client_secret": client_secret,
        }
        return _token_answer(await self._http.post_form(GOOGLE_TOKEN_HOST, TOKEN_PATH, form))

    async def revoke(self, token: SecretStr) -> bool:
        """Revoke a token at Google (a refresh token revokes its whole grant). False if Google said no."""
        answer = await self._http.post_form(GOOGLE_TOKEN_HOST, REVOKE_PATH, {"token": token})
        return answer.status == _OK


__all__ = [
    "GMAIL_HOST",
    "GOOGLE_AUTH_URL",
    "GOOGLE_TOKEN_HOST",
    "GoogleAnswer",
    "GoogleHttp",
    "GoogleOAuth",
    "authorize_url",
]
