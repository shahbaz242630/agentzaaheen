"""One project's fact sheet, put together from what was gathered (31 Dec 2026).

Pure code: no model, no network, no database. ``tools.dashboard_fact_sheets`` gathers, this makes the
sheet, and :mod:`~agentzaaheen.core.sdk.fact_view` shows each role its part of it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime

from agentzaaheen.core.api.fact_sections import health_facts, number_facts, open_facts
from agentzaaheen.core.api.fact_standing import OURS, Link, Service, connected_facts, standings
from agentzaaheen.core.api.views import Card
from agentzaaheen.core.sdk.code_review import OpenPulls
from agentzaaheen.core.sdk.fact_sheet import MAX_FACTS, Fact, FactSheet, FactState, Section, SheetReason
from agentzaaheen.core.store import SummaryRow


@dataclass(frozen=True)
class Gathered:
    """What was found out about one project. ``None`` always means: it could not be read.

    ``changes`` are made already (:mod:`~agentzaaheen.core.api.fact_changes`). ``pulls``: the open pull
    requests, a reason code when they could not be read, or ``None`` when no code is connected.
    """

    project: str
    day: date
    now: datetime
    cards: Sequence[Card] | None
    services: Sequence[Service]
    links: Mapping[str, Link] | None
    changes: Sequence[Fact]
    pulls: OpenPulls | str | None
    earlier: Sequence[SummaryRow] | None
    waiting: Mapping[str, int | None] = field(default_factory=dict)


def make_sheet(found: Gathered, holds_customer: Callable[[str], bool]) -> FactSheet:
    """The sheet: what changed, health, numbers, what is connected and open work, in that order."""
    cards = () if found.cards is None else tuple(found.cards)
    # With no cards to look at, nothing may be called "not connected": the connections were not enough.
    links = found.links if found.cards is not None else None
    stand = standings(found.services, links, cards, found.now)
    facts = (
        *found.changes,
        *health_facts(cards, stand, found.now, holds_customer),
        *number_facts(cards, stand, found.earlier, found.day, found.now, holds_customer),
        *connected_facts(stand, cards, found.now),
        *open_facts(found.pulls, found.waiting, found.now, holds_customer),
    )
    return FactSheet(project=found.project, day=found.day, made_at=found.now, facts=_fitting(facts))


def _fitting(facts: Sequence[Fact]) -> tuple[Fact, ...]:
    """At most :data:`MAX_FACTS`: the least important go first, and how many went is a fact too."""
    if len(facts) <= MAX_FACTS:
        return tuple(facts)
    keep = {f.id for f in sorted(facts, key=lambda f: f.weight)[: MAX_FACTS - 1]}
    cut = Fact(
        id="open.cut",
        section=Section.OPEN,
        state=FactState.UNKNOWN,
        says=f"{len(facts) - len(keep)} facts are not on this sheet: there were too many.",
        source=OURS,
        reason=SheetReason.TOO_MANY,
        weight=0,
    )
    return (*(fact for fact in facts if fact.id in keep), cut)


__all__ = ["Gathered", "make_sheet"]
