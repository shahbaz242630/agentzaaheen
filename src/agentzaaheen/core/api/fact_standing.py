"""How each outside service of a project stands: read, not read, stopped, not connected (31 Dec 2026).

Two things tell: the project's cards (what was read, and when) and its connections (which keys it
saved, and how their last read ended). **The connection wins**: a card stays usable for a while after the
last good read, so one whose connection fails or was stopped since is an old reading (:func:`outdated`).
Accounts the whole install shares count as connected only where they hold something of it (:class:`Shared`).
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

from agentzaaheen.core.api.views import Card, NotKnown, Tone
from agentzaaheen.core.sdk import explain
from agentzaaheen.core.sdk.fact_sheet import MAX_SAYS, Fact, FactState, Section, SheetReason

OURS = "Agent Zaaheen"  # the source of a fact about our own records
# read: a card with usable numbers. unread: connected, and its last read failed or is too old. waiting:
# connected, nothing read yet. stopped: its key can now change things. unchecked: we could not look.
# empty: read through an account the whole install shares, which holds nothing of this project.
State = Literal["read", "unread", "waiting", "stopped", "unchecked", "none", "empty"]
_OWN = frozenset({"live", "failing", "refused_now_writes"})  # a connection with a key, read or not
_EMPTY = "shared.empty"  # the status of a link to a shared account that holds nothing of the project
OLD = timedelta(hours=2)  # as the cards' own rule: a read older than this is not how it stands now
_SPLIT = re.compile(r"[^a-z0-9]+")
MAX_NAMED = 3  # services of one kind named when none of them is connected
# "Connected and was read" is about our reading only: what the service itself says stands right beside it.
_TROUBLE = {
    "paused": "Its own answer says that it is paused, so it is not running.",
    "unwell": "Its own answer says that something in it is not well.",
    "unsettled": "Its own answer does not say that it is running.",
}
_NOTHING_HERE = (
    "is read through an account this whole app shares, but nothing in it is matched to this project, so "
    "nobody here watches it there. That is not the same as fine."
)
_SURE = frozenset({FactState.KNOWN, FactState.NOT_SET_UP})  # looked at, so there is no reason why not
_LOOK = "Its own answer shows something that needs a look."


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
class Shared:
    """What an account or key the whole install shares gives one project.

    ``has``: something there belongs to the project, or it cannot be told that nothing does (a read that
    failed). ``card``: the card it fills for this project, if not on the page; ``None``: no read yet.
    """

    has: bool
    card: Card | None = None


def with_shared(
    links: Mapping[str, Link], cards: Sequence[Card], shared: Mapping[str, Shared]
) -> tuple[dict[str, Link], tuple[Card, ...]]:
    """The project's connections and cards, with what shared accounts give it. Its own connection wins."""
    ours = {one for one, link in links.items() if link.status in _OWN}
    more = {one: found for one, found in shared.items() if one not in ours}
    shown = {card.id for card in real_cards(cards)}
    added = [f.card for f in more.values() if f.has and f.card is not None and f.card.id not in shown]
    return (
        {**links, **{one: Link("live" if found.has else _EMPTY) for one, found in more.items()}},
        (*(card for card in cards if card.id not in {one.id for one in added}), *added),
    )


def link_of(status: str, since: datetime, *reads: tuple[datetime | None, str | None]) -> Link:
    """The link of a connection made (or given a new key) at ``since``, by the newest of ``reads``.

    Who reads a service writes down how it went in its own place: a mailbox's polls stand with the mailbox,
    and its connection keeps only why it was stopped. What was written before ``since`` is about a connection
    that is over: a mailbox stopped once and connected again still holds why it was stopped then.
    """
    ours = [(at, code) for at, code in reads if at is not None and at >= since]
    at, code = max(ours, key=lambda read: read[0], default=(None, None))  # the first one of two at one time
    return Link(status, at, code)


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
    if link is not None and link.status == _EMPTY:
        return Standing(service, "empty")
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


def tone_of(card: Card) -> Tone:
    """What the card says of itself by its lines: the worst of them; ``INFO``: nothing either way."""
    tones = {entry.tone for entry in card.entries}
    return next((tone for tone in (Tone.ALERT, Tone.WARN, Tone.OK) if tone in tones), Tone.INFO)


def slug(text: str) -> str:
    """``text`` as part of a fact's id: "MRR (USD)" is ``mrr-usd``."""
    return _SPLIT.sub("-", text.casefold()).strip("-") or "x"


def connected_facts(found: Sequence[Standing], cards: Sequence[Card], now: datetime) -> tuple[Fact, ...]:
    """What is connected and how each one stands, then the areas with nothing connected."""
    by_id = {card.id: card for card in real_cards(cards)}
    facts = [
        _connected(one, by_id.get(one.service.card or ""), now)
        for one in found
        if one.state not in {"none", "unchecked"}
    ]
    for area in dict.fromkeys(one.service.area for one in found):
        states = {one.state for one in found if one.service.area == area}
        names = [one.service.name for one in found if one.service.area == area]
        if states <= {"none"}:
            facts.append(_area(area, names, now, unchecked=False))
        elif states <= {"none", "unchecked"}:
            facts.append(_area(area, names, now, unchecked=True))
    named = {card for one in found for card in (one.service.card, *one.service.more)}
    facts += [
        _other(card, now) for card in real_cards(cards) if card.freshness.usable and card.id not in named
    ]
    return tuple(facts)


def _own_word(card: Card | None) -> str:
    """What is wrong with a service by its own newest answer; empty: it says nothing is, or says nothing."""
    if card is None:
        return ""
    if card.trouble is not None:
        return f" {_TROUBLE[card.trouble]}"
    return f" {_LOOK}" if tone_of(card) in {Tone.ALERT, Tone.WARN} else ""


def _connected(one: Standing, card: Card | None, now: datetime) -> Fact:
    name = one.service.name
    wrong = _own_word(card) if one.state == "read" else ""
    says, state = f"{name} is connected and was read.{wrong}", FactState.KNOWN
    if one.state == "stopped":
        says = f"{name} is connected, but no longer read: its key can now change things. It needs a new one."
        state = FactState.UNKNOWN if one.at is None else FactState.STALE
    elif one.state == "empty":
        says, state = f"{name} {_NOTHING_HERE}", FactState.NOT_SET_UP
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
        read_at=one.at or (now if state in _SURE else None),
        reason=None if state in _SURE else one.code,
        weight=1 if state in _SURE and not wrong else 0,
    )


def _area(area: str, names: Sequence[str], now: datetime, *, unchecked: bool) -> Fact:
    """That no service of one kind is connected to us: about our reading, never about the product."""
    if unchecked:
        return Fact(
            id=f"connected.area.{slug(area)}",
            section=Section.CONNECTED,
            state=FactState.UNKNOWN,
            says=f'Whether a service of the kind "{area}" is connected to {OURS} could not be checked now.',
            source=OURS,
            reason=SheetReason.NOT_CHECKED,
            weight=0,
        )
    more = " and others" if len(names) > MAX_NAMED else ""
    then = (
        f"is connected to {OURS}, so nobody here can read one. That is not zero, and it says nothing about "
        "what the product itself uses."
    )
    says = f'No service of the kind "{area}" ({", ".join(names[:MAX_NAMED])}{more}) {then}'
    if len(says) > MAX_SAYS:
        says = f'No service of the kind "{area}" {then}'
    return Fact(
        id=f"connected.area.{slug(area)}",
        section=Section.CONNECTED,
        state=FactState.NOT_SET_UP,
        says=says,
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
    "Shared",
    "Standing",
    "connected_facts",
    "link_of",
    "outdated",
    "real_cards",
    "silent",
    "slug",
    "standings",
    "tone_of",
    "why_outdated",
    "why_unread",
    "with_shared",
]
