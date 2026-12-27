"""What the set-up connected, as the pages show it: every one of them a sample, and named so.

Communication and Content are what the agents really work with here, so their numbers are on the cards of the
work. Monitoring, Code and Payments have made-up numbers, on cards marked as samples.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from desk import setup
from desk.abilities import PILLARS
from desk.portal.samples.shapes import ago, card, count, entry, figures, metric, money, percent
from desk.store import Tx
from desk.words import SHOP_ZONE

type Json = dict[str, Any]

_CONNECTOR = {"health_checks": "healthchecks"}  # the option's own name on Customize, where it is another
# Not a service on Customize: the made-up website is part of the demo, and the others we do not have yet.
_NO_CONNECTOR = {"website"} | {one.id for pillar in PILLARS for one in pillar.options if one.soon}
_ADDRESS = "hello@desert-rose.example.com"
_SETTINGS: dict[str, Json] = {
    "uptime": {"urls": ["https://www.desert-rose.example.com"]},
    "github": {"repo": "sample-desert-rose/website"},
}
# Each option's made-up numbers, and one line.
_NUMBERS: dict[str, tuple[list[Json], str]] = {
    "uptime": (
        [metric("Pages that answer", count(6), "of 6"), metric("Uptime, 30 days", percent(9_997))],
        "Every page answers.",
    ),
    "health_checks": (
        [metric("Jobs on time", count(3), "of 3"), metric("Late this week", count(0))],
        "Every regular job reported.",
    ),
    "supabase": (
        [metric("Services healthy", count(4), "of 4"), metric("Disk used", percent(2_300))],
        "The database answers.",
    ),
    "aws": (
        [metric("Servers running", count(3), "of 3"), metric("Alarms open", count(0))],
        "Every server is running.",
    ),
    "azure": (
        [metric("Services healthy", count(5), "of 5"), metric("Alerts open", count(0))],
        "Every service is healthy.",
    ),
    "google_cloud": (
        [metric("Services healthy", count(4), "of 4"), metric("Alerts open", count(0))],
        "Every service is healthy.",
    ),
    "vercel": (
        [metric("Releases, 7 days", count(6)), metric("Failed releases", count(0))],
        "The newest release is live.",
    ),
    "github": (
        [
            metric("Builds passed, 7 days", count(12), "of 12"), metric("Open pull requests", count(1)),
            metric("Open issues", count(3)),
        ],
        "The last build passed.",
    ),
    "stripe": (
        [metric("Paid this week", money(286_500)), metric("Payments", count(19)), metric("Failed", count(0))],
        "No payment failed this week.",
    ),
    "paddle": (
        [metric("Paid this week", money(214_000)), metric("Payments", count(14)), metric("Failed", count(0))],
        "No payment failed this week.",
    ),
    "revenuecat": (
        [metric("Active subscribers", count(128)), metric("Trials", count(9))],
        "No subscription ended today.",
    ),
}  # fmt: skip


def names(tx: Tx, desk_id: str) -> dict[str, str]:
    """The connected pillars, each with its service as the pages name it, such as ``Gmail (sample)``."""
    chosen = setup.pillars_of(tx, desk_id)
    return {
        pillar.id: f"{one.name} (sample)"
        for pillar in PILLARS
        for one in pillar.options
        if chosen.get(pillar.id) == one.id
    }


def cards(tx: Tx, desk_id: str, now: datetime) -> list[Json]:
    """The Overview's sample cards."""
    chosen, called = setup.pillars_of(tx, desk_id), names(tx, desk_id)
    found = []
    for pillar in PILLARS:
        if chosen.get(pillar.id) in _NUMBERS:
            numbers, line = _NUMBERS[chosen[pillar.id]]
            made = card(now, pillar.id, pillar.name, called[pillar.id], numbers, entry(line, "ok"))
            found.append({**made, "sample": True})
    return found


def profile(tx: Tx, desk_id: str, now: datetime) -> Json:
    """What its made-up repository is built with; without the code pillar there is none."""
    found: Json = {
        "state": "no_repo", "repo": None, "branch": None, "languages": [], "providers": [],
        "changed_at": None, "checked_at": None, "reason": None,
    }  # fmt: skip
    if setup.pillars_of(tx, desk_id).get("code") != "github":
        return found
    return {
        **found, "state": "ready", "repo": _SETTINGS["github"]["repo"], "branch": "main",
        "languages": [
            {"name": name, "bytes": share * 12, "share_bp": share}
            for name, share in (("HTML", 6_100), ("CSS", 2_700), ("JavaScript", 1_200))
        ],
        "changed_at": ago(now, days=2), "checked_at": ago(now, minutes=4),
    }  # fmt: skip


def told(tx: Tx, desk_id: str) -> dict[str, str]:
    """The samples' numbers in words, by pillar, for the chat."""
    chosen, called = setup.pillars_of(tx, desk_id), names(tx, desk_id)
    return {
        pillar.id: f"{pillar.name}, {called[pillar.id]}, made-up numbers: "
        f"{figures(_NUMBERS[chosen[pillar.id]][0])}."
        for pillar in PILLARS
        if chosen.get(pillar.id) in _NUMBERS
    }


def payments(tx: Tx, desk_id: str) -> tuple[str, str] | None:
    """The id and the name of the payments service, when one is connected."""
    option = setup.pillars_of(tx, desk_id).get("payments")
    return None if option is None else (option, names(tx, desk_id)["payments"])


def _came_today(tx: Tx, desk_id: str, now: datetime) -> int:
    """How many emails came into the mailbox today, sorted or not."""
    rows = tx.all("SELECT received_at FROM emails WHERE desk_id = ?", desk_id)
    today = now.astimezone(SHOP_ZONE).date()
    return sum(
        datetime.fromisoformat(row["received_at"]).astimezone(SHOP_ZONE).date() == today for row in rows
    )


def uses(tx: Tx, desk_id: str, now: datetime) -> list[Json]:
    """The services on Customize and Tech stack (a ``uses`` list as in ``data/customize.json``)."""
    found: list[Json] = []
    for pillar, option in setup.pillars_of(tx, desk_id).items():
        if option in _NO_CONNECTOR:
            continue
        use: Json = {"connector": _CONNECTOR.get(option, option), "settings": _SETTINGS.get(option, {})}
        if pillar == "communication":
            use |= {"address": _ADDRESS, "read": _came_today(tx, desk_id, now), "classes": None}
        found.append(use)
    return found
