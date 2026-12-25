"""Small builders for the dashboard's shapes, so the samples read like plain facts."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

type Json = dict[str, Any]


def ago(now: datetime, **delta: float) -> str:
    """A time before ``now``."""
    return (now - timedelta(**delta)).isoformat()


def money(minor: int, currency: str = "AED") -> Json:
    """An amount in fils or cents."""
    return {"kind": "money", "minor": minor, "currency": currency}


def count(value: int) -> Json:
    """A whole number."""
    return {"kind": "count", "value": value}


def percent(basis_points: int) -> Json:
    """A share: 9995 is 99.95%."""
    return {"kind": "percent", "basis_points": basis_points}


def metric(label: str, value: Json, detail: str | None = None) -> Json:
    """One number on a card."""
    return {"label": label, "value": value, "detail": detail}


def entry(text: str, tone: str = "info", at: str | None = None) -> Json:
    """One line on a card. ``tone``: ok, info, warn or alert."""
    return {"text": text, "tone": tone, "at": at}


def card(  # noqa: PLR0913  # one field each
    now: datetime,
    card_id: str,
    title: str,
    source: str,
    metrics: list[Json],
    *entries: Json,
    minutes: float = 4,
) -> Json:
    """One Overview card, marked as sample."""
    return {
        "id": card_id, "title": title, "source": source, "freshness": "fresh",
        "last_success_at": ago(now, minutes=minutes), "sample": True, "connected": True,
        "metrics": metrics, "entries": list(entries),
    }  # fmt: skip


def project(project_id: str, name: str, summary: str, health: str, escalations: int = 0) -> Json:
    """A business's line. Always sample, never live: the page's badge says so."""
    return {
        "id": project_id, "name": name, "summary": summary, "health": health,
        "escalations": escalations, "sample": True, "live": False,
    }  # fmt: skip
