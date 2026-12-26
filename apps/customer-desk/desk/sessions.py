"""Signing in: a shared name and password, the organisers' own, and a fresh desk behind a random cookie.

Only the SHA-256 of the cookie's token is stored. A desk lives as long as its session;
when either ends, the desk's data is deleted (its spend is kept, see ``limits``).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from pydantic import SecretStr

from desk import seed
from desk.config import Settings
from desk.limits import GUEST, ORGANISER
from desk.log import note
from desk.store import Store, Tx, stamp

COOKIE = "__Host-desk"
type Login = Callable[[], list[tuple[SecretStr, SecretStr]]]


class DesksFullError(Exception):
    """Every desk the settings allow is open."""

    code = "login.full"


class ManyDesksError(Exception):
    """This address opened as many desks today as the settings allow."""

    code = "login.many"


def _bytes(text: str) -> bytes:
    return text.encode("utf-8", errors="surrogatepass")


def _token_hash(token: str) -> str:
    """What a session's random token is stored as, so the database alone opens no desk."""
    return hashlib.sha256(_bytes(token)).hexdigest()


def role_of(login: Login, username: str, password: str) -> str | None:
    """Which login this is, or ``None``. All of them are always compared, in constant time.

    Nothing typed is kept or hashed: the logins stand in a secret file, never in the database. The time may
    tell how long a secret is, never what it holds; ours are long and random.
    """
    found = None
    for role, (name, secret) in zip((GUEST, ORGANISER), login(), strict=False):
        name_ok = hmac.compare_digest(_bytes(username), _bytes(name.get_secret_value()))
        if hmac.compare_digest(_bytes(password), _bytes(secret.get_secret_value())) and name_ok:
            found = role
    return found


def _counted(visitor: str, role: str) -> str:
    """The name an address's new desks are counted under: apart for each login."""
    return visitor if role == GUEST else f"{role}:{visitor}"


class Desks:
    """Opens, finds, refills and deletes desks."""

    def __init__(self, store: Store, settings: Settings, clock: Callable[[], datetime]) -> None:
        self._store, self._settings, self._clock = store, settings, clock

    def may_open(self, visitor: str, role: str) -> None:
        """Raise :class:`ManyDesksError` if this address had its desks for today. Organisers get many more."""
        with self._store.tx() as tx:
            day = self._clock().astimezone(UTC).date().isoformat()
            opened = tx.number(
                "SELECT desks FROM visits WHERE day = ? AND visitor = ?", day, _counted(visitor, role)
            )
        most = self._settings.visitor_desks if role == GUEST else self._settings.organiser_visits
        if opened >= most:
            raise ManyDesksError(ManyDesksError.code)

    def longest_idle(self, role: str) -> str | None:
        """When every desk of this kind is open: the one to end for a new one.

        Raises :class:`DesksFullError` when each was used a short while ago.
        """
        now = self._clock()
        most = self._settings.desks_open if role == GUEST else self._settings.organiser_desks
        with self._store.tx() as tx:
            alive = "FROM desks WHERE ends_at > ? AND role = ?"
            if tx.number(f"SELECT COUNT(*) {alive}", stamp(now), role) < most:
                return None
            idle = stamp(now - timedelta(minutes=self._settings.idle_minutes))
            row = tx.one(
                f"SELECT id {alive} AND used_at < ? ORDER BY used_at LIMIT 1", stamp(now), role, idle
            )
        if row is None:
            note("desk_full")
            raise DesksFullError(DesksFullError.code)
        return str(row["id"])

    def open(self, visitor: str = "", role: str = GUEST) -> str:
        """A fresh desk; the token for its cookie."""
        token, desk_id, now = secrets.token_urlsafe(32), str(uuid4()), self._clock()
        ends = now + timedelta(hours=self._settings.desk_hours)
        with self._store.tx() as tx:
            tx.run(
                "INSERT INTO visits (day, visitor, desks) VALUES (?, ?, 1) "
                "ON CONFLICT (day, visitor) DO UPDATE SET desks = desks + 1",
                now.astimezone(UTC).date().isoformat(), _counted(visitor, role),
            )  # fmt: skip
            tx.run(
                "INSERT INTO desks (id, token_hash, created_at, ends_at, visitor, role, used_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                desk_id, _token_hash(token), stamp(now), stamp(ends), visitor, role, stamp(now),
            )  # fmt: skip
            self._fill(tx, desk_id, now)
        note("desk_opened")
        return token

    def _fill(self, tx: Tx, desk_id: str, now: datetime) -> None:
        seed.fill(tx, desk_id, now)
        tx.history(desk_id, now, "code", "A fresh desk with a made-up business was opened.")

    def find(self, token: str | None) -> str | None:
        """The desk this cookie opens, or ``None`` (no cookie, unknown, or past its time).

        Being asked for counts as use, kept to the minute.
        """
        if not token:
            return None
        now = self._clock()
        with self._store.tx() as tx:
            row = tx.one(
                "SELECT id, used_at FROM desks WHERE token_hash = ? AND ends_at > ?",
                _token_hash(token),
                stamp(now),
            )
            if row is not None and row["used_at"] < stamp(now - timedelta(minutes=1)):
                tx.run("UPDATE desks SET used_at = ? WHERE id = ?", stamp(now), row["id"])
        return None if row is None else str(row["id"])

    def role(self, token: str | None) -> str | None:
        """Which login this cookie's desk was opened with, ``None`` when it opens none. Not counted as use."""
        if not token:
            return None
        with self._store.tx() as tx:
            row = tx.one(
                "SELECT role FROM desks WHERE token_hash = ? AND ends_at > ?",
                _token_hash(token), stamp(self._clock()),
            )  # fmt: skip
        return None if row is None else str(row["role"])

    def version(self, desk_id: str, token: str | None) -> int | None:
        """The desk's version for its live events, ``None`` when the session is over. Not counted as use."""
        with self._store.tx() as tx:
            row = tx.one(
                "SELECT version FROM desks WHERE id = ? AND token_hash = ? AND ends_at > ?",
                desk_id, _token_hash(token or ""), stamp(self._clock()),
            )  # fmt: skip
        return None if row is None else int(row["version"])

    def reset(self, desk_id: str) -> None:
        """Start again: the same desk with fresh contents. What it used of its limits stays used.

        The website is sealed and only goes with its desk, so the desk itself is made anew: same id,
        same session, same end.
        """
        with self._store.tx() as tx:
            old = tx.one("SELECT * FROM desks WHERE id = ?", desk_id)
            if old is None:
                return
            tx.run("DELETE FROM desks WHERE id = ?", desk_id)
            tx.run(
                "INSERT INTO desks (id, token_hash, created_at, ends_at, typed, version, visitor, role, "
                "used_at, free_runs) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                desk_id, old["token_hash"], old["created_at"], old["ends_at"], old["typed"], old["version"],
                old["visitor"], old["role"], old["used_at"], old["free_runs"],
            )  # fmt: skip
            self._fill(tx, desk_id, self._clock())

    def end(self, desk_id: str) -> None:
        """Delete a desk and everything on it."""
        with self._store.tx() as tx:
            tx.run("DELETE FROM desks WHERE id = ?", desk_id)

    def ended(self) -> list[str]:
        """The desks past their time that are still stored."""
        with self._store.tx() as tx:
            return [r["id"] for r in tx.all("SELECT id FROM desks WHERE ends_at <= ?", stamp(self._clock()))]
