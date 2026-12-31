"""What a backend's change says on the phone and in the morning briefing (ADR-031's rules, 30 Dec 2026).

:func:`~agentzaaheen.core.sdk.backend_watch.advance` decides what is a change; this only words it. Every word
comes from here: the project's display name, the vendor's name and its owner's step (ours, from its
connector), and times. Never a vendor's message, a service's text, a project ref or an address.
"""

from __future__ import annotations

from datetime import UTC, datetime

from agentzaaheen.core.notify.uptime import Alert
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


def _when(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%d %b %H:%M UTC")


def _seen(fine_at: datetime | None, bad_at: datetime | None) -> str:
    first = "" if bad_at is None else f"first seen {_when(bad_at)}"
    if fine_at is None:
        return f"{first}, already so at the first look" if first else "already so at the first look"
    return f"last fine {_when(fine_at)}, {first}" if first else f"last fine {_when(fine_at)}"


def backend_alert(project: str, name: str, vendor: BackendVendor, change: BackendChange) -> Alert:
    """The one phone alert for ``change``."""
    title = f"Agent Zaaheen: {name}'s backend {STAND_WORDS[change.stand]}"
    if change.stand is Stand.FINE:
        return Alert(project, False, title, f"{vendor.name} at {_when(change.at)}.", "default")
    todo = f" To start it again, {vendor.resume}." if change.stand is Stand.PAUSED else ""
    unknown = " How it stands is unknown." if change.stand in {Stand.UNREAD, Stand.UNKNOWN} else ""
    message = (
        f"{vendor.name}: {_seen(change.fine_at, change.bad_at)}.{unknown}{todo} Details on the dashboard."
    )
    return Alert(project, True, title, message, "high")


def backend_line(name: str, vendor: BackendVendor, mark: Mark) -> str:
    """The briefing's line for a change since the last one."""
    said = f"{name}: its {vendor.name} backend {STAND_WORDS[mark.stand or Stand.UNREAD]}"
    if mark.stand is Stand.FINE:
        return f"{said}."
    todo = f" To start it again, {vendor.resume}." if mark.stand is Stand.PAUSED else ""
    return f"{said} ({_seen(mark.fine_at, mark.bad_at)}).{todo}"
