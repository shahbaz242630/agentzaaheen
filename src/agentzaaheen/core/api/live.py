"""The dashboard's live cards: real cards added or swapped in, and "Not connected" where nothing is (F21).

:class:`LivePortfolio` replaces ``OverlayPortfolio`` for connectors a customer
connects from the dashboard. Unlike the overlay it can **add** a card to a
project that has none (a customer's new project starts with no cards at all),
and it never needs a restart: the connector manager (``core.runner.connections``)
calls :meth:`LivePortfolio.show` after each good read and
:meth:`LivePortfolio.hide` when a connection stops.

- Every card is built on every request, so its freshness is judged at the
  moment it is shown: a read that is too old turns "unknown" by itself.
- The cards are kept in one mapping that is swapped whole under a lock, so a
  page never sees half of a change.
- A project with nothing connected shows one "Not connected" card per service
  that can be connected to it (an :class:`Offer`). Sample cards from the base
  are shown only in demo mode; otherwise they are left out, so made-up numbers
  never sit beside real ones.
- Each project's ``live`` flag is exact: true only while one of its cards is
  real and fresh (:func:`~agentzaaheen.core.api.views.live_of`).

Connectors cannot build cards (cards live in the core, beyond the SDK), so a
connector returns a :class:`~agentzaaheen.core.sdk.CardRecipe` with its batch and
:func:`build_card` turns the two into a card with the core's card builders.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from types import MappingProxyType
from typing import Literal

from agentzaaheen.core.api.app import Portfolio
from agentzaaheen.core.api.backend import backend_card
from agentzaaheen.core.api.clients import clients_card
from agentzaaheen.core.api.code import code_card
from agentzaaheen.core.api.held import HeldRead
from agentzaaheen.core.api.revenue import revenue_card
from agentzaaheen.core.api.revenue_read import revenue_read_card
from agentzaaheen.core.api.revenue_totals import revenue_totals_card
from agentzaaheen.core.api.uptime import count_misses, uptime_card
from agentzaaheen.core.api.views import (
    Card,
    Count,
    Entry,
    Health,
    Metric,
    ModelList,
    NotKnown,
    ProjectDetail,
    ProjectSummary,
    Tone,
    live_of,
)
from agentzaaheen.core.metrics import Freshness, failed_payments, freshness
from agentzaaheen.core.registry.connectors import ConnectSpec
from agentzaaheen.core.scheduler import snapshot_from_rows
from agentzaaheen.core.sdk import (
    BackendHealth,
    BackendState,
    CardRecipe,
    CheckStatus,
    ConnectorBatch,
    HeartbeatReport,
    Payment,
    RepoHealth,
    RevenueBatch,
    RevenueRead,
    RevenueTotals,
    UptimeReport,
    explain,
)

Clock = Callable[[], datetime]
CardMaker = Callable[[], Card]
Names = Callable[[], Mapping[str, str]]

NO_DATA = "No data yet"
LIVE_SUMMARY = "Live data from a connected service"
HOME_CURRENCY = "USD"  # labels an MRR of zero when a connector names no currency
PERIOD = "This month"
FIRST_READ = timedelta(hours=1)  # a connection that has never read: its schedule comes with its first read
_MAX_ENTRY = 160
_HEARTBEAT_LABELS = ("Checks up", "Checks down", "Checks late")
# The payment cards' numbers that need a look whenever they are not 0: the card says so itself. Failed
# payments are ordinary where people subscribe, so they never turn the project's colour; a dispute has a
# deadline, so it does.
_FAILED = ("Failed payments", "Failed payments this month")
_DISPUTES = "Disputes (open)"


def utc_now() -> datetime:
    """The time now, in UTC."""
    return datetime.now(UTC)


def month_start(moment: datetime) -> datetime:
    """Midnight UTC on the first day of the month that ``moment`` falls in."""
    return moment.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


@dataclass(frozen=True)
class Offer:
    """A service that can be connected to some projects: what its "Not connected" card says.

    ``applies_to`` is ``"any"`` or the project slugs it suits; ``card_id`` is
    the first card it fills, so its "Not connected" card sits where its real
    card will.
    """

    connector: str
    display_name: str
    card_id: str
    applies_to: Literal["any"] | tuple[str, ...]

    @classmethod
    def from_spec(cls, connector: str, spec: ConnectSpec) -> Offer:
        """The offer a connector's ``connect:`` block makes."""
        return cls(connector, spec.display_name, spec.cards[0], spec.applies_to)

    def applies(self, project_id: str) -> bool:
        """Whether this service can be connected to ``project_id``."""
        return self.applies_to == "any" or project_id in self.applies_to


@dataclass(frozen=True)
class _Slot:
    """One card of a project: the connector that fills it (``None`` for a card set directly) and its maker."""

    connector: str | None
    make: CardMaker


def not_connected_card(offer: Offer) -> Card:
    """The card a service shows before it is connected: no numbers, one line saying how to connect it."""
    line = f"Not connected: Connect {offer.display_name} on the Customize page to see its live numbers."
    return Card(
        id=offer.card_id,
        title=offer.display_name,
        source=offer.display_name,
        freshness=Freshness.NEVER,
        sample=False,
        connected=False,
        entries=(Entry(text=_fit(line), tone=Tone.INFO),),
    )


def failed_card(title: str, card_id: str, source: str, code: str) -> Card:
    """A connected service whose first read has not worked yet: no numbers, and why in words."""
    said = explain(code, vendor=source)
    return Card(
        id=card_id,
        title=title,
        source=source,
        freshness=Freshness.NEVER,
        sample=False,
        entries=(Entry(text=_fit(f"{said.what} {said.fix}"), tone=Tone.WARN),),
    )


def build_card(  # noqa: PLR0913  # the recipe, the read, its times, and the uptime misses so far
    recipe: CardRecipe,
    batch: ConnectorBatch,
    *,
    read_at: datetime,
    schedule: timedelta,
    now: datetime,
    misses: Mapping[str, int] | None = None,
) -> Card:
    """The card ``recipe`` names, filled from ``batch``, its freshness judged at ``now``.

    ``schedule`` is how often the connector is read (its ``reread``): a card
    whose read is too old for it shows every number as unknown. ``misses``
    (uptime only) is each address's failed checks in a row.
    """
    card: Card
    if recipe.kind == "clients":
        if not isinstance(batch, RevenueBatch):
            raise TypeError("a Clients card is counted from a revenue batch only")
        card = clients_card(
            batch.subscriptions, read_at=read_at, now=now, schedule=schedule, source_label=recipe.source_label
        )
    elif isinstance(batch, RevenueRead):  # the card that fits the business (Stripe's: one-off sales too)
        card = revenue_read_card(
            batch,
            card_id=recipe.card_id,
            title=recipe.title,
            source_label=recipe.source_label,
            read_at=read_at,
            schedule=schedule,
            now=now,
            fallback_currency=recipe.currency or HOME_CURRENCY,
        )
        return card.model_copy(
            update={"entries": (*card.entries, *_trouble(card, batch.batch.payments, read_at))}
        )
    elif isinstance(batch, RevenueTotals):  # the vendor's own totals (RevenueCat)
        card = revenue_totals_card(batch, schedule=schedule, now=now)
    elif isinstance(batch, RevenueBatch):
        snapshot = snapshot_from_rows(
            batch.source,
            batch.subscriptions,
            batch.payments,
            batch.refunds,
            now=now,
            last_success=read_at,
            schedule=schedule,
            start=month_start(read_at),
            end=now,
        )
        card = revenue_card(
            snapshot,
            card_id=recipe.card_id,
            title=recipe.title,
            source_label=recipe.source_label,
            home_currency=recipe.currency or HOME_CURRENCY,
            period_label=PERIOD,
        )
        return card.model_copy(update={"entries": (*card.entries, *_trouble(card, batch.payments, read_at))})
    elif isinstance(batch, RepoHealth):
        card = code_card(batch, source_label=recipe.source_label, schedule=schedule, now=now)
    elif isinstance(batch, BackendHealth):
        card = backend_card(batch, source_label=recipe.source_label, schedule=schedule, now=now)
    elif isinstance(batch, UptimeReport):
        card = uptime_card(batch, schedule=schedule, now=now, misses=misses)
    else:
        card = heartbeat_card(batch, schedule=schedule, now=now)
    # The builders name their own card; the connector's recipe says what this one is called.
    named = {"id": recipe.card_id, "title": recipe.title, "source": recipe.source_label}
    return card.model_copy(update=named)


def _trouble(card: Card, payments: Sequence[Payment], read_at: datetime) -> tuple[Entry, ...]:
    """A line for each number of a payment card that needs a look; none that says all is well."""
    lines: list[Entry] = []
    for metric in card.metrics:
        count = metric.value.value if isinstance(metric.value, Count) else 0
        if count and metric.label in _FAILED:
            before = _failed_before_today(payments, read_at)
            text = f"Failed payments this month: {count}{before}"
            lines.append(Entry(text=text, tone=Tone.WARN, colours=False))
        elif count and metric.label == _DISPUTES:
            lines.append(Entry(text=f"{metric.label}: {count}", tone=Tone.WARN))
    return tuple(lines)


def _failed_before_today(payments: Sequence[Payment], read_at: datetime) -> str:
    """How many of the month's failed payments there were by the end of the day before; "" on the 1st."""
    start, today = month_start(read_at), read_at.astimezone(UTC).date()
    if today.day == 1:
        return ""
    midnight = datetime.combine(today, time(), UTC)
    earlier = failed_payments(payments, start, midnight).count
    return f" ({earlier} of them by the end of {(today - timedelta(days=1)).isoformat()})"


def _heartbeat_lines(report: HeartbeatReport) -> tuple[Entry, ...]:
    """What is wrong, or that nothing is; no word that all is up while a check never reported or is unread.

    Late inside the allowed time is fine, as the Monitoring agent has it: said, and nothing to look at.
    """
    statuses, unread, lost = report.statuses, report.unread, report.unplaced
    down, late = statuses.count(CheckStatus.DOWN), statuses.count(CheckStatus.GRACE)
    lines: list[Entry] = []
    if down:
        who, they = ("check is", "it") if down == 1 else ("checks are", "they")
        text = f"{down} {who} down: {they} did not report in time, or {they} reported a failure"
        lines.append(Entry(text=text, tone=Tone.ALERT))
    if unread:
        lines.append(Entry(text=f"{_checks(unread)} could not be read", tone=Tone.WARN))
    if late:
        who, their = ("check is", "its") if late == 1 else ("checks are", "their")
        text = f"{late} {who} late, still inside {their} allowed time"
        lines.append(Entry(text=text, tone=Tone.INFO))
    if report.unnamed:
        have = "has" if len(report.unnamed) == 1 else "have"
        text = f"{len(report.unnamed)} of them {have} a name this app cannot show"
        lines.append(Entry(text=f"{_checks(len(statuses) + unread)} in all; {text}", tone=Tone.INFO))
    if lost:  # of the account, so neutral on each of its projects, unless something is down
        gone = lost.count(CheckStatus.DOWN)
        lines.append(Entry(text=unplaced_text(report), tone=Tone.WARN if gone else Tone.INFO))
    working = set(statuses) - {CheckStatus.PAUSED}
    fine = CheckStatus.UP in working and working <= {CheckStatus.UP, CheckStatus.GRACE}
    if fine and not unread and None not in lost and CheckStatus.DOWN not in lost:
        or_late = ", or late inside its allowed time" if late else ""
        lines.append(Entry(text=f"Every check that is not paused is up{or_late}", tone=Tone.OK))
    return tuple(lines)


def _checks(count: int) -> str:
    return f"{count} {'check' if count == 1 else 'checks'}"


def unplaced_text(report: HeartbeatReport) -> str:
    """The checks of a shared account that cannot be placed in one project, said once, of the account."""
    down = report.unplaced.count(CheckStatus.DOWN)
    more = f"; {down} of them {'is' if down == 1 else 'are'} down" if down else ""
    lost = _checks(len(report.unplaced))
    return f"The shared account has {lost} more that cannot be placed in a project{more}"


def heartbeat_card(report: HeartbeatReport, *, schedule: timedelta, now: datetime) -> Card:
    """A Healthchecks account's card: how many checks are up, down and late (paused ones left out)."""
    fresh = freshness(report.fetched_at, schedule, now)
    lines: tuple[Entry, ...] = ()
    if not fresh.usable:
        gone = NotKnown(reason=f"freshness.{fresh.value}")
        numbers = tuple(Metric(label=label, value=gone) for label in _HEARTBEAT_LABELS)
    else:
        statuses = report.statuses
        lines = _heartbeat_lines(report)
        numbers = (
            Metric(label=_HEARTBEAT_LABELS[0], value=Count(value=statuses.count(CheckStatus.UP))),
            Metric(label=_HEARTBEAT_LABELS[1], value=Count(value=statuses.count(CheckStatus.DOWN))),
            Metric(label=_HEARTBEAT_LABELS[2], value=Count(value=statuses.count(CheckStatus.GRACE))),
        )
    return Card(
        id="heartbeats",
        title="Heartbeats",
        source="Healthchecks",
        freshness=fresh,
        last_success_at=report.fetched_at,
        sample=False,
        metrics=numbers,
        entries=lines,
    )


class LivePortfolio:
    """``base`` with real cards added or swapped in, and "Not connected" cards where nothing is connected.

    ``offers`` are the services that can be connected; ``names`` (optional)
    gives the projects the base does not know (a customer's new workspace:
    slug to name), each starting as "No data yet". ``demo`` keeps the base's
    sample cards on show; without it they are left out.
    """

    def __init__(
        self,
        base: Portfolio,
        *,
        offers: Sequence[Offer] = (),
        names: Names | None = None,
        demo: bool = False,
        clock: Clock = utc_now,
    ) -> None:
        self._base = base
        self._names = names
        self._demo = demo
        self._clock = clock
        self._lock = threading.Lock()
        self._offers: tuple[Offer, ...] = tuple(offers)
        self._cards: Mapping[tuple[str, str], _Slot] = MappingProxyType({})
        # Uptime's failed checks in a row per address, by (project, connector): one miss is not urgent.
        self._misses: dict[tuple[str, str], Mapping[str, int]] = {}
        # Each health read itself, by (project, connector), for agents' tools and the watches.
        self._held: dict[tuple[str, str], HeldRead] = {}

    # ---- changing what is shown (each change swaps the whole mapping under the lock)

    def swap(self, cards: Mapping[tuple[str, str], CardMaker]) -> None:
        """Replace every card set directly, keyed by ``(project id, card id)``; connector cards stay."""
        with self._lock:
            kept = {key: slot for key, slot in self._cards.items() if slot.connector is not None}
            kept.update({key: _Slot(None, make) for key, make in cards.items()})
            self._cards = MappingProxyType(kept)

    def put(self, project_id: str, card_id: str, make: CardMaker) -> None:
        """Add or replace one card set directly."""
        with self._lock:
            self._cards = MappingProxyType({**self._cards, (project_id, card_id): _Slot(None, make)})

    def show(  # noqa: PLR0913  # where, which connector, and what it read
        self,
        project_id: str,
        connector: str,
        recipe: CardRecipe | Sequence[CardRecipe],
        batch: ConnectorBatch,
        *,
        read_at: datetime,
        schedule: timedelta,
    ) -> None:
        """Show ``connector``'s newest good read on ``project_id``, replacing what it showed before.

        ``recipe`` is one card or every card the read fills (Paddle: Revenue and
        Clients); all are swapped in at once, from the same read.
        """
        recipes = (recipe,) if isinstance(recipe, CardRecipe) else tuple(recipe)
        misses: Mapping[str, int] = {}
        if isinstance(batch, UptimeReport):
            with self._lock:
                misses = count_misses(self._misses.get((project_id, connector), {}), batch)
                self._misses[(project_id, connector)] = misses
        with self._lock:
            self._held.pop((project_id, connector), None)
            if isinstance(batch, UptimeReport | HeartbeatReport | BackendHealth):
                self._held[(project_id, connector)] = HeldRead(schedule, batch)

        def maker(one: CardRecipe) -> CardMaker:
            def make() -> Card:  # built on every request, so its freshness is judged when shown
                held = self.held(project_id, connector) if isinstance(batch, BackendHealth) else None
                newest = held.backend if held is not None else None  # with its state as read since
                return build_card(
                    one, newest or batch, read_at=read_at, schedule=schedule, now=self._clock(), misses=misses
                )

            return make

        self._set(project_id, connector, {one.card_id: maker(one) for one in recipes})

    def fail(self, project_id: str, connector: str, code: str) -> None:
        """A read failed. A connector that already shows a read keeps it (it turns unknown as it ages).

        One that has never read shows the failure and why, instead of "Not connected".
        """
        offer = self._offer(connector)
        name = connector if offer is None else offer.display_name
        card_id = connector if offer is None else offer.card_id
        card = failed_card(name, card_id, name, code)
        with self._lock:
            held = self._held.get((project_id, connector), HeldRead(FIRST_READ))
            self._held[(project_id, connector)] = held.failed(code, self._clock())
            if any(key[0] == project_id and s.connector == connector for key, s in self._cards.items()):
                return
            out = {**self._cards, (project_id, card_id): _Slot(connector, lambda: card)}
            self._cards = MappingProxyType(out)

    def hide(self, project_id: str, connector: str) -> None:
        """Stop showing ``connector`` on ``project_id``: its "Not connected" card comes back."""
        with self._lock:
            self._misses.pop((project_id, connector), None)
            self._held.pop((project_id, connector), None)
            self._cards = MappingProxyType(_without(self._cards, project_id, connector))

    def saw_state(self, project_id: str, connector: str, state: BackendState) -> None:
        """A backend's state was read alone, between full reads (nothing if it was never read in full)."""
        with self._lock:
            held = self._held.get((project_id, connector))
            if held is not None:
                self._held[(project_id, connector)] = held.saw(state)

    def held(self, project_id: str, connector: str) -> HeldRead | None:
        """``connector``'s newest health read on ``project_id``; ``None``: it is not connected there.

        A connector of another kind (revenue, email) only ever shows its failures here, never its data.
        """
        with self._lock:
            return self._held.get((project_id, connector))

    def set_offers(self, offers: Iterable[Offer]) -> None:
        """Replace the services that can be connected (a connector was added or removed)."""
        new = tuple(offers)
        with self._lock:
            self._offers = new

    def wiring(self) -> dict[str, tuple[str, tuple[str, ...]]]:
        """Which card each connected service feeds, on which projects: every workspace it shows on now.

        Shaped like the Customize page's wiring (connector id → (card id, project ids)), so a service
        connected on any workspace (a customer's own, not only those named at start) is judged there.
        The card is the one its offer names (its "Not connected" card's place); without an offer, the
        first card it fills.
        """
        with self._lock:
            cards, offers = self._cards, self._offers
        named = {offer.connector: offer.card_id for offer in offers}
        out: dict[str, tuple[str, tuple[str, ...]]] = {}
        for (project_id, card_id), slot in cards.items():
            if slot.connector is None:
                continue
            card, projects = out.get(slot.connector, (named.get(slot.connector, card_id), ()))
            if project_id not in projects:
                out[slot.connector] = (card, (*projects, project_id))
        return out

    # ---- the Portfolio the dashboard reads

    def projects(self) -> tuple[ProjectSummary, ...]:
        """The base projects, then the named ones the base does not know, each with exact flags."""
        listed = [summary.id for summary in self._base.projects()]
        extra = [slug for slug in (self._names() if self._names else {}) if slug not in set(listed)]
        out: list[ProjectSummary] = []
        for project_id in (*listed, *extra):
            detail = self.project(project_id)
            if detail is not None:
                out.append(detail.project)
        return tuple(out)

    def project(self, project_id: str) -> ProjectDetail | None:
        """One project's cards: real ones, base ones (sample only in demo), then "Not connected" ones."""
        with self._lock:
            cards, offers = self._cards, self._offers
        mine = {card_id: slot for (pid, card_id), slot in cards.items() if pid == project_id}
        summary, base_cards = self._start(project_id, has_cards=bool(mine))
        if summary is None:
            return None
        shown: list[Card] = []
        for card in base_cards:
            slot = mine.get(card.id)
            if slot is not None:
                shown.append(_made(slot, card.id))
            elif self._demo or not card.sample:
                shown.append(card)
        ids = {card.id for card in shown}
        shown.extend(_made(slot, card_id) for card_id, slot in mine.items() if card_id not in ids)
        connected = {slot.connector for slot in mine.values()}
        for offer in offers:
            ids = {card.id for card in shown}
            if offer.applies(project_id) and offer.connector not in connected and offer.card_id not in ids:
                shown.append(not_connected_card(offer))
        final = tuple(shown)
        live = live_of(final)
        flags: dict[str, object] = {"sample": any(card.sample for card in final), "live": live}
        if summary.summary == NO_DATA and live:
            flags["summary"] = LIVE_SUMMARY
        if summary.health is Health.UNKNOWN:
            flags["health"] = health_of(final)
        return ProjectDetail(project=summary.model_copy(update=flags), cards=final)

    def models(self) -> ModelList:
        """The base model list, unchanged."""
        return self._base.models()

    # ---- inside

    def _start(self, project_id: str, *, has_cards: bool) -> tuple[ProjectSummary | None, tuple[Card, ...]]:
        detail = self._base.project(project_id)
        if detail is not None:
            summary = detail.project
            if summary.sample and not self._demo:  # its words and colour came from sample data
                summary = _no_data(project_id, summary.name)
            return summary, detail.cards
        name = (self._names() if self._names else {}).get(project_id)
        if name is None and not has_cards:  # a project nobody named: unknown
            return None, ()
        return _no_data(project_id, name or project_id), ()

    def _set(self, project_id: str, connector: str, makers: Mapping[str, CardMaker]) -> None:
        with self._lock:
            out = _without(self._cards, project_id, connector)
            out.update({(project_id, card_id): _Slot(connector, make) for card_id, make in makers.items()})
            self._cards = MappingProxyType(out)

    def _offer(self, connector: str) -> Offer | None:
        with self._lock:
            offers = self._offers
        return next((offer for offer in offers if offer.connector == connector), None)


def _without(
    cards: Mapping[tuple[str, str], _Slot], project_id: str, connector: str
) -> dict[tuple[str, str], _Slot]:
    """``cards`` less every card ``connector`` fills on ``project_id``."""
    return {k: s for k, s in cards.items() if not (k[0] == project_id and s.connector == connector)}


def _made(slot: _Slot, card_id: str) -> Card:
    card = slot.make()
    if card.id != card_id:
        raise ValueError(f"card maker for {card_id!r} returned {card.id!r}")
    return card


def health_of(cards: Sequence[Card]) -> Health:
    """A project's colour from its connected, real cards: the worst line wins, an old read needs a look.

    Nothing connected (only "Not connected" or sample cards) stays unknown, never "all good".
    """
    real = [card for card in cards if card.connected and not card.sample]
    if not real:
        return Health.UNKNOWN
    tones = {entry.tone for card in real for entry in card.entries if entry.colours}
    if Tone.ALERT in tones:
        return Health.ALERT
    if Tone.WARN in tones or any(not card.freshness.usable for card in real):
        return Health.WARN
    return Health.OK


def _no_data(project_id: str, name: str) -> ProjectSummary:
    """A project with nothing to show yet: unknown, never "all fine"."""
    return ProjectSummary(
        id=project_id,
        name=name[:40],
        summary=NO_DATA,
        health=Health.UNKNOWN,
        escalations=0,
        sample=False,
        live=False,
    )


def _fit(text: str) -> str:
    return text if len(text) <= _MAX_ENTRY else text[: _MAX_ENTRY - 3].rstrip() + "..."
