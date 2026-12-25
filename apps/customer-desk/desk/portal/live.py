"""The live business, Desert Rose Trading: the dashboard's calls answered from the demo's real agent."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import FastAPI

from desk.portal.samples import LIVE
from desk.portal.samples.shapes import card, count, metric
from desk.portal.samples.shapes import project as _project
from desk.store import Tx


def project(tx: Tx, desk_id: str, now: datetime) -> dict[str, Any]:
    """Its line in the menu."""
    del tx, desk_id, now
    return _project(LIVE, "Desert Rose Trading", "Homeware trader, 5 people", "warn")


def cards(tx: Tx, desk_id: str, now: datetime) -> list[dict[str, Any]]:
    """Its Overview."""
    emails = tx.number("SELECT COUNT(*) FROM emails WHERE desk_id = ? AND state = 'new'", desk_id)
    return [card(now, "inbox", "Customers", "Mailbox", [metric("New emails", count(emails))])]


def register(app: FastAPI) -> None:
    """The routes only the live business has."""
    del app
