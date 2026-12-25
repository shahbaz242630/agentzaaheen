"""The limits: money and calls to Claude, wrong sign-ins, requests per visitor's address.

**Money fails closed.** The key has no limit of its own, so this is the only guard:

- before a call its worst case is reserved in one transaction that also checks the
  desk's, the day's and the month's caps (UTC), so simultaneous calls cannot pass one;
- a call with usable token counts settles at its real cost; any other ending (a
  timeout, a cut line, a bad reply, a crash, a restart) keeps the full reservation;
- a spend table that cannot be read or written, or a missing price, means no call.

Two parts of the day and the month are kept apart (:class:`Budget`): no address may use more
than its share, and what is kept for the organisers cannot be used up by anybody else.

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
LIMIT_VISITOR = "limit.visitor"  # this address had its share of the day
LIMIT_TOTAL = "limit.total"  # the month's cap; the code keeps its first name
LIMIT_UNAVAILABLE = "limit.unavailable"
OWN_SERVER = "own server"  # the note on a call that cost no API money
_SPENT = "SELECT COALESCE(SUM(COALESCE(settled_micro, reserved_micro)), 0) FROM spend"
GUEST, ORGANISER = "guest", "organiser"  # the first login in the file, and the second
WARN_AT = (50, 80)  # percent of the day's and the month's cap
SPARE_UNTIL = 80  # percent of a desk's calls and money that the Board may still see used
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

    def __init__(
        self, store: Store, settings: Settings, clock: Callable[[], datetime], *, organisers: bool = False
    ) -> None:
        self._store = store
        self._clock = clock
        kept = (settings.organiser_day_usd, settings.organiser_month_usd) if organisers else (0.0, 0.0)
        self._kept_day, self._kept_month = (int(usd * MICRO) for usd in kept)
        if organisers and not (kept[0] < settings.day_usd and kept[1] < settings.month_usd):
            raise ValueError("what is kept for the organisers must be less than the whole day and month")
        self._visitor = int(settings.visitor_usd * MICRO)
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
                who = who_of(tx, desk_id)
                self._check(tx, desk_id, who, day, micro, own_server=own_server)
                tx.run(
                    "INSERT INTO spend (desk_id, day, reserved_micro, note, visitor, role) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    desk_id, day, micro, OWN_SERVER if own_server else "", who.visitor, who.role,
                )  # fmt: skip
                reservation = tx.number("SELECT last_insert_rowid()")
                passed = self._newly_passed(tx, day)
        except sqlite3.Error:
            raise LimitError(LIMIT_UNAVAILABLE) from None
        for period, percent in passed:
            note("spend_passed", period=period, percent=percent)
        return reservation

    def _newly_passed(self, tx: Tx, day: str) -> list[tuple[str, int]]:
        """The shares of a cap passed for the first time, each remembered so it is told once.

        Where something is kept for the organisers, the visitors' own part is watched as well.
        """
        watched = [(day, self._day, _spent_in(tx, day)), (day[:7], self._month, _spent_in(tx, day[:7]))]
        if self._kept_day or self._kept_month:
            for period, cap in ((day, self._day - self._kept_day), (day[:7], self._month - self._kept_month)):
                watched.append((f"{period} visitors", cap, _spent_in(tx, period, GUEST)))
        return [
            (period, percent)
            for period, cap, spent in watched
            for percent in WARN_AT
            if spent * 100 >= cap * percent
            and tx.run("INSERT OR IGNORE INTO spend_warned (period, percent) VALUES (?, ?)", period, percent)
        ]

    def who(self, desk_id: str) -> Who:
        """Whose desk this is, so that calls can take turns."""
        try:
            with self._store.tx() as tx:
                return who_of(tx, desk_id)
        except sqlite3.Error:
            raise LimitError(LIMIT_UNAVAILABLE) from None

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
                who = who_of(tx, desk_id)
                self._check(tx, desk_id, who, self._today(), micro, own_server=own_server)
        except sqlite3.Error:
            raise LimitError(LIMIT_UNAVAILABLE) from None

    def spare(self, desk_id: str) -> bool:
        """Whether this desk may spend on a second look: the last fifth of its limits is for the work."""
        try:
            with self._store.tx() as tx:
                used = usage_of(tx, desk_id)
        except sqlite3.Error:
            return False
        return used.calls * 100 < self._calls * SPARE_UNTIL and used.micro * 100 < self._desk * SPARE_UNTIL

    def _check(  # noqa: PLR0913  # what a call is, each named
        self, tx: Tx, desk_id: str, who: Who, day: str, micro: int, *, own_server: bool
    ) -> None:
        used = usage_of(tx, desk_id)
        if used.calls >= self._calls:
            raise LimitError(LIMIT_DESK)
        if own_server:  # no API money, so no money cap to pass
            return
        if self._over(tx, who, day[:7], self._month, self._kept_month, micro):
            raise LimitError(LIMIT_TOTAL)
        if self._over(tx, who, day, self._day, self._kept_day, micro):
            raise LimitError(LIMIT_DAY)
        if who.role == GUEST and who.visitor and _spent_by(tx, who.visitor, day) + micro > self._visitor:
            raise LimitError(LIMIT_VISITOR)
        if used.micro + micro > self._desk:
            raise LimitError(LIMIT_DESK)

    @staticmethod
    def _over(  # noqa: PLR0913, PLR0917  # one cap, each part named
        tx: Tx, who: Who, period: str, cap: int, kept: int, micro: int
    ) -> bool:
        """Whether a call would pass a cap. For visitors, what is still kept for the organisers is off it."""
        if who.role == GUEST:
            cap -= max(0, kept - _spent_in(tx, period, ORGANISER))
        return _spent_in(tx, period) + micro > cap

    def _today(self) -> str:
        return self._clock().astimezone(UTC).date().isoformat()


@dataclass(frozen=True)
class Who:
    """Whose desk it is: the visitor's address as it is kept, and which login they used."""

    visitor: str = ""
    role: str = GUEST


def who_of(tx: Tx, desk_id: str) -> Who:
    """Whose desk this is."""
    row = tx.one("SELECT visitor, role FROM desks WHERE id = ?", desk_id)
    return Who() if row is None else Who(row["visitor"], row["role"])


def _spent_in(tx: Tx, period: str, role: str | None = None) -> int:
    """Spent or reserved in a day (``2026-12-24``) or a month (``2026-12``), by everybody or by one role."""
    spent = f"{_SPENT} WHERE substr(day, 1, ?) = ?"
    if role is None:
        return tx.number(spent, len(period), period)
    return tx.number(f"{spent} AND role = ?", len(period), period, role)


def _spent_by(tx: Tx, who: str, day: str) -> int:
    """Spent or reserved on a day by one address."""
    return tx.number(f"{_SPENT} WHERE visitor = ? AND day = ? AND role = ?", who, day, GUEST)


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
    """The key a visitor is counted under: the address, or an IPv6 address's /56 (one home or office)."""
    try:
        found = ip_address(address.strip())
    except ValueError:
        return "unknown"
    if isinstance(found, IPv6Address):
        if found.ipv4_mapped is not None:
            return str(found.ipv4_mapped)
        return str(IPv6Network((found, 56), strict=False))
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
