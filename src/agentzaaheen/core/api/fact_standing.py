"""How each outside service of a project stands: read, not read, stopped, not connected (31 Dec 2026).

Two things tell: the project's cards (what was read, and when) and its connections (which keys it
saved, and how their last read ended). **The connection wins**: a card stays usable for a while after the
last good read, so one whose connection fails or was stopped since is an old reading (:func:`outdated`).
A look at the connections that fails is ``unchecked``, never "not connected"; a service that is connected
and has not been read is ``waiting``, never fine.

No service is named here: which ones exist, what each is for (its ``area``) and which card it fills
come from the connectors' own manifests (:class:`Service`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from agentzaaheen.core.api.views import Card, NotKnown
from agentzaaheen.core.sdk import explain
from agentzaaheen.core.sdk.fact_sheet import Fact, FactState, Section, SheetReason

OURS = "Agent Zaaheen"  # the source of a fact about our own records
# read: a card with usable numbers. unread: connected, and its last read failed or is too old. waiting:
# connected, nothing read yet. stopped: its key can now change things. unchecked: we could not look.
State = Literal["read", "unread", "waiting", "stopped", "unchecked", "none"]
OLD = timedelta(hours=2)  # as the cards' own rule: a read older than this is not how it stands now
_SPLIT = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class Service:
    """One outside service that can be connected: its id, its name, what it is for, the card it fills.

    ``card`` is ``None`` for a service that fills none (a mailbox): then only its connection tells.
    ``more``: other cards made from the same reads.
    """

    id: str
    name: str
    area: str
    card: str | None = None
    more: tuple[str, ...] = ()


@dataclass(frozen=True)
class Link:
    """A project's own connection to a service: its status and how its last read ended."""

    status: str
    read_at: datetime | None = None
    read_code: str | None = None


@dataclass(frozen=True)
class Standing:
    """How one service stands in one project."""

    service: Service
    state: State
    at: datetime | None = None  # when it was last read
    code: str | None = None  # why it could not be read


def real_cards(cards: Sequence[Card]) -> tuple[Card, ...]:
    """The cards of connected services: never a sample, never one that is only offered."""
    return tuple(card for card in cards if card.connected and not card.sample)


def why_unread(card: Card) -> str:
    """Why a card's numbers are not known: the read's own reason, else how old its data is."""
    for metric in card.metrics:
        if isinstance(metric.value, NotKnown) and not metric.value.reason.startswith("freshness."):
            return metric.value.reason
    return f"freshness.{card.freshness.value}"


def standings(
    services: Sequence[Service], links: Mapping[str, Link] | None, cards: Sequence[Card], now: datetime
) -> tuple[Standing, ...]:
    """How each of ``services`` stands. ``links``: the project's connections, ``None`` when unreadable."""
    by_id = {card.id: card for card in real_cards(cards)}
    return tuple(_standing(one, links, by_id.get(one.card or ""), now) for one in services)


def _standing(  # noqa: PLR0911  # one return for each way it can stand
    service: Service, links: Mapping[str, Link] | None, card: Card | None, now: datetime
) -> Standing:
    link = None if links is None else links.get(service.id)
    read_at = None if card is None else card.last_success_at
    if link is not None and link.status == "refused_now_writes":
        return Standing(service, "stopped", read_at, SheetReason.STOPPED)
    failing = link is not None and _fails(link)
    if link is not None and failing and card is not None and card.freshness.usable:
        return Standing(service, "unread", read_at, _reason(link.read_code))
    if card is not None:
        if card.freshness.usable:
            return Standing(service, "read", card.last_success_at)
        return Standing(service, "unread", card.last_success_at, why_unread(card))
    if links is None:
        return Standing(service, "unchecked", None, SheetReason.NOT_CHECKED)
    if link is None or link.status not in {"live", "failing"}:
        return Standing(service, "none")
    if failing:
        return Standing(service, "unread", None, _reason(link.read_code))
    # Read before, and its card is not here (a restart): not read as far as this sheet can tell.
    if link.read_at is None or service.card is not None:
        return Standing(service, "waiting", None, SheetReason.NOT_READ_YET)
    if now - link.read_at > OLD:
        return Standing(service, "unread", link.read_at, "freshness.stale")
    return Standing(service, "read", link.read_at)


def _good(code: str | None) -> bool:
    """Whether a read ended well: "read.ok", "email.read_ok"; none was noted yet is no failure."""
    return code is None or re.split(r"[._]", code)[-1] == "ok"


def _fails(link: Link) -> bool:
    """Whether a connection that is read said, the last time, that it could not be."""
    return link.status == "failing" or (link.status == "live" and not _good(link.read_code))


def outdated(found: Sequence[Standing]) -> dict[str, Standing]:
    """The cards whose source cannot be read now, by their id: what they show is an old reading."""
    return {
        card: one
        for one in found
        if one.state in {"unread", "stopped"}
        for card in (one.service.card, *one.service.more)
        if card is not None
    }


def why_outdated(one: Standing) -> str:
    """Why the source of an outdated card is not read now, in a sentence of ours."""
    if one.state == "stopped":
        return "Its key can now change things, so it is no longer read."
    return explain(one.code or "", vendor=one.service.name).what


def _reason(code: str | None) -> str:
    return "source.unavailable" if code is None or _good(code) else code


def silent(found: Sequence[Standing], cards: Sequence[Card]) -> tuple[Standing, ...]:
    """The connected services that could not be read and have no card that says so."""
    shown = {card.id for card in real_cards(cards)}
    unread = {"unread", "waiting", "stopped"}
    return tuple(one for one in found if one.state in unread and one.service.card not in shown)


def slug(text: str) -> str:
    """``text`` as part of a fact's id: "MRR (USD)" is ``mrr-usd``."""
    return _SPLIT.sub("-", text.casefold()).strip("-") or "x"


def connected_facts(found: Sequence[Standing], cards: Sequence[Card], now: datetime) -> tuple[Fact, ...]:
    """What is connected and how each one stands, then the areas with nothing connected."""
    facts = [_connected(one, now) for one in found if one.state not in {"none", "unchecked"}]
    for area in dict.fromkeys(one.service.area for one in found):
        states = {one.state for one in found if one.service.area == area}
        if states <= {"none"}:
            facts.append(_area(area, now, unchecked=False))
        elif states <= {"none", "unchecked"}:
            facts.append(_area(area, now, unchecked=True))
    named = {card for one in found for card in (one.service.card, *one.service.more)}
    facts += [
        _other(card, now) for card in real_cards(cards) if card.freshness.usable and card.id not in named
    ]
    return tuple(facts)


def _connected(one: Standing, now: datetime) -> Fact:
    name = one.service.name
    says, state = f"{name} is connected and was read.", FactState.KNOWN
    if one.state == "stopped":
        says = f"{name} is connected, but no longer read: its key can now change things. It needs a new one."
        state = FactState.UNKNOWN if one.at is None else FactState.STALE
    elif one.state == "waiting":
        says, state = f"{name} is connected, and its newest read is not here yet.", FactState.UNKNOWN
    elif one.state == "unread":
        said = explain(one.code or "", vendor=name).what
        says = f"{name} is connected, but it could not be read. {said}"
        state = FactState.UNKNOWN if one.at is None else FactState.STALE
    return Fact(
        id=f"connected.{slug(one.service.id)}",
        section=Section.CONNECTED,
        state=state,
        says=says,
        source=name,
        read_at=one.at or (now if state is FactState.KNOWN else None),
        reason=None if state is FactState.KNOWN else one.code,
        weight=1 if state is FactState.KNOWN else 0,
    )


def _area(area: str, now: datetime, *, unchecked: bool) -> Fact:
    if unchecked:
        return Fact(
            id=f"connected.area.{slug(area)}",
            section=Section.CONNECTED,
            state=FactState.UNKNOWN,
            says=f"Whether anything is connected for {area} could not be checked just now.",
            source=OURS,
            reason=SheetReason.NOT_CHECKED,
            weight=0,
        )
    return Fact(
        id=f"connected.area.{slug(area)}",
        section=Section.CONNECTED,
        state=FactState.NOT_SET_UP,
        says=f"Nothing is connected for {area}, so nothing is known about it. That is not zero.",
        source=OURS,
        read_at=now,
    )


def _other(card: Card, now: datetime) -> Fact:
    """A card that no service of the list fills (worked out from other reads)."""
    return Fact(
        id=f"connected.card.{slug(card.id)}",
        section=Section.CONNECTED,
        state=FactState.KNOWN,
        says=f"{card.title} is read too.",
        source=card.source,
        read_at=card.last_success_at or now,
        weight=2,
    )


__all__ = [
    "OURS",
    "Link",
    "Service",
    "Standing",
    "connected_facts",
    "outdated",
    "real_cards",
    "silent",
    "slug",
    "standings",
    "why_outdated",
    "why_unread",
]
