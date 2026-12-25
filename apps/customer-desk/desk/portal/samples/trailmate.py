"""Trailmate: a made-up hiking app, built by one person."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from desk.portal.samples.shapes import ago, card, count, entry, metric, money, percent
from desk.portal.samples.shapes import project as _project

ID = "trailmate"


def project(now: datetime) -> dict[str, Any]:
    """Its line."""
    del now
    return _project(ID, "Trailmate", "Hiking app, run by one person", "ok")


def cards(now: datetime) -> list[dict[str, Any]]:
    """Its Overview."""
    return [
        card(now, "revenue", "Revenue", "RevenueCat", [
            metric("MRR", money(314_000, "USD")),
            metric("Active subscribers", count(628)),
            metric("Trials", count(41)),
        ]),
        card(now, "github", "Code", "GitHub", [
            metric("Open issues", count(9)),
            metric("Open pull requests", count(2)),
            metric("Failing workflows", count(0)),
        ], entry("Newest build on main passed.", "ok", ago(now, hours=3))),
        card(now, "uptime", "Uptime", "Uptime checker", [metric("Uptime (30 days)", percent(9_998))]),
        card(now, "supabase", "Backend", "Supabase", [
            metric("Services healthy", count(5)),
            metric("API requests (24h)", count(184_220)),
        ]),
    ]  # fmt: skip
