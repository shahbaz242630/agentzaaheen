"""A project's health, numbers and open work as facts for its sheet, from what is read already (31 Dec 2026).

Nothing is fetched here: the dashboard reads every connected service on its own schedule, and the daily
summaries keep each day's numbers. Rules:

- **Fine is a claim that needs grounds.** Only a source's own card can say that all is well, or that
  something is wrong. One that says neither is counted as saying nothing: no number is ever judged by
  its label. One source that could not be read makes the whole health "not known", whatever the others say.
- The whole health is as old as the oldest reading it rests on. A source that cannot be read any more
  leaves an old reading: shown as one, with when it was, and never counted as how things are.
- An old card gives no numbers. A number that is not known is never written as 0.
- A number stands beside what it was on the newest earlier day it was kept. A total that starts again
  each month belongs to the month it was read in, in UTC as the services count it, and is only compared
  within that month.
- Labels, titles and sources are our own words. A card's lines and details can hold a branch or an
  address someone chose, so they are quotes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime

from agentzaaheen.core.api.fact_checkpoint import many
from agentzaaheen.core.api.fact_standing import (
    OURS,
    Standing,
    outdated,
    real_cards,
    silent,
    slug,
    why_outdated,
    why_unread,
)
from agentzaaheen.core.api.facts import metric_text
from agentzaaheen.core.api.running_totals import is_running_total, since_first
from agentzaaheen.core.api.summary import read_summary
from agentzaaheen.core.api.views import Card, Count, Metric, Money, NotKnown, Percent, Tone
from agentzaaheen.core.sdk import explain
from agentzaaheen.core.sdk.code_review import OpenPulls
from agentzaaheen.core.sdk.fact_sheet import (
    MAX_VALUE,
    Earlier,
    Fact,
    FactState,
    Quote,
    QuoteKind,
    Section,
    SheetReason,
    quote_of,
)
from agentzaaheen.core.store import SummaryRow

MAX_LINES = 3  # of one card's lines that need a look
MAX_OPEN = 15  # open pull requests listed
_FLAGGED = frozenset({Tone.WARN, Tone.ALERT})
# Reasons that mean a read failed, not that there is honestly nothing to say (no payments yet).
_FAILED = ("net.", "source.", "store.", "freshness.", "credential.", "vault.")

HoldsCustomer = Callable[[str], bool]


# ---- health


def health_facts(
    cards: Sequence[Card], found: Sequence[Standing], now: datetime, holds_customer: HoldsCustomer
) -> tuple[Fact, ...]:
    """The whole health in one fact, then one for each connected source."""
    real, old = real_cards(cards), outdated(found)
    unheard = silent(found, cards)
    unchecked = any(s.state == "unchecked" for s in found)
    each = [_card_health(card, now, holds_customer, old.get(card.id)) for card in real]
    # What each source says of itself; an old reading, or one with holes, says nothing about now.
    said = [_tone(card) for card, fact in zip(real, each, strict=True) if fact.state is FactState.KNOWN]
    alarms, looks, cleared, mute = (said.count(t) for t in (Tone.ALERT, Tone.WARN, Tone.OK, Tone.INFO))
    unread = len(unheard) + len(each) - len(said)
    quiet = f"{mute} {'does not say whether it is' if mute == 1 else 'do not say whether they are'} well"
    parts = [f"{many(alarms, 'source shows', 'sources show')} something urgent"] if alarms else []
    parts += [f"{many(looks, 'source shows', 'sources show')} something that needs a look"] if looks else []
    seen = " and ".join(parts)
    total = len(each) + len(unheard)
    says, state, reason = "", FactState.KNOWN, None
    # Only as new as the oldest reading it rests on.
    read_at = min((f.read_at for f in each if f.state is FactState.KNOWN and f.read_at), default=None)
    if not total and not unchecked:
        state = FactState.NOT_SET_UP
        says = "Nothing that shows this project's health is connected, so its health is not known."
    elif unread or unchecked:
        state, reason = FactState.UNKNOWN, SheetReason.PARTLY_READ
        what = "whether more is connected could not be checked"
        if unread:
            what = f"{unread} of {many(total, 'source')} could not be read"
        says = f"The project's health is not known: {what}." + (f" Of what was read, {seen}." if seen else "")
    elif seen:
        says = f"{seen}{f'; {quiet}' if mute else ''}."
    elif cleared and mute:
        says = f"{cleared} of {total} connected sources said all is well; {quiet}."
    elif cleared:
        read = many(total, "connected source was", "connected sources were")
        says = f"{read} read, and each said all is well."
    else:
        state, reason = FactState.UNKNOWN, SheetReason.PARTLY_READ
        says = f"The project's health is not known: {quiet}."
    whole = Fact(id="health.all", section=Section.HEALTH, state=state, says=says, source=OURS,
                 read_at=read_at, reason=reason, weight=0)  # fmt: skip
    return (whole, *each)


def _tone(card: Card) -> Tone:
    """What the card says of itself by its lines: the worst of them; ``INFO``: nothing either way."""
    tones = {entry.tone for entry in card.entries}
    return next((tone for tone in (Tone.ALERT, Tone.WARN, Tone.OK) if tone in tones), Tone.INFO)


def _card_health(card: Card, now: datetime, holds_customer: HoldsCustomer, old: Standing | None) -> Fact:
    name = f"health.{slug(card.id)}"
    if not card.freshness.usable:
        return _unread_card(name, Section.HEALTH, card, "How it is now is not known.")
    lines = [entry for entry in card.entries if entry.tone in _FLAGGED]
    quotes = tuple(quote_of(QuoteKind.LINE, entry.text, holds_customer) for entry in lines[:MAX_LINES])
    failed = sum(isinstance(m.value, NotKnown) and m.value.reason.startswith(_FAILED) for m in card.metrics)
    weight, state, reason = 2, FactState.KNOWN, None
    if old is not None:
        then = f"it showed {many(len(lines), 'thing that needs', 'things that need')} a look"
        if not lines:
            fine = _tone(card) is Tone.OK
            then = "it said all was well" if fine else "it did not say whether it was well"
        says = (
            f"{card.title}: it could not be read. {why_outdated(old)} How it is now is not known; when last "
            f"read, {then}."
        )
        weight, state, reason = 0, FactState.STALE, old.code
    elif lines:
        listed = f"; the first {MAX_LINES} are quoted" if len(lines) > MAX_LINES else ""
        says = f"{card.title}: {many(len(lines), 'thing needs', 'things need')} a look{listed}."
        weight = 0  # the source itself says that something is wrong: that must be told
    elif failed:
        says = (
            f"{card.title}: {many(failed, 'number')} could not be read, so whether it is well is not known."
        )
        weight, state, reason = 0, FactState.UNKNOWN, SheetReason.PARTLY_READ
    elif _tone(card) is Tone.OK:
        says = f"{card.title}: it was read, and it says all is well."
    else:
        says = f"{card.title}: it was read, and does not say whether it is well: look at its numbers."
    return Fact.model_validate(
        {"id": name, "section": Section.HEALTH, "state": state, "says": says, "source": card.source,
         "read_at": card.last_success_at or now, "reason": reason, "quotes": quotes, "weight": weight}
    )  # fmt: skip


def _unread_card(name: str, section: Section, card: Card, then: str) -> Fact:
    code = why_unread(card)
    said = explain(code, vendor=card.source).what
    return Fact(
        id=name,
        section=section,
        state=FactState.UNKNOWN if card.last_success_at is None else FactState.STALE,
        says=f"{card.title}: it could not be read. {said} {then}",
        source=card.source,
        read_at=card.last_success_at,
        reason=code,
        weight=0,
    )


# ---- numbers


def number_facts(  # noqa: PLR0913, PLR0917  # the cards, how services stand, the days before, and when
    cards: Sequence[Card],
    found: Sequence[Standing],
    earlier: Sequence[SummaryRow] | None,
    day: date,
    now: datetime,
    holds_customer: HoldsCustomer,
) -> tuple[Fact, ...]:
    """Every number of every connected source, each beside what it was on the newest earlier day.

    ``earlier``: the daily summaries, newest first (``None``: they could not be read).
    """
    kept = [] if earlier is None else _kept(earlier, day)
    facts: list[Fact] = []
    old = outdated(found)
    for card in real_cards(cards):
        if not card.freshness.usable:
            facts.append(_unread_card(f"numbers.{slug(card.id)}", Section.NUMBERS, card, "That is not zero."))
            continue
        names: set[str] = set()
        for metric in card.metrics:
            name = f"numbers.{slug(card.id)}.{slug(metric.label)}"
            if name not in names:  # a card says each number once; a second one is never guessed apart
                names.add(name)
                number = _number(name, card, metric, kept, now, holds_customer)
                since = old.get(card.id)
                if since is not None and number.state is FactState.KNOWN:
                    number = number.model_copy(update={"state": FactState.STALE, "reason": since.code})
                facts.append(number)
    for one in silent(found, cards):
        says = f"The numbers of {one.service.name} are not known: it could not be read. That is not zero."
        facts.append(_note(f"numbers.{slug(one.service.id)}", says, one.code or SheetReason.PARTLY_READ))
    if earlier is None and any(fact.value is not None for fact in facts):
        says = "What the numbers were on earlier days could not be read."
        facts.append(_note("numbers.earlier", says, "store.failed"))
    return tuple(facts) or (_no_numbers(found),)


def _note(name: str, says: str, reason: str) -> Fact:
    return Fact(id=name, section=Section.NUMBERS, state=FactState.UNKNOWN, says=says, source=OURS,
                reason=reason, weight=0)  # fmt: skip


def _no_numbers(found: Sequence[Standing]) -> Fact:
    """Why there is not one number: nothing gives any, or that is not known."""
    if any(one.state == "unchecked" for one in found):
        says = "No numbers are known: what is connected could not be checked. That is not zero."
        return _note("numbers.none", says, SheetReason.NOT_CHECKED)
    says = "No connected source gives numbers, so there are none for this project. That is not zero."
    return Fact(id="numbers.none", section=Section.NUMBERS, state=FactState.NOT_SET_UP, says=says,
                source=OURS, weight=0)  # fmt: skip


def _bare(metric: Metric) -> Metric:
    return metric.model_copy(update={"detail": None})


def _number(  # noqa: PLR0913, PLR0917  # the number, its card, the days before, and when
    name: str,
    card: Card,
    metric: Metric,
    kept: Sequence[_Day],
    now: datetime,
    holds_customer: HoldsCustomer,
) -> Fact:
    label = f"{card.title}, {metric.label}"
    if isinstance(metric.value, NotKnown):
        return Fact(id=name, section=Section.NUMBERS, state=FactState.UNKNOWN, source=card.source,
                    says=f"{label}: not known. That is not zero.", reason=metric.value.reason)  # fmt: skip
    amount, unit = _amount(metric)
    read_at = card.last_success_at or now
    # "This month" is told in our words, from the first of the month it was read in; other details are quoted.
    said = since_first(metric, read_at.astimezone(UTC).date())
    detail = metric.detail if metric.detail and not said else None
    quotes: tuple[Quote, ...] = ()
    if detail is not None:
        quotes = (quote_of(QuoteKind.DETAIL, detail, holds_customer),)
    return Fact(
        id=name,
        section=Section.NUMBERS,
        state=FactState.KNOWN,
        says=f"{label}{said}",
        source=card.source,
        read_at=read_at,
        value=metric_text(_bare(metric))[:MAX_VALUE],
        amount=amount,
        unit=unit,
        earlier=_earlier(card.id, metric, unit, kept, read_at),
        quotes=quotes,
    )


def _amount(metric: Metric) -> tuple[int, str]:
    value = metric.value
    if isinstance(value, Money):
        return value.minor, value.currency
    if isinstance(value, Percent):
        return value.basis_points, "bp"
    if isinstance(value, Count):
        return value.value, "count"
    raise TypeError("a number that is not known has no amount")


@dataclass(frozen=True)
class _Day:
    """One earlier day's known numbers, by card and label, and when its summary was made."""

    day: date
    made_at: datetime
    numbers: Mapping[tuple[str, str], Metric]


def _kept(rows: Sequence[SummaryRow], day: date) -> list[_Day]:
    """The days before ``day`` that can still be read, newest first."""
    days: list[_Day] = []
    for row in sorted((r for r in rows if r.day < day), key=lambda r: r.day, reverse=True):
        summary = read_summary(row.facts)
        if summary is not None:
            numbers = {(s.card, m.label): m for s in summary.sources for m in s.metrics}
            known = {k: m for k, m in numbers.items() if not isinstance(m.value, NotKnown)}
            days.append(_Day(row.day, row.made_at, known))
    return days


def _earlier(card: str, metric: Metric, unit: str, kept: Sequence[_Day], read_at: datetime) -> Earlier | None:
    """The newest earlier day's value in the same unit; a month's running total within its month only."""
    for before in kept:
        old = before.numbers.get((card, metric.label))
        if old is None:
            continue
        amount, old_unit = _amount(old)
        if old_unit != unit or (is_running_total(metric) and not _same_month(before.made_at, read_at)):
            return None
        return Earlier(day=before.day, value=metric_text(_bare(old))[:MAX_VALUE], amount=amount)
    return None


def _same_month(made_at: datetime, read_at: datetime) -> bool:
    """Whether a summary's numbers were surely read in the month of ``read_at``, in UTC.

    One made on the 1st may hold numbers read just before midnight, so it is never taken for certain.
    """
    made, read = made_at.astimezone(UTC), read_at.astimezone(UTC)
    return made.day > 1 and (made.year, made.month) == (read.year, read.month)


# ---- open work


def open_facts(
    pulls: OpenPulls | str | None,
    waiting: Mapping[str, int | None],
    now: datetime,
    holds_customer: HoldsCustomer,
) -> tuple[Fact, ...]:
    """The open pull requests, then what waits for a person.

    ``pulls``: a reason code when they could not be read, ``None`` when no code is connected.
    ``waiting``: how many of each kind wait (``None``: could not be read).
    """
    facts = _open_pulls(pulls, now, holds_customer)
    for what, count in waiting.items():
        name = f"open.waiting.{slug(what)}"
        if count is None:
            facts.append(_open(name, f"How many {what} is not known: it could not be read.", OURS, now,
                               reason="store.failed", weight=0))  # fmt: skip
        else:
            facts.append(_open(name, f"{count} {what}.", OURS, now, weight=1 if count else 2))
    return tuple(facts)


def _open_pulls(pulls: OpenPulls | str | None, now: datetime, holds_customer: HoldsCustomer) -> list[Fact]:
    code = "GitHub"
    if pulls is None:
        says = "No code is connected, so whether pull requests are open is not known."
        return [
            Fact(id="open.pulls", section=Section.OPEN, state=FactState.NOT_SET_UP, says=says, source=OURS)
        ]
    if isinstance(pulls, str):
        says = f"Which pull requests are open is not known. {explain(pulls, vendor=code).what}"
        return [_open("open.pulls", says, code, now, reason=pulls, weight=0)]
    if not pulls.listed:
        return [_open("open.pulls", "No pull request is open.", code, now, weight=2)]
    left = len(pulls.listed) - MAX_OPEN
    more = f"; the {MAX_OPEN} last updated are listed" if left > 0 or pulls.more else ""
    at_least = "At least " if pulls.more else ""
    count = many(len(pulls.listed), "pull request is", "pull requests are")
    facts = [_open("open.pulls", f"{at_least}{count} open{more}.", code, now)]
    for pull in pulls.listed[:MAX_OPEN]:
        draft = " as a draft" if pull.draft else ""
        says = f"Pull request #{pull.number} is open{draft}, last updated {pull.updated.isoformat()}."
        quote = quote_of(QuoteKind.TITLE, pull.title, holds_customer)
        facts.append(_open(f"open.pull.{pull.number}", says, code, now, quote))
    return facts


def _open(  # noqa: PLR0913  # a fact's own fields
    name: str,
    says: str,
    source: str,
    now: datetime,
    *quotes: Quote,
    reason: str | None = None,
    weight: int = 1,
) -> Fact:
    state = FactState.KNOWN if reason is None else FactState.UNKNOWN
    return Fact.model_validate(
        {"id": name, "section": Section.OPEN, "state": state, "says": says, "source": source, "read_at": now,
         "reason": reason, "quotes": quotes, "weight": weight}
    )  # fmt: skip


__all__ = ["health_facts", "number_facts", "open_facts"]
