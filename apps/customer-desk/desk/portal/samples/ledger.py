"""Clearwater Accounting: a made-up firm of 40 people."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from desk.portal.samples.shapes import ago, card, count, entry, metric, percent
from desk.portal.samples.shapes import project as _project

ID = "clearwater"


def project(now: datetime) -> dict[str, Any]:
    """Its line."""
    del now
    return _project(ID, "Clearwater Accounting", "Accounting firm, 40 people", "ok")


def cards(now: datetime) -> list[dict[str, Any]]:
    """Its Overview."""
    return [
        card(now, "analytics", "Website visits", "Analytics", [
            metric("Visits this week", count(1_904)),
            metric("Asked for a quote", count(23)),
        ]),
        card(now, "uptime", "Uptime", "Uptime checker", [metric("Uptime (30 days)", percent(10_000))]),
        card(now, "content", "Content", "Content agents", [
            metric("Articles published", count(6), "This month"),
            metric("Sent back by the Board", count(2), "This month"),
        ], entry("Corporate tax guide accepted by the Board.", "ok", ago(now, hours=5))),
    ]  # fmt: skip
