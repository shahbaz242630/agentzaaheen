"""The made-up businesses. Each is a page of content; ``story`` and ``views`` turn it into the dashboard.

``SAMPLES[slug].project(now)`` and ``.cards(now)`` tell the untouched sample; a visitor's own version of it
is ``story_of(tx, desk_id, slug, now)``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from desk.portal.samples import ledger, pharmacies, trailmate, views
from desk.portal.samples.marks import read
from desk.portal.samples.parts import Business
from desk.portal.samples.story import Story
from desk.store import Tx

type Json = dict[str, Any]

LIVE = "desert-rose"  # the one the demo's real agent works for; ``portal.live`` answers for it


@dataclass(frozen=True)
class Sample:
    """One made-up business, as nobody changed it yet."""

    about: Business

    @property
    def ID(self) -> str:  # noqa: N802  # as the first samples had it
        """Its address."""
        return self.about.id

    def project(self, now: datetime) -> Json:
        """Its line in the menu and on Home (``ProjectSummary``)."""
        return views.summary(Story(self.about, now, now))

    def cards(self, now: datetime) -> list[Json]:
        """Its Overview cards (``Card``)."""
        return views.cards(Story(self.about, now, now))


SAMPLES: dict[str, Sample] = {
    module.BUSINESS.id: Sample(module.BUSINESS) for module in (pharmacies, trailmate, ledger)
}


def story_of(tx: Tx, desk_id: str, slug: str, now: datetime) -> Story:
    """A sample as this visitor sees it, with what they changed."""
    row = tx.one("SELECT created_at FROM desks WHERE id = ?", desk_id)
    opened = now if row is None else min(now, datetime.fromisoformat(row["created_at"]))
    return Story(SAMPLES[slug].about, opened, now, read(tx, desk_id, slug))
