"""The limits: money and calls to Claude, wrong sign-ins, requests per visitor's address.

**Money fails closed.** The key has no limit of its own, so this is the only guard:

- before a call its worst case is reserved in one transaction that also checks the
  desk's, the day's and the month's caps (UTC), so simultaneous calls cannot pass one;
- a call with usable token counts settles at its real cost; any other ending (a
  timeout, a cut line, a bad reply, a crash, a restart) keeps the full reservation;
- a spend table that cannot be read or written, or a missing price, means no call.

Rows of ``spend`` are never deleted: a new sign-in, a reset or an ended desk gives
nothing back. The first time a day or a month passes 50% and 80% of its cap, one warning
is logged.
"""

from __future__ import annotations

import sqlite3
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from ipaddress import IPv6Address, IPv6Network, ip_address
from math import ceil

from agentzaaheen.core.llm_gateway.model_map import Price, Usage, cost_micro_usd
from desk.config import MICRO, Settings
from desk.log import note
from desk.store import Store, Tx

LIMIT_DESK = "limit.desk"
LIMIT_DAY = "limit.day"
LIMIT_TOTAL = "limit.total"  # the month's cap; the code keeps its first name
LIMIT_UNAVAILABLE = "limit.unavailable"
OWN_SERVER = "own server"  # the note on a call that cost no API money
_SPENT = "SELECT COALESCE(SUM(COALESCE(settled_micro, reserved_micro)), 0) FROM spend"
WARN_AT = (50, 80)  # percent of the day's and the month's cap
_OVERHEAD_TOKENS = 1_000  # what the API adds around the text (roles, separators), generously


class LimitError(Exception):
    """No call was made: a cap is reached, or the spend could not be checked. ``code`` is safe to show."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def worst_case_micro(price: Price | None, text_bytes: int, max_tokens: int) -> int:
    """The most one call can cost, in millionths of a USD.

    A token is at least one byte, so the bytes sent are more than the tokens can be; all of them are
    counted at the dearest input price (a cache write).
    """
    if price is None:
        raise LimitError(LIMIT_UNAVAILABLE)
    usage = Usage(0, max_tokens, cache_write_1h_tokens=text_bytes + _OVERHEAD_TOKENS)
    return cost_micro_usd(price, usage)


@dataclass(frozen=True)
class DeskUsage:
    """What one desk used: calls made, and money spent or reserved."""

    calls: int
    micro: int


class Budget:
    """Reserve before a call, settle after it."""

    def __init__(self, store: Store, settings: Settings, clock: Callable[[], datetime]) -> None:
        self._store = store
        self._clock = clock
        self._calls = settings.desk_calls
        self._desk, self._day, self._month = (
            int(usd * MICRO) for usd in (settings.desk_usd, settings.day_usd, settings.month_usd)
        )

    def reserve(self, desk_id: str, micro: int, *, own_server: bool = False) -> int:
        """Set ``micro`` aside for one call; its id for :meth:`settle`. Raises :class:`LimitError`.

        Only a call to the own server may cost nothing; it still counts as a call.
        """
        if (micro <= 0) != own_server:
            raise LimitError(LIMIT_UNAVAILABLE)
        day = self._today()
        try:
            with self._store.tx() as tx:
                self._check(tx, desk_id, day, micro, own_server=own_server)
                tx.run(
                    "INSERT INTO spend (desk_id, day, reserved_micro, note) VALUES (?, ?, ?, ?)",
                    desk_id,
                    day,
                    micro,
                    OWN_SERVER if own_server else "",
                )
                reservation = tx.number("SELECT last_insert_rowid()")
                passed = self._newly_passed(tx, day)
        except sqlite3.Error:
            raise LimitError(LIMIT_UNAVAILABLE) from None
        for period, percent in passed:
            note("spend_passed", period=period, percent=percent)
        return reservation

    def _newly_passed(self, tx: Tx, day: str) -> list[tuple[str, int]]:
        """The shares of a cap passed for the first time, each remembered so it is told once."""
        passed = []
        for period, cap in ((day, self._day), (day[:7], self._month)):
            spent = _spent_in(tx, period)
            for percent in WARN_AT:
                if spent * 100 >= cap * percent and tx.run(
                    "INSERT OR IGNORE INTO spend_warned (period, percent) VALUES (?, ?)", period, percent
                ):
                    passed.append((period, percent))
        return passed

    def settle(self, reservation: int, micro: int) -> None:
        """Replace a reservation by the call's real cost. If that fails, the reservation stays spent."""
        try:
            with self._store.tx() as tx:
                tx.run(
                    "UPDATE spend SET settled_micro = ? WHERE id = ? AND settled_micro IS NULL",
                    micro,
                    reservation,
                )
        except sqlite3.Error:
            raise LimitError(LIMIT_UNAVAILABLE) from None

    def check(self, desk_id: str, micro: int, *, own_server: bool = False) -> None:
        """Raise if a call of ``micro`` could not be made now (so a run is refused before it starts)."""
        try:
            with self._store.tx() as tx:
                self._check(tx, desk_id, self._today(), micro, own_server=own_server)
        except sqlite3.Error:
            raise LimitError(LIMIT_UNAVAILABLE) from None

    def _check(self, tx: Tx, desk_id: str, day: str, micro: int, *, own_server: bool) -> None:
        used = usage_of(tx, desk_id)
        if used.calls >= self._calls:
            raise LimitError(LIMIT_DESK)
        if own_server:  # no API money, so no money cap to pass
            return
        if _spent_in(tx, day[:7]) + micro > self._month:
            raise LimitError(LIMIT_TOTAL)
        if _spent_in(tx, day) + micro > self._day:
            raise LimitError(LIMIT_DAY)
        if used.micro + micro > self._desk:
            raise LimitError(LIMIT_DESK)

    def _today(self) -> str:
        return self._clock().astimezone(UTC).date().isoformat()


def _spent_in(tx: Tx, period: str) -> int:
    """Spent or reserved in a day (``2026-12-24``) or a month (``2026-12``)."""
    return tx.number(f"{_SPENT} WHERE substr(day, 1, ?) = ?", len(period), period)


def usage_of(tx: Tx, desk_id: str) -> DeskUsage:
    """What one desk has used so far."""
    return DeskUsage(
        tx.number("SELECT COUNT(*) FROM spend WHERE desk_id = ?", desk_id),
        tx.number(f"{_SPENT} WHERE desk_id = ?", desk_id),
    )


def total_micro(store: Store) -> int:
    """Everything spent or reserved so far, by every desk."""
    with store.tx() as tx:
        return tx.number(_SPENT)


def visitor(address: str) -> str:
    """The key a visitor is counted under: the address, or an IPv6 address's /64 (one home or office)."""
    try:
        found = ip_address(address.strip())
    except ValueError:
        return "unknown"
    if isinstance(found, IPv6Address):
        if found.ipv4_mapped is not None:
            return str(found.ipv4_mapped)
        return str(IPv6Network((found, 64), strict=False))
    return str(found)


class Counter:
    """How many times each visitor did something in the last ``seconds`` (in memory, bounded)."""

    MAX_VISITORS = 20_000

    def __init__(self, most: int, seconds: float, monotonic: Callable[[], float]) -> None:
        self._most, self._seconds, self._now = most, seconds, monotonic
        self._seen: dict[str, deque[float]] = {}

    def wait(self, who: str) -> int:
        """Whole seconds until ``who`` may try again; 0 when they may now."""
        times = self._recent(who)
        if len(times) < self._most:
            return 0
        return max(1, ceil(times[0] + self._seconds - self._now()))

    def add(self, who: str) -> None:
        """Count one for ``who``."""
        times = self._recent(who)
        times.append(self._now())
        self._seen[who] = times
        if len(self._seen) > self.MAX_VISITORS:
            for key in [k for k in self._seen if not self._recent(k)] or [next(iter(self._seen))]:
                del self._seen[key]

    def _recent(self, who: str) -> deque[float]:
        times = self._seen.get(who, deque())
        while times and times[0] <= self._now() - self._seconds:
            times.popleft()
        return times
