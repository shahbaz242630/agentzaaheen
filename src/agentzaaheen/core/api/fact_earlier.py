"""What a number was on an earlier day: the last reading kept of it, with its own time (2 Jan 2027).

Two places keep earlier readings:

- **the sheets made before**: about one an hour, each with every number and when it was read. A new sheet
  takes the place of the last one, so each number also carries its earlier reading along until the next day;
- **the daily summaries**: one a day, made early in the morning. Alone they gave "0 on 2026-12-31" for a
  number counted over 24 hours that stood far higher that evening (1 Jan 2027).

The newest good reading wins, wherever it is kept. Days are counted in UTC, as the times on a sheet are. It is
one reading at one time, never the whole day's number, so its time always goes with it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime

from agentzaaheen.core.api.fact_standing import slug
from agentzaaheen.core.api.facts import metric_text
from agentzaaheen.core.api.summary import read_summary
from agentzaaheen.core.api.views import Count, Metric, Money, NotKnown, Percent
from agentzaaheen.core.sdk.fact_sheet import MAX_VALUE, Earlier, FactSheet, Section
from agentzaaheen.core.store import SummaryRow


@dataclass(frozen=True)
class Reading:
    """One number as it was read at one time (of a daily summary: as it stood when that was made)."""

    read_at: datetime
    value: str
    amount: int
    unit: str


def number_id(card: str, label: str) -> str:
    """The id of a card's number on every sheet."""
    return f"numbers.{slug(card)}.{slug(label)}"


def value_of(metric: Metric) -> str:
    """The number in words, without its detail."""
    return metric_text(metric.model_copy(update={"detail": None}))[:MAX_VALUE]


def amount_of(metric: Metric) -> tuple[int, str]:
    """The number as a whole number, and what it counts."""
    value = metric.value
    if isinstance(value, Money):
        return value.minor, value.currency
    if isinstance(value, Percent):
        return value.basis_points, "bp"
    if isinstance(value, Count):
        return value.value, "count"
    raise TypeError("a number that is not known has no amount")


def readings(rows: Sequence[SummaryRow], sheets: Sequence[FactSheet], day: date) -> dict[str, list[Reading]]:
    """Every reading kept of each number, by the number's id, the newest first.

    ``rows``: the daily summaries, of which those before ``day`` count. ``sheets``: made before this one.
    """
    found: dict[str, list[Reading]] = {}
    for name, reading in (*_of_summaries(rows, day), *_of_sheets(sheets)):
        found.setdefault(name, []).append(reading)
    for kept in found.values():
        kept.sort(key=lambda one: one.read_at, reverse=True)
    return found


def _of_summaries(rows: Sequence[SummaryRow], day: date) -> Iterable[tuple[str, Reading]]:
    for row in rows:
        summary = read_summary(row.facts) if row.day < day else None
        for source in () if summary is None else summary.sources:
            names: set[str] = set()
            for metric in source.metrics:
                name = number_id(source.card, metric.label)
                if name in names or isinstance(metric.value, NotKnown):
                    continue
                names.add(name)
                yield name, Reading(row.made_at, value_of(metric), *amount_of(metric))


def _of_sheets(sheets: Sequence[FactSheet]) -> Iterable[tuple[str, Reading]]:
    for sheet in sheets:
        for fact in sheet.of(Section.NUMBERS):
            if fact.value is None or fact.amount is None or fact.unit is None or fact.read_at is None:
                continue
            yield fact.id, Reading(fact.read_at, fact.value, fact.amount, fact.unit)
            old = fact.earlier  # in the same unit: another one is never set beside a number
            if old is not None and old.read_at is not None and old.amount is not None:
                yield fact.id, Reading(old.read_at, old.value, old.amount, fact.unit)


def earlier_of(
    name: str, unit: str, read_at: datetime, kept: Mapping[str, Sequence[Reading]], *, monthly: bool
) -> Earlier | None:
    """The last reading of ``name`` from a day before ``read_at``'s, if it can stand beside it.

    Only one in the same unit can; of a total that starts again each month (``monthly``), only one of the
    same month.
    """
    today = read_at.astimezone(UTC).date()
    old = next((one for one in kept.get(name, ()) if one.read_at.astimezone(UTC).date() < today), None)
    if old is None or old.unit != unit or (monthly and not _same_month(old.read_at, read_at)):
        return None
    return Earlier(
        day=old.read_at.astimezone(UTC).date(), read_at=old.read_at, value=old.value, amount=old.amount
    )


def _same_month(kept_at: datetime, read_at: datetime) -> bool:
    """Whether a kept number was surely read in the month of ``read_at``, in UTC.

    A summary made on the 1st may hold numbers read just before midnight, so the 1st is never certain.
    """
    kept, read = kept_at.astimezone(UTC), read_at.astimezone(UTC)
    return kept.day > 1 and (kept.year, kept.month) == (read.year, read.month)


__all__ = ["Reading", "amount_of", "earlier_of", "number_id", "readings", "value_of"]
