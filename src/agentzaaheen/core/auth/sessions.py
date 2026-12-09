"""Who is signed in to the dashboard (ADR-SEC-010): sessions in memory, and the wait after failed sign-ins.

A session is a random token in a cookie. Only its SHA-256 is kept, here in
memory, so a restart signs everyone out and nothing is stored that could be
stolen. A session ends after ``IDLE_AFTER`` with nothing done by a person, after
``LONGEST`` whatever happens, or when signed out. At most ``MAX_LIVE`` per person
at once; a new one beyond that ends that person's oldest.

Each session knows who signed in: the user id of the passkey that signed it
(ADR-042). A session cannot be started without one, and sessions are never
kept across a restart, so there is no session that does not say who it is.

Each session also keeps the host it was started at (``rp_id``: ``localhost`` or
the owner's site address, ADR-042 §8). It counts only at that host, and moving
or removing the site address ends every session started there
(:meth:`Sessions.end_at`).
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

IDLE_AFTER = timedelta(hours=3)
LONGEST = timedelta(hours=12)
MAX_LIVE = 3
TOKEN_BYTES = 32
FAILS_ALLOWED = 5
FAILS_WINDOW = timedelta(minutes=10)
WAIT_AFTER_FAILS = timedelta(minutes=1)


class SessionCheck(StrEnum):
    """What a token is worth now. ``IDLE`` and ``LIMIT`` mean it was live and has just ended."""

    LIVE = "session.live"
    NONE = "session.none"
    IDLE = "session.idle"
    LIMIT = "session.limit"


@dataclass
class _Live:
    started: datetime
    last_active: datetime
    user_id: UUID
    rp_id: str = "localhost"  # the host it was started at, and counts at only


@dataclass(frozen=True)
class Started:
    """A new session's token (for the cookie only), and whether that person's oldest was ended for room."""

    token: str
    ended_oldest: bool


def _key(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Sessions:
    """The live sessions, by the SHA-256 of their tokens."""

    def __init__(self, clock: Callable[[], datetime]) -> None:
        self._clock = clock
        self._live: dict[str, _Live] = {}

    def start(self, user_id: UUID, rp_id: str = "localhost") -> Started:
        """A new session for ``user_id`` at ``rp_id`` from now; their oldest ends if ``MAX_LIVE`` are kept.

        Each person counts on their own (ADR-042): one person signing in on a fourth device never signs
        anyone else out.
        """
        now = self._clock()
        ended_oldest = False
        theirs = [key for key, live in self._live.items() if live.user_id == user_id]
        if len(theirs) >= MAX_LIVE:
            oldest = min(theirs, key=lambda k: self._live[k].started)
            del self._live[oldest]
            ended_oldest = True
        token = secrets.token_urlsafe(TOKEN_BYTES)
        self._live[_key(token)] = _Live(started=now, last_active=now, user_id=user_id, rp_id=rp_id)
        return Started(token=token, ended_oldest=ended_oldest)

    def who(self, token: str | None) -> UUID | None:
        """Who signed in with ``token`` (its user id), whether or not it has lapsed; None if unknown.

        Ask :meth:`check` whether it is still live.
        """
        live = self._live.get(_key(token)) if token else None
        return None if live is None else live.user_id

    def host_of(self, token: str | None) -> str | None:
        """The host ``token``'s session was started at, or None if it names none."""
        live = self._live.get(_key(token)) if token else None
        return None if live is None else live.rp_id

    def end_at(self, rp_id: str) -> list[UUID]:
        """End every session started at ``rp_id``; whose each was (one entry per session ended)."""
        ended = [key for key, live in self._live.items() if live.rp_id == rp_id]
        return [self._live.pop(key).user_id for key in ended]

    def check(self, token: str | None, *, active: bool) -> SessionCheck:
        """Whether ``token`` is live now; ``active`` (a person did something) restarts the idle time."""
        if not token:
            return SessionCheck.NONE
        key = _key(token)
        live = self._live.get(key)
        if live is None:
            return SessionCheck.NONE
        now = self._clock()
        if now - live.started >= LONGEST:
            del self._live[key]
            return SessionCheck.LIMIT
        if now - live.last_active >= IDLE_AFTER:
            del self._live[key]
            return SessionCheck.IDLE
        if active:
            live.last_active = now
        return SessionCheck.LIVE

    def end(self, token: str | None) -> bool:
        """End the session ``token`` names; whether one was live."""
        return bool(token) and self._live.pop(_key(token or ""), None) is not None

    def live(self) -> int:
        """How many sessions are kept (some may have lapsed and not been checked since)."""
        return len(self._live)


class SignInWait:
    """After ``FAILS_ALLOWED`` failed sign-ins within ``FAILS_WINDOW``, sign-in waits ``WAIT_AFTER_FAILS``."""

    def __init__(self, clock: Callable[[], datetime]) -> None:
        self._clock = clock
        self._fails: list[datetime] = []
        self._until: datetime | None = None

    def waiting(self) -> bool:
        """Whether sign-in must wait now."""
        if self._until is None:
            return False
        if self._clock() >= self._until:
            self._until = None
            return False
        return True

    def failed(self) -> bool:
        """Count one failure; whether this one starts the wait."""
        now = self._clock()
        self._fails = [at for at in self._fails if now - at < FAILS_WINDOW] + [now]
        if len(self._fails) >= FAILS_ALLOWED:
            self._fails = []
            self._until = now + WAIT_AFTER_FAILS
            return True
        return False

    def succeeded(self) -> None:
        """A good sign-in clears the count."""
        self._fails = []
