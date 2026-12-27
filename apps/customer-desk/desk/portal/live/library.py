"""The list behind "Connect more agents": who works in this demo, and who is on the way.

The four that work are the live business's own (``roles.WORKERS``); adding one is switching it on, as on its
card. The others are named with the label their part of the platform has in ``desk.abilities``, so this list
can never promise more than that table does. They cannot be added: they would
count in the team and do nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from desk.abilities import ABILITIES, AREAS, LABELS, PILLARS, Label
from desk.portal.live.roles import WORKERS

_AREAS = {area.id: area for area in AREAS}
_ABILITIES = {one.id: one for one in ABILITIES}
_PILLARS = {pillar.id: pillar.name for pillar in PILLARS}
ALL_AREAS = "All five areas"


@dataclass(frozen=True)
class Later:
    """An agent that does not work in this demo. ``like``: the area or ability whose label it has."""

    role: str
    title: str
    pillar: str | None
    like: str
    what: str | None = None  # without words of its own: those of the area

    @property
    def label(self) -> Label:
        """How far it is, from the table of the whole platform."""
        return (_AREAS.get(self.like) or _ABILITIES[self.like]).label


LATER: tuple[Later, ...] = (
    Later("code-reviewer", "Code Reviewer", "code", "code"),
    Later("monitoring", "Uptime and Maintenance", "monitoring", "uptime"),
    Later("revenue-tracker", "Revenue Tracker", "payments", "stripe",
          "Says how much comes in, how many subscribers pay and what changed since yesterday."),
    Later("cost-watcher", "Cost Watcher", "payments", "supabase",
          "Spots rising running costs early and says which service grows, and why."),
    Later("developer", "Developer", "code", "writing_code",
          "Turns a bug report into a proposed fix, which another agent reviews."),
    Later("social-media", "Social Media and Ads", "content", "social"),
    Later("tenders", "Tenders and Quotations", "communication", "tenders"),
    Later("live-pricing", "Live Pricing", "payments", "live_pricing"),
    Later("product-planning", "Product Planning", "communication", "product_planning"),
)  # fmt: skip
_WORKS_ON = {"customers": "communication", "website": "content", "marketing": "content"}


def _entry(role: str, title: str, what: str, pillar: str | None, label: Label) -> dict[str, str]:
    area = ALL_AREAS if pillar is None else _PILLARS[pillar]
    return {"role_id": role, "title": title, "what": what, "area": area, "label": label}


def shown() -> dict[str, Any]:
    """The list as the page gets it, the working ones first."""
    order = [label for label, _ in LABELS]
    working = [
        _entry(one.role, one.title, _AREAS[one.area].what, _WORKS_ON.get(one.area), "works_now")
        for one in WORKERS
    ]
    later = [
        _entry(one.role, one.title, one.what or _AREAS[one.like].what, one.pillar, one.label)
        for one in sorted(LATER, key=lambda one: order.index(one.label))
    ]
    return {"labels": [{"id": label, "name": name} for label, name in LABELS], "agents": [*working, *later]}
