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
from agentzaaheen.core.sdk.fact_sheet import (
    MAX_FACTS,
    Fact,
    FactSheet,
    FactState,
    Section,
    SheetReason,
    rank,
)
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
    names_listed: bool | None = True  # whether a list of our customers' names is set up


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
        *_names_fact(found.names_listed),
        *open_facts(found.pulls, found.waiting, found.now, holds_customer),
    )
    return FactSheet(project=found.project, day=found.day, made_at=found.now, facts=_fitting(facts))


def knows_less(new: FactSheet, old: FactSheet) -> bool:
    """Whether ``new`` only lost something ``old`` had: more is not known, and it brings no news.

    News is anything known now about what changed or how the project stands that ``old`` did not say. So a
    new problem always counts, however much else could not be read.
    """

    def lost(sheet: FactSheet) -> int:
        return sum(fact.state in {FactState.UNKNOWN, FactState.STALE} for fact in sheet.facts)

    def told(sheet: FactSheet) -> set[tuple[str, str]]:
        return {
            (fact.id, fact.says)
            for fact in sheet.facts
            if fact.state is FactState.KNOWN and fact.section in {Section.CHANGES, Section.HEALTH}
        }

    return lost(new) > lost(old) and told(new) <= told(old)


def _names_fact(listed: bool | None) -> tuple[Fact, ...]:
    """Why no one's words are on the sheet, when the list of customers' names cannot be checked."""
    if listed:
        return ()
    then = "so titles and names that people wrote are left out here"
    says = f"No list of customers' names is set up, {then}. The owner can set it up on the Customize page."
    if listed is None:
        says = f"The list of customers' names could not be read, {then}."
    return (
        Fact(
            id="connected.names",
            section=Section.CONNECTED,
            state=FactState.UNKNOWN if listed is None else FactState.NOT_SET_UP,
            says=says,
            source=OURS,
            reason="store.failed" if listed is None else None,
        ),
    )


def _fitting(facts: Sequence[Fact]) -> tuple[Fact, ...]:
    """At most :data:`MAX_FACTS`: the least important go first, and each section says how many went."""
    if len(facts) <= MAX_FACTS:
        return tuple(facts)
    keep = {f.id for f in sorted(facts, key=rank)[: MAX_FACTS - len(Section)]}
    fitting: list[Fact] = []
    for section in Section:
        mine = [fact for fact in facts if fact.section is section]
        kept = [fact for fact in mine if fact.id in keep]
        fitting += kept
        if len(kept) < len(mine):
            says = f"{len(mine) - len(kept)} more facts of this part did not fit on the sheet."
            fitting.append(
                Fact(id=f"{section.value}.cut", section=section, state=FactState.UNKNOWN, says=says,
                     source=OURS, reason=SheetReason.TOO_MANY, weight=0)
            )  # fmt: skip
    return tuple(fitting)


__all__ = ["Gathered", "knows_less", "make_sheet"]
