"""Google's sign-in, token and revoke calls for a customer's own OAuth app (ADR-045 slice E1).

Every address here is **fixed in code**, never read from a manifest or a
setting: the sign-in page :data:`GOOGLE_AUTH_URL` (the customer's browser goes
there, not us), the token and revoke endpoints on :data:`GOOGLE_TOKEN_HOST`,
and Gmail's API on :data:`GMAIL_HOST` (``core.net.gmail``).

:class:`GoogleHttp` is the one way out to those two hosts: the shared pinned
client (``core.net.oauth_http.FixedHttp``): https on port 443, the host
compared **exactly** (never a substring), every DNS answer checked public and
the connection **pinned** to that IP number with the name kept for TLS and
Host, no redirects followed, no proxy from the environment, one attempt, short
timeouts, a size cap. Any status comes back with its JSON object, because a 400
from the token endpoint is an answer (``invalid_grant``), not a crash; only a
request with no answer raises :class:`~agentzaaheen.core.net.NetError`.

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

from urllib.parse import urlencode

import httpx
from pydantic import SecretStr

from agentzaaheen.core.net.errors import NetError, NetErrorCode
from agentzaaheen.core.net.oauth_http import TIMEOUT_S, FixedHttp, HttpAnswer
from agentzaaheen.core.net.public import Resolver, resolve
from agentzaaheen.core.sdk.email import TokenAnswer, TokenGrant, TokenRefused, oauth_code, scope_set

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_HOST = "oauth2.googleapis.com"  # noqa: S105  # nosec B105  # a host name, not a secret
GMAIL_HOST = "gmail.googleapis.com"
TOKEN_PATH = "/token"  # noqa: S105  # nosec B105  # a path, not a secret
REVOKE_PATH = "/revoke"
HOSTS = frozenset({GOOGLE_TOKEN_HOST, GMAIL_HOST})
_OK = 200

GoogleAnswer = HttpAnswer  # one answer from Google: its status and JSON object (never logged or shown)


class GoogleHttp(FixedHttp):
    """Pinned https to Google's fixed hosts only: one attempt, no redirects, a size cap."""

    def __init__(
        self,
        *,
        resolver: Resolver = resolve,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = TIMEOUT_S,
    ) -> None:
        super().__init__(
            hosts=HOSTS,
            vendor="Google",
            logger="agentzaaheen.net.google",
            resolver=resolver,
            transport=transport,
            timeout_s=timeout_s,
        )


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


def token_answer(answer: HttpAnswer, vendor: str = "Google") -> TokenAnswer:
    """A token endpoint's answer as a grant (tokens secret, scopes as granted) or a refusal (status, code)."""
    if answer.status != _OK:
        return TokenRefused(status=answer.status, code=oauth_code(answer.body.get("error")))
    access = answer.body.get("access_token")
    if not isinstance(access, str) or not access:
        raise NetError(
            NetErrorCode.BAD_RESPONSE, f"{vendor}'s token answer had no access token", status=answer.status
        )
    refresh = answer.body.get("refresh_token")
    id_token = answer.body.get("id_token")  # only when openid was asked (the Gmail sender, ADR-SEC-002)
    return TokenGrant(
        access_token=SecretStr(access),
        scopes=scope_set(answer.body.get("scope")),
        refresh_token=SecretStr(refresh) if isinstance(refresh, str) and refresh else None,
        id_token=SecretStr(id_token) if isinstance(id_token, str) and id_token else None,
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
        return token_answer(await self._http.post_form(GOOGLE_TOKEN_HOST, TOKEN_PATH, form))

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
        return token_answer(await self._http.post_form(GOOGLE_TOKEN_HOST, TOKEN_PATH, form))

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
    "token_answer",
]
