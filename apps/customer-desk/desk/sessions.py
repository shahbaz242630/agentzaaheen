"""Signing in: one shared name and password, and a fresh desk behind a random cookie.

Only the SHA-256 of the cookie's token is stored. A desk lives as long as its session;
when either ends, the desk's data is deleted (its spend is kept, see ``limits``).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import uuid4

from pydantic import SecretStr

from desk import seed
from desk.config import Settings
from desk.log import note
from desk.store import Store, Tx, stamp

COOKIE = "__Host-desk"
type Login = Callable[[], tuple[SecretStr, SecretStr]]


class DesksFullError(Exception):
    """Every desk the settings allow is open."""

    code = "login.full"


def _hash(text: str) -> bytes:
    return hashlib.sha256(text.encode("utf-8", errors="surrogatepass")).digest()


def login_ok(login: Login, username: str, password: str) -> bool:
    """Whether the name and the password are right. Both are always compared, in constant time."""
    name, secret = login()
    name_ok = hmac.compare_digest(_hash(username), _hash(name.get_secret_value()))
    return hmac.compare_digest(_hash(password), _hash(secret.get_secret_value())) and name_ok


class Desks:
    """Opens, finds, refills and deletes desks."""

    def __init__(self, store: Store, settings: Settings, clock: Callable[[], datetime]) -> None:
        self._store, self._settings, self._clock = store, settings, clock

    def open(self) -> str:
        """A fresh desk; the token for its cookie. Raises :class:`DesksFullError`."""
        token, desk_id, now = secrets.token_urlsafe(32), str(uuid4()), self._clock()
        ends = now + timedelta(hours=self._settings.desk_hours)
        with self._store.tx() as tx:
            if (
                tx.number("SELECT COUNT(*) FROM desks WHERE ends_at > ?", stamp(now))
                >= self._settings.desks_open
            ):
                note("desk_full")
                raise DesksFullError(DesksFullError.code)
            tx.run(
                "INSERT INTO desks (id, token_hash, created_at, ends_at) VALUES (?, ?, ?, ?)",
                desk_id, _hash(token).hex(), stamp(now), stamp(ends),
            )  # fmt: skip
            self._fill(tx, desk_id, now)
        note("desk_opened")
        return token

    def _fill(self, tx: Tx, desk_id: str, now: datetime) -> None:
        seed.fill(tx, desk_id, now)
        tx.history(desk_id, now, "code", "A fresh desk with a made-up business was opened.")

    def find(self, token: str | None) -> str | None:
        """The desk this cookie opens, or ``None`` (no cookie, unknown, or past its time)."""
        if not token:
            return None
        with self._store.tx() as tx:
            row = tx.one(
                "SELECT id FROM desks WHERE token_hash = ? AND ends_at > ?",
                _hash(token).hex(),
                stamp(self._clock()),
            )
        return None if row is None else str(row["id"])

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
                "INSERT INTO desks (id, token_hash, created_at, ends_at, typed, version) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                desk_id, old["token_hash"], old["created_at"], old["ends_at"], old["typed"], old["version"],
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
