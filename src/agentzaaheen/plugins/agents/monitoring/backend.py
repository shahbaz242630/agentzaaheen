"""Monitoring's backend check: a hosted backend that paused, broke or could not be read (30 Dec 2026).

Code only, no model. :func:`~agentzaaheen.core.sdk.backend_watch.advance` decides what is a change; this
words it once as a finding: what happened, since when as far as the reads show (never an exact time we do
not have), what it affects only as far as there is evidence, and what the owner can do. We hold read
access only, so nothing here can start a backend again.
"""

from __future__ import annotations

from datetime import datetime

from agentzaaheen.core.sdk import Evidence, FindingKind, Severity, UptimeReport, explain
from agentzaaheen.core.sdk.backend_watch import (
    BackendChange,
    BackendLook,
    BackendVendor,
    Mark,
    Stand,
    advance,
)
from agentzaaheen.plugins.agents.monitoring.uptime import FRESH, Note, Watched, at

_MAX_NAME = 60
_TITLES = {
    Stand.PAUSED: "is paused",
    Stand.UNHEALTHY: "is unhealthy",
    Stand.FAILED: "failed to start, restore or pause",
    Stand.REMOVED: "has been removed",
    Stand.UNKNOWN: "is in a state we do not know",
    Stand.UNREAD: "could not be read",
}


def bookmark_of(vendor: BackendVendor) -> str:
    """The bookmark one vendor's backend is kept under."""
    return f"backend.{vendor.id}"


def watch_backend(  # noqa: PLR0913  # which project, whose backend, its read, its addresses, the time, the mark
    project: str,
    name: str,
    vendor: BackendVendor,
    look: BackendLook,
    *,
    uptime: UptimeReport | None,
    now: datetime,
    seen: str | None,
) -> Watched:
    """How ``project``'s backend stands now against ``seen`` (its bookmark); a note only on a change."""
    mark, change = advance(look, Mark.read(seen), now)
    note = (
        None if change is None else _note(name[:_MAX_NAME], project, vendor, change, uptime=uptime, now=now)
    )
    return Watched(note, mark.text())


def _note(  # noqa: PLR0913  # the project's two names, the vendor, the change, its addresses, the time
    shown: str,
    project: str,
    vendor: BackendVendor,
    change: BackendChange,
    *,
    uptime: UptimeReport | None,
    now: datetime,
) -> Note:
    evidence = (Evidence(metric_id=f"backend.{project}.{vendor.id}"),)
    if change.stand is Stand.FINE:
        was = _TITLES.get(change.was or Stand.UNREAD, "was in trouble")
        body = f"{vendor.name} said it is healthy at {at(change.at)}. Before that it {_past(was)}"
        body += f", first seen {at(change.bad_at)}." if change.bad_at is not None else "."
        return Note(
            FindingKind.INFO,
            Severity.P3,
            f"{shown}: the {vendor.name} backend is healthy again",
            body,
            evidence,
        )
    unsure = change.stand in {Stand.UNREAD, Stand.UNKNOWN}
    return Note(
        FindingKind.RISK if unsure else FindingKind.INCIDENT,
        Severity.P2,
        f"{shown}: the {vendor.name} backend {_TITLES[change.stand]}",
        "\n".join(
            (
                f"What happened: {_happened(vendor, change)}",
                f"Since when: {_since(change)}",
                f"What it affects: {_affects(change, uptime, now)}",
                f"What to do: {_to_do(vendor, change)}",
            )
        ),
        evidence,
    )


def _past(was: str) -> str:
    return was.replace("is ", "was ", 1).replace("has been", "had been", 1).replace("do not", "did not", 1)


def _happened(vendor: BackendVendor, change: BackendChange) -> str:
    if change.stand is Stand.UNREAD:
        why = f" {explain(change.code, vendor=vendor.name).what}" if change.code else ""
        return f"{vendor.name} could not be read, more than once in a row.{why} How it stands is unknown."
    if change.services:
        return f"{vendor.name} says these services are unhealthy: {', '.join(change.services)}."
    return f"{vendor.name} says the project {_TITLES[change.stand]}."


def _since(change: BackendChange) -> str:
    first = change.bad_at or change.at
    if change.was not in {None, Stand.FINE}:  # one trouble turned into another
        before = _past(_TITLES[change.was or Stand.UNREAD])
        return f"first read so at {at(first)}; before that it {before}. The exact time is not known."
    if change.fine_at is None:
        return (
            f"not known. It was already so at the first look, {at(first)}; "
            "no earlier read that was fine is kept."
        )
    return (
        f"the last read that was fine is from {at(change.fine_at)} and the first that was not from "
        f"{at(first)}; it happened between the two, the exact time is not known."
    )


def _affects(change: BackendChange, uptime: UptimeReport | None, now: datetime) -> str:
    if change.stand is Stand.PAUSED:
        said = "a paused backend's database and services do not answer, so what uses them cannot work."
    else:
        said = "this read does not show which parts of the product feel it."
    if uptime is None or now - uptime.fetched_at > FRESH:
        return f"{said} There is no fresh check of the project's own addresses to compare with."
    total, down = len(uptime.sites), len(uptime.sites) - uptime.up
    return (
        f"{said} Of the project's {total} watched addresses, {down} did not answer as they should "
        f"at {at(uptime.fetched_at)}."
    )


def _to_do(vendor: BackendVendor, change: BackendChange) -> str:
    if change.stand is Stand.PAUSED:
        return (
            f"if you paused it on purpose, nothing. To start it again, {vendor.resume}. We can only read it, "
            "so only its owner can."
        )
    if change.stand is Stand.UNREAD:
        fix = explain(change.code, vendor=vendor.name).fix if change.code else "Check the dashboard's log."
        return f"{fix} Until it is read again, do not count it as paused or as fine."
    if change.stand is Stand.REMOVED:
        return f"if you did not remove it, open your {vendor.name} account now and ask its support."
    return f"open the project in the {vendor.name} dashboard and look at its health and its messages."
