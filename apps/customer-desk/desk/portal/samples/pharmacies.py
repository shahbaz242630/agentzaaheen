"""Palm Grove Pharmacies: a made-up group with six branches and 120 staff."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from desk.portal.samples.shapes import ago, card, count, entry, metric, money, percent
from desk.portal.samples.shapes import project as _project

ID = "palm-grove"


def project(now: datetime) -> dict[str, Any]:
    """Its line."""
    del now
    return _project(ID, "Palm Grove Pharmacies", "Pharmacy group, 6 branches, 120 staff", "warn")


def cards(now: datetime) -> list[dict[str, Any]]:
    """Its Overview."""
    return [
        card(now, "revenue", "Sales", "Stripe", [
            metric("Online sales this week", money(4_862_000)),
            metric("Orders", count(412)),
            metric("Failed payments", count(3), "Last 7 days"),
        ]),
        card(now, "uptime", "Uptime", "Uptime checker", [
            metric("Uptime (30 days)", percent(9_991)),
            metric("Incidents", count(1), "6 minutes, 4 days ago"),
        ], entry("The booking page answers in 0.4 s.", "ok", ago(now, minutes=2))),
        card(now, "website", "Website", "Website check", [
            metric("Pages read", count(64)),
            metric("Need a look", count(2)),
        ], entry("The Ramadan opening hours page still shows last year's times.", "warn", ago(now, hours=2))),
    ]  # fmt: skip
