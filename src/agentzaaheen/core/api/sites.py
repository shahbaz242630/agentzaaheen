"""The web door's host check: this computer's own address, and the owner's site address (ADR-042 §8).

:class:`SiteDoor` answers only requests whose ``Host`` header names
``localhost``/``127.0.0.1`` or, while one is set, the site address's exact host
name (equality of the parsed host name, never a substring). Anything else is
refused before any route runs, as Starlette's ``TrustedHostMiddleware`` did:
that is what stops a hostile page reaching this server through DNS rebinding.

The site address is answered only where the dashboard asks for a sign-in
(``remote=True``): without one every request acts as the owner, so such a copy
must never be reachable from outside this computer.

The request's site is kept on the request (:func:`site_here`) and, while the
request runs, as :func:`~agentzaaheen.core.auth.current_site`, so the passkey
checks use that host's name and origin. Behind the owner's tunnel or proxy the
server still sees a plain http request from this computer; ``X-Forwarded-*``
headers are never trusted (uvicorn is started without proxy headers). The
site address the owner saved is the truth: a request whose ``Host`` is the
site's came through it, and so over https.
"""

from __future__ import annotations

from fastapi import Request
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from agentzaaheen.core.auth import Site, Sites, is_local, through
from agentzaaheen.core.sdk import get_logger, say

SITE_KEY = "agentzaaheen.site"  # where the door keeps the request's site in its scope
# Headers a reverse proxy or tunnel adds. A request carrying one did not come straight from a browser on
# this computer, whatever its Host says (used where only this computer's own page may ask).
PROXY_HEADERS = (
    "forwarded",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-real-ip",
    "cf-connecting-ip",
    "cf-ray",
    "cf-access-jwt-assertion",
    "via",
)


class SiteDoor:
    """ASGI middleware: refuse any host but localhost and (with sign-in) the site address; note which."""

    def __init__(self, app: ASGIApp, *, sites: Sites, remote: bool) -> None:
        """``remote``: the site address may be answered (only where the dashboard asks for a sign-in)."""
        self._app = app
        self._sites = sites
        self._remote = remote

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass the request on with its site, or answer 400 for a host that is not ours."""
        if scope["type"] not in {"http", "websocket"}:
            await self._app(scope, receive, send)
            return
        site = self._sites.for_host(Headers(scope=scope).get("host", ""))
        if site is not None and not is_local(site) and not self._remote:
            site = None
        if site is None:
            say(get_logger("agentzaaheen.api"), "site_host_refused")
            await PlainTextResponse("Invalid host header", status_code=400)(scope, receive, send)
            return
        scope[SITE_KEY] = site
        with through(site):
            await self._app(scope, receive, send)


def site_here(request: Request) -> Site | None:
    """The site this request came through (``None`` only in an app built without the door)."""
    found = request.scope.get(SITE_KEY)
    return found if isinstance(found, Site) else None


def remote_here(request: Request) -> bool:
    """Whether this request came through the site address (so over https, through the owner's proxy)."""
    site = site_here(request)
    return site is not None and not is_local(site)


def origin_here(request: Request) -> str:
    """The origin the page asking must have: the site address itself, or this computer's own address."""
    site = site_here(request)
    if site is not None and not is_local(site):
        return site.origin
    return f"{request.url.scheme}://{request.headers.get('host', '')}"


def secure_here(request: Request) -> bool:
    """Whether a cookie set now must be ``Secure``: always at the site address (https), else if https."""
    return remote_here(request) or request.url.scheme == "https"


def base_here(request: Request) -> str:
    """This dashboard's own address as the browser reached it, without a trailing slash.

    At the site address it is the saved address (never a forwarded header); at localhost the request's.
    """
    site = site_here(request)
    if site is not None and not is_local(site):
        return site.origin
    return str(request.base_url).rstrip("/")


def proxied(request: Request) -> bool:
    """Whether a reverse proxy or tunnel passed this request on (it carries a header one adds)."""
    return any(name in request.headers for name in PROXY_HEADERS)
