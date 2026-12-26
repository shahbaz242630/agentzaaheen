"""What the set-up connected, as the pages show it: every one of them a sample, and named so.

Communication and Content are what the agents really work with here, so their numbers are on the cards of the
work. Monitoring, Code and Payments have made-up numbers, on cards marked as samples.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from desk import setup
from desk.abilities import PILLARS
from desk.portal.samples.shapes import card, count, entry, metric, money, percent
from desk.store import Tx

type Json = dict[str, Any]

_CONNECTOR = {"health_checks": "healthchecks"}  # the option's own name on Customize, where it is another
_NO_CONNECTOR = "website"  # the made-up website is part of the demo, not a service on Customize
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


def uses(tx: Tx, desk_id: str) -> list[Json]:
    """The services on Customize and Tech stack (a ``uses`` list as in ``data/customize.json``)."""
    found: list[Json] = []
    for pillar, option in setup.pillars_of(tx, desk_id).items():
        if option == _NO_CONNECTOR:
            continue
        use: Json = {"connector": _CONNECTOR.get(option, option), "settings": _SETTINGS.get(option, {})}
        if pillar == "communication":
            read = tx.number("SELECT COUNT(*) FROM emails WHERE desk_id = ? AND level IS NOT NULL", desk_id)
            use |= {"address": _ADDRESS, "read": read, "classes": None}
        found.append(use)
    return found
