"""The made-up businesses. Each is a module with the same few functions; times are always relative to now."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from desk.portal.samples import ledger, pharmacies, trailmate

type Json = dict[str, Any]

LIVE = "desert-rose"  # the one the demo's real agent works for; ``portal.live`` answers for it


class Sample(Protocol):
    """What a sample business tells."""

    ID: str

    def project(self, now: datetime) -> Json:
        """Its line in the menu and on Home (``ProjectSummary``)."""
        ...

    def cards(self, now: datetime) -> list[Json]:
        """Its Overview cards (``Card``)."""
        ...


SAMPLES: dict[str, Any] = {module.ID: module for module in (pharmacies, trailmate, ledger)}
