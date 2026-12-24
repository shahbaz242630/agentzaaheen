"""This month's running totals, told apart from numbers that stand on their own.

A payment card shows some numbers "this month": they add up from the 1st and
start again at 0 on the next 1st. Read day by day, such a number always climbs
from 0, which says nothing about growth (seen live, 24 Dec 2026: "revenue
increased from 0"). So it is never given as a change between two days. What is
given instead is each month's total as last kept and, where the days allow, a
fair comparison: what came in during the last 7 days against the 7 days before.

A running total is known by its card's own words ("this month" in its label or
detail), so this holds for every payment service, for a later one, and for the
summaries kept before this was written.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, timedelta

from agentzaaheen.core.api.facts import metric_text, money_text
from agentzaaheen.core.api.views import Count, Metric, Money

_WORDS = "this month"
WEEK = timedelta(days=7)
HEAD = (
    "Running totals: each starts again at 0 on the 1st of the month and adds up from there. "
    "Climbing from 0 is not growth: never say one rose, grew or fell between two days or two months."
)


def is_running_total(metric: Metric) -> bool:
    """Whether the number adds up over the month (its card says "this month")."""
    return isinstance(metric.value, Money | Count) and _WORDS in f"{metric.label} {metric.detail}".casefold()


def since_first(metric: Metric, day: date) -> str:
    """What stands after a day's running total: since when it adds up; "" for any other number."""
    return f" (running total since {day.replace(day=1).isoformat()})" if is_running_total(metric) else ""


def _amount(metric: Metric) -> tuple[str, int] | None:
    """What the number counts in (its currency, or "") and how much."""
    value = metric.value
    if isinstance(value, Money):
        return value.currency, value.minor
    return ("", value.value) if isinstance(value, Count) else None


def _plain(metric: Metric) -> str:
    return metric_text(metric.model_copy(update={"detail": None}))


def _came_in(kept: Mapping[date, Metric], first: date, last: date) -> tuple[str, str] | None:
    """What was added from ``first`` to ``last`` (its unit and words); ``None``: not known, or two months."""
    if (first.year, first.month) != (last.year, last.month) or first not in kept or last not in kept:
        return None
    start, end = _amount(kept[first]), _amount(kept[last])
    if start is None or end is None or start[0] != end[0]:
        return None
    unit, added = end[0], end[1] - start[1]
    return unit, money_text(Money(minor=added, currency=unit)) if unit else str(added)


def running_line(seen: Sequence[tuple[date, Metric]]) -> str:
    """One running total over the days it was kept, oldest first: each month's own, then week against week."""
    months: dict[tuple[int, int], tuple[date, Metric]] = {}
    for day, metric in seen:
        months[(day.year, day.month)] = (day, metric)
    totals = "; ".join(f"{day:%B %Y} up to {day.isoformat()}: {_plain(m)}" for day, m in months.values())
    kept = dict(seen)
    last = seen[-1][0]
    now, before = _came_in(kept, last - WEEK, last), _came_in(kept, last - 2 * WEEK, last - WEEK)
    fair = (
        f"Fair to compare: {now[1]} came in during the 7 days to {last.isoformat()}, and {before[1]} during "
        "the 7 days before that"
        if now is not None and before is not None and now[0] == before[0]
        else "There are not enough days in this month yet for a fair comparison"
    )
    return f"{seen[-1][1].label}: {totals}. {fair}."


def running_lines(days: Sequence[tuple[date, Sequence[Metric]]]) -> list[str]:
    """The running totals of the newest day read, with how to read them; nothing when it has none."""
    said = [
        running_line([(day, m) for day, metrics in days for m in metrics if _same(m, newest)])
        for newest in (days[-1][1] if days else ())
        if is_running_total(newest)
    ]
    return [HEAD, *(f"- {line}" for line in said)] if said else []


def _same(metric: Metric, newest: Metric) -> bool:
    return metric.label == newest.label and is_running_total(metric)


__all__ = ["HEAD", "is_running_total", "running_line", "running_lines", "since_first"]
