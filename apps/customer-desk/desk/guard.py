"""What every request passes first: size, rate, host, and for changes our own page only.

Plain ASGI, so it also covers the page's files, unknown paths and the live events.
Every answer leaves with the security headers, the refusals too.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections import Counter as Counts
from collections.abc import Callable, Mapping, MutableMapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from desk.config import Settings
from desk.files import MAX_BYTES
from desk.limits import GUEST, ORGANISER, Counter, visitor
from desk.log import note
from desk.sessions import COOKIE

MAX_BODY = 64 * 1024
MAX_UNKNOWN_BODY = 8 * 1024  # from a caller without a session: signing in needs no more
BODY_SECONDS = 15.0  # for a whole body to arrive
BODY_GRACE_SECONDS = 1.0  # one that came just now never makes room for another
BODIES: Mapping[str | None, int] = {None: 40, GUEST: 40, ORGANISER: 20}  # on their way at once, by login
BODIES_PER_VISITOR = 10
ROOM_SECONDS, ROOM_LOOK_SECONDS = 3.0, 0.05  # how long one waits for its address to have room again
SESSION_PATH = "/api/session"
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

    def __init__(
        self,
        app: ASGIApp,
        settings: Settings,
        monotonic: Callable[[], float],
        role: Callable[[str | None], str | None],
    ) -> None:
        self._app = app
        self._role = role  # which login a cookie belongs to, ``None`` when it opens no desk
        self.bodies = _Bodies()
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
        body = b""
        if refused is None and scope["method"] not in {"GET", "HEAD"}:
            try:
                body = await self._body(scope, headers, receive, who)
            except ClientDisconnect:  # cut off half way: half a wish is no wish, so nothing is done
                return
            except _Refused as exc:
                refused = exc.status, exc.code
        if refused:  # the rest of the body is not waited for, so the connection ends here
            answer = JSONResponse(
                {"detail": refused[1]}, status_code=refused[0], headers={"Connection": "close"}
            )
            await answer(scope, receive, dressed)
            return
        try:
            await self._app(scope, _replay(body, receive), dressed)
        except Exception as exc:  # noqa: BLE001 - the last door: nothing of an error may reach the visitor or the server's log
            note("request_failed", error=type(exc).__name__)
            if not started:
                await JSONResponse({"detail": "server.error"}, status_code=500)(scope, receive, dressed)

    async def _body(self, scope: Scope, headers: Headers, receive: Receive, who: str) -> bytes:
        """The whole body. What is too large is refused by its own word for its size, before it is read."""
        upload = scope["path"] == UPLOAD_PATH
        role = self._role_of(Request(scope).cookies.get(COOKIE))
        if role is None and not scope["path"].startswith(SESSION_PATH):
            raise _Refused(401, "login.needed")  # whatever it says, the answer is known
        most = (MAX_BYTES if upload else MAX_BODY) if role else MAX_UNKNOWN_BODY
        size = headers.get("content-length", "0")
        body = None
        if not size.isdigit() or int(size) <= most:
            body = await self.bodies.read(receive, most, who, role)
        if body is not None:
            return body
        raise _Refused(413, "file.too_large" if upload else "request.too_large")

    def _visitor(self, scope: Scope, headers: Headers) -> str:
        if self._behind_tunnel and (told := headers.get("cf-connecting-ip")):
            return visitor(told)
        client = scope.get("client")
        return visitor(client[0]) if client else "unknown"

    def _asks(self, scope: MutableMapping[str, Any], who: str) -> str:
        """Whose requests are counted together: an address, but each open desk of the organisers apart.

        Many judges may sit in one office, and the page of one asks a few hundred times a minute while
        the team works. Only a cookie that opens such a desk counts apart: a made-up one gains nothing.
        """
        token = Request(scope).cookies.get(COOKIE)
        return f"{who}|{token}" if token and self._role_of(token) == ORGANISER else who

    def _role_of(self, token: str | None) -> str | None:
        try:
            return self._role(token)
        except sqlite3.Error:
            return None

    def _refusal(self, scope: MutableMapping[str, Any], headers: Headers, who: str) -> tuple[int, str] | None:
        asks = self._asks(scope, who)
        if self._requests.wait(asks):
            return 429, "request.too_many"
        self._requests.add(asks)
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


class _Refused(Exception):  # noqa: N818  # not an error: the door said no
    """The body was not taken."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status, self.code = status, code


@dataclass(eq=False)
class _Held:
    """One body on its way."""

    who: str
    role: str | None
    since: float
    clock: asyncio.Timeout


class _Bodies:
    """The bodies that are still coming in: so many at once, and each for a short while only.

    Visitors, organisers and those who are not signed in have places apart, so none can take the
    others'. Where all places of a kind are taken, an address that holds more of them than the new one
    gives one up; else the body that has been coming longest does, because an honest one is here in a
    moment and only a slow one is still waiting.
    """

    def __init__(self) -> None:
        self.held: list[_Held] = []

    async def read(self, receive: Receive, most: int, who: str, role: str | None) -> bytes | None:
        """The whole body, or ``None`` when it is too large (it is not read further)."""
        loop = asyncio.get_running_loop()
        # An office that signs in together: the bodies before this one are here in a moment.
        end = loop.time() + ROOM_SECONDS
        while self._share_taken(who, role) and loop.time() < end:
            await asyncio.sleep(ROOM_LOOK_SECONDS)
        now = loop.time()
        self._make_room(who, role, now)
        try:
            async with asyncio.timeout(BODY_SECONDS) as clock:
                mine = _Held(who, role, now, clock)
                self.held.append(mine)
                try:
                    return await _pieces(receive, most)
                finally:
                    if mine in self.held:
                        self.held.remove(mine)
        except TimeoutError:
            raise _Refused(408, "request.slow") from None

    def _share_taken(self, who: str, role: str | None) -> bool:
        """Whether this address has as many on their way as it may."""
        if role == ORGANISER:
            return False
        return sum(1 for one in self.held if one.who == who and one.role != ORGANISER) >= BODIES_PER_VISITOR

    def _make_room(self, who: str, role: str | None, now: float) -> None:
        if self._share_taken(who, role):
            raise _Refused(503, "request.busy")
        same = [one for one in self.held if one.role == role]
        if len(same) < BODIES[role]:
            return
        counts = Counts(one.who for one in same)
        most = max(counts.values())
        if role != ORGANISER and most > counts[who] + 1:  # somebody else holds more than their part
            gone = next(one for one in same if counts[one.who] == most)
        elif now - same[0].since >= BODY_GRACE_SECONDS:
            gone = same[0]
        else:
            raise _Refused(503, "request.busy")
        self.held.remove(gone)
        gone.clock.reschedule(now)


async def _pieces(receive: Receive, most: int) -> bytes | None:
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
