"""What a backend's change says on the phone and in the morning briefing (ADR-031's rules, 30 Dec 2026).

:func:`~agentzaaheen.core.sdk.backend_watch.advance` decides what is a change; this only words it. Every word
comes from here: the project's display name, the vendor's name and its owner's step (ours, from its
connector), and times. Never a vendor's message, a service's text, a project ref or an address.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from agentzaaheen.core.notify.uptime import BACKEND, Alert
from agentzaaheen.core.sdk.backend_watch import BackendChange, BackendVendor, Mark, Stand

STAND_WORDS = {
    Stand.FINE: "is healthy again",
    Stand.PAUSED: "is paused",
    Stand.UNHEALTHY: "is unhealthy",
    Stand.FAILED: "failed to start or pause",
    Stand.REMOVED: "has been removed",
    Stand.UNKNOWN: "is in an unknown state",
    Stand.UNREAD: "cannot be read",
}
_WAS_WORDS = {
    Stand.PAUSED: "was paused",
    Stand.UNHEALTHY: "was unhealthy",
    Stand.FAILED: "had failed to start or pause",
    Stand.REMOVED: "had been removed",
    Stand.UNKNOWN: "was in an unknown state",
    Stand.UNREAD: "could not be read",
}
_TITLE = "Agent Zaaheen: "
_END = "Details on the dashboard."


@dataclass(frozen=True)
class BackendNews:
    """One thing to tell about one project's backend. ``missed``: a trouble that ended before it was told."""

    project: str
    name: str
    vendor: BackendVendor
    change: BackendChange
    missed: bool = False

    @property
    def what(self) -> str:
        """What happened, in words that follow the project's name and "backend"."""
        now = STAND_WORDS[self.change.stand]
        if self.missed and self.change.was is not None:
            return f"{_WAS_WORDS[self.change.was]} and {now}"
        return now

    @property
    def when(self) -> str:
        """Whose word it is and what the reads show of when."""
        change = self.change
        if change.stand is Stand.FINE:
            first = f"trouble first seen {_when(change.bad_at)}, " if change.bad_at is not None else ""
            return f"{self.vendor.name}: {first}healthy again {_when(change.at)}."
        unknown = " How it stands is unknown." if change.stand in {Stand.UNREAD, Stand.UNKNOWN} else ""
        return f"{self.vendor.name}: {_seen(change.fine_at, change.bad_at)}.{unknown}"


def _when(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%d %b %H:%M UTC")


def _seen(fine_at: datetime | None, bad_at: datetime | None) -> str:
    first = "" if bad_at is None else f"first seen {_when(bad_at)}"
    if fine_at is None:
        return f"{first}, already so at the first look" if first else "already so at the first look"
    return f"last fine {_when(fine_at)}, {first}" if first else f"last fine {_when(fine_at)}"


def _resume(news: Sequence[BackendNews]) -> list[str]:
    """How the owner starts a paused backend again: once for each vendor with one."""
    vendors = {n.vendor.id: n.vendor for n in news if n.change.stand is Stand.PAUSED}
    return [f"To start it again, {vendor.resume}." for vendor in vendors.values()]


def _priority(news: Sequence[BackendNews]) -> str:
    return "default" if all(n.change.stand is Stand.FINE for n in news) else "high"


def backend_alert(news: BackendNews) -> Alert:
    """The phone alert for one project's news (the timeline keeps its words too)."""
    return Alert(
        news.project,
        news.change.stand is not Stand.FINE,
        f"{_TITLE}{news.name}'s backend {news.what}",
        # The body names the project too: a long name may be shortened in the title.
        " ".join((f"{news.name}'s backend {news.what}. {news.when}", *_resume([news]), _END)),
        _priority([news]),
        kind=BACKEND,
        state=news.change.stand.value,
        was=None if news.change.was is None else news.change.was.value,
    )


def backends_message(news: Sequence[BackendNews]) -> tuple[str, tuple[str, ...], str]:
    """One message for several projects that changed together: a title, a line for each, a priority."""
    lines = [f"{n.name}: its backend {n.what}. {n.when}" for n in news]
    return f"{_TITLE}{len(news)} backends changed", (*lines, *_resume(news), _END), _priority(news)


def backend_line(name: str, vendor: BackendVendor, mark: Mark, *, untold: bool = False) -> str:
    """The briefing's line for a change since the last one. ``untold``: the phone could not be told of it."""
    said = f"{name}: its {vendor.name} backend {STAND_WORDS[mark.stand or Stand.UNREAD]}"
    phone = " The phone alert about it has not gone out." if untold else ""
    if mark.stand is Stand.FINE:
        return f"{said}.{phone}"
    todo = f" To start it again, {vendor.resume}." if mark.stand is Stand.PAUSED else ""
    return f"{said} ({_seen(mark.fine_at, mark.bad_at)}).{todo}{phone}"
