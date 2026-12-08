"""Signing in to the dashboard and out again (ADR-SEC-010, F19 slice 2).

With a :class:`SessionGate` every ``/api`` route needs a live session, except
the few in :data:`OPEN_ROUTES` (passkey status and set-up, the first one with
no code included, and signing in and out). The page files are not routes, so
the sign-in screen can always load.
Signing in is one Windows Hello touch; the session lives in a cookie that holds
a random token, HttpOnly and SameSite=Strict, kept here only as a hash; Secure
at the owner's https site address (ADR-042 §8) and whenever served over https.
The cookie names no domain, so a browser sends it only to the host that set it:
a sign-in at localhost is not one at the site address, and the other way round.

A call counts as a person's action, and so restarts the 3 idle hours, only
when the page marks it with ``X-AgentZaaheen-Active: 1``; anything automatic
leaves the mark off, so an open page never keeps itself signed in.

Without a gate (our server's copy, tests) nothing is asked and
``GET /api/session`` says sign-in is not needed here.

A session says **who** signed in (the passkey's user, ADR-042). Every closed
route looks that person's role up again and makes them the request's
:class:`~agentzaaheen.core.policy.Principal` (``api.principal.acting``); a
person since disabled, or with no membership any more, is signed out.

A person who belongs to some workspaces only (no tenant-wide role, ADR-042
slice 4) reaches their workspaces' routes (the workspace door checks each one),
their own account and the few pages every person needs
(:data:`ANY_MEMBER_ROUTES`); every other route answers them 404, as if it were
not there, so the tenant's other workspaces never show through a tenant-wide
page.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict

from agentzaaheen.core.api.agents import StepUpOptions
from agentzaaheen.core.api.principal import act_as
from agentzaaheen.core.api.workspaces import uses_door
from agentzaaheen.core.api.sites import secure_here
from agentzaaheen.core.auth import LONGEST, PasskeyError, SessionCheck, Sessions, SignInWait
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import StoreError

COOKIE = "az_session"
ACTIVE_HEADER = "X-AgentZaaheen-Active"
# (method, route template) that answer without a session: everything needed to get one.
OPEN_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/api/session"),
        ("POST", "/api/session/options"),
        ("POST", "/api/session"),
        ("POST", "/api/session/sign-out"),
        ("GET", "/api/passkey"),
        ("POST", "/api/passkey/enrol/options"),
        ("POST", "/api/passkey/enrol"),
        ("POST", "/api/passkey/first/options"),
        ("POST", "/api/passkey/first"),
        # Google sends the browser back here from another site, so the Strict session cookie does not come
        # along. It decides nothing: it moves the state and code into the page's fragment, and the page sends
        # them, signed in, to POST /api/oauth/finish (ADR-045).
        ("GET", "/api/oauth/callback"),
        # An invite's link (ADR-042 slice 4): the page, and accepting it, come before the person has an
        # account. Accepting waits after 5 failures in 10 minutes; the token never names itself in a log.
        ("GET", "/invite"),
        ("POST", "/api/invites/accept/options"),
        ("POST", "/api/invites/accept"),
    }
)
# (method, route template) that every signed-in person reaches, one with workspace roles only too: their own
# account, the frame of the page (the product's name), the list of the workspaces they have a role in, and
# the Members page (which shows and changes only what their role in each scope allows).
ANY_MEMBER_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("GET", "/api/workspaces"),
        ("GET", "/api/models"),
        ("GET", "/api/settings"),
        ("GET", "/api/passkeys"),
        ("POST", "/api/passkeys/add/step-up-options"),
        ("POST", "/api/passkeys/add/options"),
        ("POST", "/api/passkeys/add"),
        ("POST", "/api/passkeys/{ref}/rename"),
        ("POST", "/api/passkeys/{ref}/remove/options"),
        ("POST", "/api/passkeys/{ref}/remove"),
        ("GET", "/api/members"),
        ("POST", "/api/members/invites/options"),
        ("POST", "/api/members/invites"),
        ("POST", "/api/members/invites/{invite_id}/revoke"),
        ("POST", "/api/members/{user_id}/role/options"),
        ("POST", "/api/members/{user_id}/role"),
    }
)
NOT_HERE = "access.not_found"  # a tenant-wide route, asked by a person with workspace roles only
BY_BUTTON = "session.by_button"
REPLACED = "session.replaced"
NO_ACCESS = "session.no_access"  # the person was disabled, or lost every role, since signing in


class SignIns(Protocol):
    """The passkey checks sign-in needs (``PasskeyApprovals`` through the laptop's switches in real use)."""

    async def sign_in_options(self) -> dict[str, Any]:
        """Options for Windows Hello to sign in."""
        ...

    async def sign_in(self, credential: dict[str, Any]) -> UUID | None:
        """Who signed the answer (their user id), or None if it does not hold (audited)."""
        ...

    async def signed_out(self, reason: str, user_id: UUID | None = None) -> None:
        """Audit a session's end (``user_id``: whose it was, when known)."""
        ...

    async def principal(self, user_id: UUID) -> Principal | None:
        """The person ``user_id`` with their role now, or None if they have none here."""
        ...


class SessionOut(BaseModel):
    """What the page is told: whether sign-in is needed here, and whether this browser is signed in."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    required: bool
    signed_in: bool


class SignInAnswer(BaseModel):
    """Windows Hello's signed answer to the sign-in challenge."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    credential: dict[str, Any]


class SessionGate:
    """Who is signed in, and the check every closed route runs first."""

    def __init__(
        self,
        sign_ins: SignIns,
        clock: Callable[[], datetime],
        *,
        fresh_chats: Callable[[], Awaitable[object]] | None = None,
    ) -> None:
        """``fresh_chats`` ends every chat conversation; it runs whenever a sign-in starts or ends (F19)."""
        self._sign_ins = sign_ins
        self._fresh_chats = fresh_chats
        self._sessions = Sessions(clock)
        self._wait = SignInWait(clock)

    async def require(self, request: Request) -> None:
        """Let the request through only with a live session (or to an open route); else 401.

        With a live session, the person who signed in, with their role now, is who the request acts for.
        """
        act_as(None)
        route = getattr(request.scope.get("route"), "path", None)
        if (request.method, route) in OPEN_ROUTES:
            return
        token = request.cookies.get(COOKIE)
        user = self._sessions.who(token)
        checked = self._sessions.check(token, active=request.headers.get(ACTIVE_HEADER) == "1")
        if checked is SessionCheck.LIVE and user is not None:
            principal = await self._principal(token, user)
            if not reaches(request.method, route, request.scope.get("route"), principal):
                raise HTTPException(status_code=404, detail=NOT_HERE)
            act_as(principal)
            return
        if checked is not SessionCheck.NONE:
            await self._ended(checked.value, user)
        raise HTTPException(status_code=401, detail="session.needed")

    async def _principal(self, token: str | None, user: UUID) -> Principal:
        """The signed-in person with their role now; signed out (401) if they no longer have one."""
        try:
            principal = await self._sign_ins.principal(user)
        except StoreError as exc:
            say(get_logger("agentzaaheen.session"), "principal_unreadable", code=exc.code.value)
            raise HTTPException(status_code=503, detail="session.store_unavailable") from None
        if principal is None:
            self._sessions.end(token)
            say(get_logger("agentzaaheen.session"), "session_no_access", actor=f"user:{user}")
            await self._ended(NO_ACCESS, user)
            raise HTTPException(status_code=401, detail="session.needed")
        return principal

    def signed_in(self, request: Request) -> bool:
        """Whether this request carries a live session (does not count as a person's action)."""
        return self._sessions.check(request.cookies.get(COOKIE), active=False) is SessionCheck.LIVE

    async def options(self) -> dict[str, Any]:
        """Options for the sign-in signature, unless sign-in must wait."""
        if self._wait.waiting():
            raise HTTPException(status_code=429, detail="session.wait")
        try:
            return await self._sign_ins.sign_in_options()
        except PasskeyError as exc:
            raise HTTPException(status_code=409, detail=exc.code) from None
        except StoreError:
            raise HTTPException(status_code=503, detail="session.store_unavailable") from None

    async def sign_in(self, request: Request, response: Response, credential: dict[str, Any]) -> None:
        """Check the signed answer; if it holds, start a session and set its cookie. Else 403 (or 429)."""
        if self._wait.waiting():
            raise HTTPException(status_code=429, detail="session.wait")
        try:
            who = await self._sign_ins.sign_in(credential)
        except StoreError:
            raise HTTPException(status_code=503, detail="session.store_unavailable") from None
        if who is None:
            log = get_logger("agentzaaheen.session")
            say(log, "sign_in_failed")
            if self._wait.failed():
                say(log, "sign_in_waiting")
            raise HTTPException(status_code=403, detail="session.sign_in_failed")
        self._wait.succeeded()
        await self.start(request, response, who)

    async def start(self, request: Request, response: Response, user_id: UUID) -> None:
        """Start a session for ``user_id``, just proven by Windows Hello (sign-in or a new passkey)."""
        self.end_cookie(request)  # a browser holds one session at most
        started = self._sessions.start(user_id)
        say(get_logger("agentzaaheen.session"), "session_started", actor=f"user:{user_id}")
        if started.ended_oldest:  # this person's oldest sign-in made room for this one, audited as theirs
            await self._ended(REPLACED, user_id)
        else:
            await self._end_chats()  # a new sign-in starts every chat afresh (after a restart, too)
        response.set_cookie(
            COOKIE,
            started.token,
            max_age=int(LONGEST.total_seconds()),
            path="/",
            secure=secure_here(request),  # always at the site address (https through the owner's proxy)
            httponly=True,
            samesite="strict",
        )

    def end_cookie(self, request: Request) -> bool:
        """End the session this request carries, without auditing; whether one was live."""
        return self._sessions.end(request.cookies.get(COOKIE))

    async def sign_out(self, request: Request, response: Response) -> None:
        """End this browser's session (audited if one was live) and clear its cookie."""
        user = self._sessions.who(request.cookies.get(COOKIE))
        if self.end_cookie(request):
            await self._ended(BY_BUTTON, user)
        response.delete_cookie(
            COOKIE, path="/", secure=secure_here(request), httponly=True, samesite="strict"
        )

    async def _ended(self, reason: str, user_id: UUID | None = None) -> None:
        log = get_logger("agentzaaheen.session")
        say(log, "session_ended", reason=reason)
        try:
            await self._sign_ins.signed_out(reason, user_id)
        except StoreError as exc:  # the line above already says it ended; the audit row is what failed
            say(log, "session_audit_failed", code=exc.code.value)
        await self._end_chats()

    async def _end_chats(self) -> None:
        # Signing in or out never fails because a chat could not be ended: it ends itself after 3 h idle.
        if self._fresh_chats is None:
            return
        try:
            await self._fresh_chats()
        except StoreError as exc:
            say(get_logger("agentzaaheen.session"), "chats_end_failed", code=exc.code.value)


def reaches(method: str, path: str | None, route: object, principal: Principal) -> bool:
    """Whether ``principal`` may reach this route at all: a tenant-wide role reaches every route.

    A person with workspace roles only reaches their workspaces' routes (the door then checks which
    workspace) and :data:`ANY_MEMBER_ROUTES`.
    """
    if principal.tenant_role is not None or principal.user_id is None:
        return True
    return (method, path) in ANY_MEMBER_ROUTES or uses_door(route)


def session_routes(app: FastAPI, gate: SessionGate | None, refuse_foreign: Callable[..., Any]) -> None:
    """Signing in and out, and whether this browser is signed in."""

    def ready() -> SessionGate:
        if gate is None:
            raise HTTPException(status_code=404, detail="session.not_needed")
        return gate

    @app.get("/api/session")
    async def status(request: Request) -> SessionOut:
        if gate is None:
            return SessionOut(required=False, signed_in=False)
        return SessionOut(required=True, signed_in=gate.signed_in(request))

    @app.post("/api/session/options", dependencies=[Depends(refuse_foreign)])
    async def options() -> StepUpOptions:
        return StepUpOptions(options=await ready().options())

    @app.post("/api/session", dependencies=[Depends(refuse_foreign)])
    async def sign_in(answer: SignInAnswer, request: Request, response: Response) -> SessionOut:
        await ready().sign_in(request, response, answer.credential)
        return SessionOut(required=True, signed_in=True)

    @app.post("/api/session/sign-out", dependencies=[Depends(refuse_foreign)])
    async def sign_out(request: Request, response: Response) -> SessionOut:
        await ready().sign_out(request, response)
        return SessionOut(required=True, signed_in=False)
