"""Microsoft's sign-in and token calls for a customer's own Entra app, delegated only (ADR-045 slice E2).

Every host here is **fixed in code**, never read from a manifest or a setting:
the sign-in page and the token endpoint on :data:`MICROSOFT_LOGIN_HOST` (the
customer's browser goes to the sign-in page, not us) and Graph's API on
:data:`GRAPH_HOST` (``core.net.outlook``). The only part the customer chooses
is the directory (``{tenant}`` in the path): ``common``, ``organizations``,
``consumers``, their directory's GUID or its domain, checked by
:func:`~agentzaaheen.core.sdk.email.microsoft_tenant` before it is ever put in
an address.

:class:`MicrosoftHttp` is the shared pinned client (``core.net.oauth_http``)
for those two hosts only, compared exactly. Graph's query names start with
``$`` and a delta state token is long, so its query rules allow both.

:class:`MicrosoftOAuth` speaks the authorization-code flow with PKCE (S256) for
one directory. Microsoft **rotates** the refresh token: every refresh may answer
a new one, which the reader stores in place of the old one
(:attr:`MicrosoftOAuth.rotates`). Microsoft offers no call by which an app's own
credentials revoke its grant, so :meth:`MicrosoftOAuth.revoke` sends nothing and
says ``False``: the tokens are still deleted here, and the guide tells the
customer where to remove the app's access.
"""

from __future__ import annotations

import re
from urllib.parse import quote, urlencode

import httpx
from pydantic import SecretStr

from agentzaaheen.core.net.google import token_answer
from agentzaaheen.core.net.oauth_http import TIMEOUT_S, FixedHttp, QueryRules
from agentzaaheen.core.net.public import Resolver, resolve
from agentzaaheen.core.sdk.email import TokenAnswer, microsoft_tenant

MICROSOFT_LOGIN_HOST = "login.microsoftonline.com"
GRAPH_HOST = "graph.microsoft.com"
HOSTS = frozenset({MICROSOFT_LOGIN_HOST, GRAPH_HOST})
DEFAULT_TENANT = "common"
MAX_QUERY_CHARS = 4096  # a Graph delta state token can be long
GRAPH_QUERY = QueryRules(names=re.compile(r"^\$?[A-Za-z0-9_]{1,32}$"), max_chars=MAX_QUERY_CHARS)


class MicrosoftHttp(FixedHttp):
    """Pinned https to Microsoft's sign-in and Graph hosts only: one attempt, no redirects, a size cap."""

    def __init__(
        self,
        *,
        resolver: Resolver = resolve,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_s: float = TIMEOUT_S,
    ) -> None:
        super().__init__(
            hosts=HOSTS,
            vendor="Microsoft",
            logger="agentzaaheen.net.microsoft",
            rules=GRAPH_QUERY,
            resolver=resolver,
            transport=transport,
            timeout_s=timeout_s,
        )


def checked_tenant(tenant: str) -> str:
    """``tenant`` as one safe path segment (lowercased); ``ValueError`` if it cannot be a directory."""
    found = microsoft_tenant(tenant)
    if found is None:
        raise ValueError("a Microsoft directory is common, organizations, consumers, a GUID or a domain")
    return found


def authorize_url(  # noqa: PLR0913  # each part of the sign-in address, named
    *, tenant: str, client_id: str, redirect_uri: str, scopes: frozenset[str], state: str, challenge: str
) -> str:
    """Microsoft's sign-in page for the customer's browser: code flow, PKCE S256, consent asked."""
    query = urlencode(
        {
            "client_id": client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "response_mode": "query",
            "scope": " ".join(sorted(scopes)),
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "prompt": "consent",
        }
    )
    where = quote(checked_tenant(tenant), safe="")
    return f"https://{MICROSOFT_LOGIN_HOST}/{where}/oauth2/v2.0/authorize?{query}"


class MicrosoftOAuth:
    """The authorization-code flow with PKCE against Microsoft's fixed token endpoint, for one directory."""

    rotates = True  # every refresh may answer a new refresh token: keep it, drop the old one

    def __init__(self, http: MicrosoftHttp, tenant: str = DEFAULT_TENANT) -> None:
        self._http = http
        self.tenant = checked_tenant(tenant)

    def __repr__(self) -> str:
        return f"MicrosoftOAuth(tenant={self.tenant!r})"

    @property
    def _token_path(self) -> str:
        return f"/{quote(self.tenant, safe='')}/oauth2/v2.0/token"

    def authorize_url(
        self, *, client_id: str, redirect_uri: str, scopes: frozenset[str], state: str, challenge: str
    ) -> str:
        """Microsoft's sign-in page for this directory (:func:`authorize_url`)."""
        return authorize_url(
            tenant=self.tenant, client_id=client_id, redirect_uri=redirect_uri, scopes=scopes, state=state,
            challenge=challenge,
        )  # fmt: skip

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
        answer = await self._http.post_form(MICROSOFT_LOGIN_HOST, self._token_path, form)
        return token_answer(answer, "Microsoft")

    async def refresh(
        self, *, client_id: str, client_secret: SecretStr, refresh_token: SecretStr
    ) -> TokenAnswer:
        """A fresh access token (in memory, for one round) and usually a new refresh token to keep instead."""
        form: dict[str, str | SecretStr] = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
            "client_secret": client_secret,
        }
        answer = await self._http.post_form(MICROSOFT_LOGIN_HOST, self._token_path, form)
        return token_answer(answer, "Microsoft")

    async def revoke(self, token: SecretStr) -> bool:
        """Nothing to call: an app cannot revoke its own grant at Microsoft. Always ``False``."""
        del token  # never sent anywhere
        return False


__all__ = [
    "DEFAULT_TENANT",
    "GRAPH_HOST",
    "MICROSOFT_LOGIN_HOST",
    "MicrosoftHttp",
    "MicrosoftOAuth",
    "authorize_url",
    "checked_tenant",
]
