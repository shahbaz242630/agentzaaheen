"""What every request passes first: size, rate, host, and for changes our own page only.

Plain ASGI, so it also covers the page's files, unknown paths and the live events.
Every answer leaves with the security headers, the refusals too.
"""

from __future__ import annotations

from collections.abc import Callable, MutableMapping
from typing import Any
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from desk.config import Settings
from desk.files import MAX_BYTES
from desk.limits import Counter, visitor
from desk.log import note

MAX_BODY = 64 * 1024
UPLOAD_PATH = "/api/files"  # the one place that takes more: a file's own bytes
# The same header and values as the platform's own page (core.api.app; a test compares them).
REQUEST_HEADER = "X-AgentZaaheen-Request"
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; "
        "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "X-Robots-Tag": "noindex, nofollow, noarchive",
    "Strict-Transport-Security": "max-age=31536000",
}
VISITOR_KEY = "desk.visitor"


class Guard:
    """The first door. ``scope[VISITOR_KEY]`` tells the routes who asks, for the sign-in limit."""

    def __init__(self, app: ASGIApp, settings: Settings, monotonic: Callable[[], float]) -> None:
        self._app = app
        self._site = settings.site
        self._hosts = {urlsplit(settings.site).hostname, "localhost", "127.0.0.1"}
        self._behind_tunnel = settings.behind_tunnel
        self._requests = Counter(settings.requests_per_minute, 60.0, monotonic)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Refuse, or pass the request on."""
        if scope["type"] != "http":
            if scope["type"] == "lifespan":
                await self._app(scope, receive, send)
            return  # no websockets here
        started = False

        async def dressed(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(raw=message["headers"])
                headers.update(HEADERS)
                private = scope["path"].startswith(("/api", "/shop"))
                headers["Cache-Control"] = "no-store" if private else "no-cache"
                message["headers"] = headers.raw
            await send(message)

        headers = Headers(scope=scope)
        who = self._visitor(scope, headers)
        scope[VISITOR_KEY] = who
        refused = self._refusal(scope, headers, who)
        try:
            body = b"" if refused else await _body(scope, receive)
        except ClientDisconnect:  # cut off half way: half a wish is no wish, so nothing is done
            return
        if body is None:
            refused = (413, "file.too_large" if scope["path"] == UPLOAD_PATH else "request.too_large")
        if refused:
            await JSONResponse({"detail": refused[1]}, status_code=refused[0])(scope, receive, dressed)
            return
        try:
            await self._app(scope, _replay(body or b"", receive), dressed)
        except Exception as exc:  # noqa: BLE001 - the last door: nothing of an error may reach the visitor or the server's log
            note("request_failed", error=type(exc).__name__)
            if not started:
                await JSONResponse({"detail": "server.error"}, status_code=500)(scope, receive, dressed)

    def _visitor(self, scope: Scope, headers: Headers) -> str:
        if self._behind_tunnel and (told := headers.get("cf-connecting-ip")):
            return visitor(told)
        client = scope.get("client")
        return visitor(client[0]) if client else "unknown"

    def _refusal(self, scope: MutableMapping[str, Any], headers: Headers, who: str) -> tuple[int, str] | None:
        if self._requests.wait(who):
            return 429, "request.too_many"
        self._requests.add(who)
        try:
            host = urlsplit(f"//{headers.get('host', '')}").hostname
        except ValueError:  # such as "["
            host = None
        if host not in self._hosts:
            return 400, "request.wrong_host"
        if scope["method"] in {"GET", "HEAD"}:
            return None
        if headers.get(REQUEST_HEADER) != "1" or headers.getlist("origin") != [self._site]:
            return 403, "request.forbidden"
        return None


async def _body(scope: Scope, receive: Receive) -> bytes | None:
    """The whole body, or ``None`` when it is too large (it is not read further)."""
    if scope["method"] in {"GET", "HEAD"}:
        return b""
    most = MAX_BYTES if scope["path"] == UPLOAD_PATH else MAX_BODY
    parts, size = [], 0
    while True:
        message = await receive()
        if message["type"] != "http.request":
            raise ClientDisconnect
        parts.append(message.get("body", b""))
        size += len(parts[-1])
        if size > most:
            return None
        if not message.get("more_body", False):
            return b"".join(parts)


def _replay(body: bytes, receive: Receive) -> Receive:
    """Hand the read body to the app once, then whatever really comes (the visitor leaving)."""
    given = False

    async def again() -> Message:
        nonlocal given
        if given:
            return await receive()
        given = True
        return {"type": "http.request", "body": body, "more_body": False}

    return again
