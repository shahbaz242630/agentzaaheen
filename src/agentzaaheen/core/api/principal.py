"""Who this request acts for: the :class:`Principal` the session gate found (ADR-042 slice 2).

The gate (:class:`~agentzaaheen.core.api.session.SessionGate`) checks every
closed route first. With a live session it reads who signed in, looks up their
role now, and sets them here for the rest of this request; the dashboard's
parts then pass them to every policy call (:func:`acting`). The value lives in
a context variable, so it belongs to this one request and nothing else.

Without a gate (the dashboard started with ``--no-sign-in``, our server's copy,
tests) the app sets the tenant's owner instead (:func:`owner_dependency`), so a
single owner sees exactly what they saw before. With neither, nobody acts:
:func:`acting` answers 401 and nothing is changed.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextvars import ContextVar

from fastapi import HTTPException, Request

from agentzaaheen.core.policy import Principal
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import StoreError

_ACTING: ContextVar[Principal | None] = ContextVar("agentzaaheen_principal", default=None)
_READS = frozenset({"GET", "HEAD"})
NOBODY = "session.needed"  # the same answer as a missing session: sign in

Owner = Callable[[], Awaitable[Principal | None]]


def act_as(principal: Principal | None) -> None:
    """Make ``principal`` the one this request acts for (``None``: nobody)."""
    _ACTING.set(principal)


def current() -> Principal | None:
    """The person this request acts for, or None (outside a request, or nobody signed in)."""
    return _ACTING.get()


def acting() -> Principal:
    """The person this request acts for; 401 if nobody is known (nothing is then changed)."""
    principal = _ACTING.get()
    if principal is None:
        raise HTTPException(status_code=401, detail=NOBODY)
    return principal


def owner_dependency(owner: Owner | None) -> Callable[[Request], Awaitable[None]]:
    """The app's dependency when no one signs in: this request acts for the tenant's owner, if any.

    Only a request that can change something (not GET or HEAD) looks the owner up: reading a page
    never needs to know who is acting, and never waits on the database for it.
    """

    async def as_owner(request: Request) -> None:
        if owner is None or request.method in _READS:
            act_as(None)
            return
        try:
            act_as(await owner())
        except StoreError as exc:
            say(get_logger("agentzaaheen.session"), "principal_unreadable", code=exc.code.value)
            raise HTTPException(status_code=503, detail="session.store_unavailable") from None

    return as_owner
