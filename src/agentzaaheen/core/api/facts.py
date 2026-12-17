"""The dashboard's cards as plain text, for the chat model to answer from (F05).

The model sees exactly what the person sees on screen and nothing more: the
same numbers, the same "unknown"s with their reasons, the same sample tags.
Money is written from integer minor units with the currency's own number of
decimals, so the model never has to do that arithmetic itself.

Times are written to the minute, and a fresh card does not repeat when it was
last read ("data fresh" says it): the text then stays the same between
questions unless a number changed, so the model server can reuse what it has
already read (chat speed, 3 Dec 2026).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal

from agentzaaheen.core.api.views import (
    Card,
    Count,
    Entry,
    Metric,
    Money,
    Percent,
    ProjectDetail,
    ProjectSummary,
    Tone,
)
from agentzaaheen.core.metrics import Freshness

_ALERT = frozenset(
    {Tone.ALERT, Tone.WARN}
)  # what the page's "Open alerts" list shows (WorkspaceView ALERT_TONES)

# ISO 4217 currencies whose minor unit is not hundredths.
_DECIMALS: dict[str, int] = {
    **dict.fromkeys(("BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "PYG", "RWF", "UGX"), 0),
    **dict.fromkeys(("UYI", "VND", "VUV", "XAF", "XOF", "XPF"), 0),
    **dict.fromkeys(("BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"), 3),
}


def money_text(money: Money) -> str:
    """``USD 1240.00`` from 124000 minor units; ``JPY 500`` from 500."""
    places = _DECIMALS.get(money.currency, 2)
    amount = Decimal(money.minor).scaleb(-places)
    return f"{money.currency} {amount:.{places}f}"


def metric_text(metric: Metric) -> str:
    """One number as the chat model reads it: its value (or why it is unknown), then its detail."""
    value = metric.value
    if isinstance(value, Money):
        text = money_text(value)
    elif isinstance(value, Count):
        text = str(value.value)
    elif isinstance(value, Percent):
        text = f"{Decimal(value.basis_points).scaleb(-2):.2f}%"
    else:
        text = f"unknown ({value.reason})"
    return f"{text}; {metric.detail}" if metric.detail else text


def time_text(at: datetime) -> str:
    """``2026-10-18 12:00 UTC``: to the minute, in UTC."""
    return at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _entry(entry: Entry) -> str:
    when = f" [{time_text(entry.at)}]" if entry.at is not None else ""
    return f"  * ({entry.tone.value}){when} {entry.text}"


def _card(card: Card) -> list[str]:
    tag = "SAMPLE (made-up numbers)" if card.sample else "real"
    head = f"Card: {card.title} (source {card.source}; {tag}; data {card.freshness.value}"
    if card.freshness is not Freshness.FRESH:
        seen = time_text(card.last_success_at) if card.last_success_at is not None else "never"
        head += f"; last read {seen}"
    lines = [f"{head})"]
    lines += [f"  - {m.label}: {metric_text(m)}" for m in card.metrics]
    lines += [_entry(e) for e in card.entries]
    return lines


def card_facts(card: Card) -> str:
    """One card as plain text, exactly as the chat model would see it (an agent's connector read, F15)."""
    return "\n".join(_card(card))


def _project_line(project: ProjectSummary) -> str:
    tag = "; some SAMPLE data" if project.sample else ""
    return (
        f"Project: {project.name} ({project.summary}); health {project.health.value}; "
        f"{project.escalations} escalated for review{tag}"
    )


def _open_alerts(cards: Sequence[Card]) -> list[str]:
    """The page's "Open alerts" list: every card entry marked alert or needs-a-look, with its card.

    Said once, counted, so "how many alerts are open?" is answered from the same list the person sees
    (the small model guessed from scattered entries and the escalation count before, 17 Dec).
    """
    open_ = [
        f"  - {card.title}: {entry.text}" for card in cards for entry in card.entries if entry.tone in _ALERT
    ]
    return [f"Open alerts (as the page lists them): {len(open_) or 'none'}", *open_]


def project_facts(detail: ProjectDetail) -> str:
    """One project's cards, as the chat model's only source of facts."""
    lines = [_project_line(detail.project), *_open_alerts(detail.cards)]
    for card in detail.cards:
        lines += _card(card)
    return "\n".join(lines)


def portfolio_facts(projects: Sequence[ProjectSummary]) -> str:
    """The project list, for a question asked with no project open."""
    return "\n".join(_project_line(p) for p in projects) or "No projects."


def uses_sample(detail: ProjectDetail) -> bool:
    """Whether any card behind these facts is sample data."""
    return detail.project.sample or any(card.sample for card in detail.cards)
