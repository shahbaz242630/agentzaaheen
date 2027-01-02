"""What an answer over a project's own numbers says beyond what its readings can carry (2 Jan 2027).

Seen on live nights: "a clear trend" over two readings, "delivery is stable" from one count, "usage grew"
without from what to what, and nothing on a number the tool had called unknown. Code knows how many days each
source gave numbers for (:mod:`~agentzaaheen.core.sdk.day_cover`) and which numbers came back unknown, so it
looks here and the run is asked once (:func:`asks`). The same for every agent that can read such numbers.

- **A trend needs three readings.** A line with a figure that says "trend", "stable" or "rising" rests on a
  source read day by day with at least :data:`ENOUGH` days, gives that many dates itself, or its finding says
  that the readings are few. A source that is never read day by day (GitHub) has one reading: now.
- **A rise says from what to what**, and why, or that the reason is unknown, when the task asks why.
- **What came back unknown is said**, by any word for it.

One thing is only tidied (:func:`named`): a place written as a tool's name, ``(supabase.read)``, becomes the
service's own, ``(Supabase)``, when that tool answered and only one service can be meant.

These read words, not meaning. A line that names a place we do not know the days of is let be.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence

from agentzaaheen.core.runner.source_prices import MARKER
from agentzaaheen.core.sdk.day_cover import DayCover
from agentzaaheen.core.sdk.revenue import PAYMENT_SERVICES, REVENUE_READ

ENOUGH = 3  # readings a trend rests on at least
MAX_NAMED = 3  # of the numbers that came back unknown, named when asked
BY_DAY = (REVENUE_READ, "supabase.read", "paddle.read")  # tools that give each day's numbers, when asked
SERVICES: Mapping[str, str] = {"github.read": "GitHub", "supabase.read": "Supabase", "paddle.read": "Paddle"}
_PAYMENTS = tuple(service.name for service in PAYMENT_SERVICES)
_OURS = tuple(dict.fromkeys((*SERVICES.values(), *_PAYMENTS)))
_KNOWN = frozenset({*SERVICES, REVENUE_READ, "findings.read"})

_SENTENCE = re.compile(r"(?<=[.!?;])\s+")
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]{0,6}"
_DATE = re.compile(
    rf"\b\d{{4}}-\d{{2}}-\d{{2}}\b|\b\d{{1,2}}(?:st|nd|rd|th)?\s{_MONTH}\b(?:,?\s\d{{4}}\b)?"
    rf"|\b{_MONTH}\s\d{{1,2}}(?:st|nd|rd|th)?\b(?:,?\s\d{{4}}\b)?",
    re.IGNORECASE,
)
_FACTS = re.compile(r"\(facts, [\d-]{10}\)", re.IGNORECASE)  # a place, whose date is no reading's
_NO_FIGURE = re.compile(  # a list's own number, a time, a span, an issue's number
    r"^\s*\d{1,2}[.)]\s|\b\d{1,2}:\d{2}\b|#\d+|\b\d+[- ]?(?:minutes?|hours?|h|days?|weeks?|months?|years?)\b",
    re.IGNORECASE,
)
_FIGURE = re.compile(r"\d[\d.,]*")
_TREND = re.compile(
    r"\b(?:trend(?:s|ing)?|growth(?!\s(?:plan|tier|package))|growing|stable|steady|steadily|stabili[sz]\w+"
    r"|rising|falling|climbing|declining|shrinking|increasing|decreasing|on the rise)\b",
    re.IGNORECASE,
)
_HEDGED = re.compile(  # denied, asked or supposed
    r"\b(?:not|no|nothing|none|never|cannot|without|whether|if|unless|until|would|could|might|(?-i:may)"
    r"|unknown|unconfirmed)\b|n['\u2019]t\b",
    re.IGNORECASE,
)
_FEW = re.compile(  # it says itself that the readings are few
    r"\btoo (?:few|little|early|short)\b|\bnot enough\b"
    r"|\b(?:only|just|a single|single)\s(?:\w+\s){0,2}(?:readings?|days?|counts?|data points?)\b"
    r"|\b(?:one|two|1|2)\s(?:\w+\s){0,2}(?:readings?|data points?)\b",
    re.IGNORECASE,
)
_GREW = re.compile(
    r"\b(?:grew|grown|rose|risen|increased|climbed|jumped|went up|gone up|growing|rising|climbing"
    r"|increasing)\b",
    re.IGNORECASE,
)
_REASON = re.compile(
    r"\b(?:because|due to|caus\w{1,4}|reasons?|why|driven by|comes? from|came from|expla\w{2,7}|owing to"
    r"|thanks to|result of)\b",
    re.IGNORECASE,
)
_WHY = re.compile(r"\bwhy\b", re.IGNORECASE)
# What our own tools write of a number or a service they could not give (core.api.facts, connector_reads).
_UNKNOWN = re.compile(r"^  - ([^:\n]{1,60}): unknown \((?!revenue\.not_given\))", re.MULTILINE)
_GONE = re.compile(r"^([^\n.,:]{1,40}) is (?:not connected to this app for|connected, but)\b", re.MULTILINE)
_NO_PAYMENTS = re.compile(r"^No payment service is connected to this app\b", re.MULTILINE)
_SAYS_UNKNOWN = re.compile(
    r"\b(?:unknown|unavailable|unread|missing|cannot|could not|not (?:\w+ )?(?:known|available|connected|read"
    r"|given|shown|measured))\b|\b(?:can|could|is|are)n['\u2019]t\b|\bno payment service\b"
    r"|\bno (?:\w+ ){0,2}(?:data|numbers?|figures?|information|access|connection|readings?)\b",
    re.IGNORECASE,
)
_ANSWERED = re.compile(r"^(?:From |Project: [^\n]{1,100}?, )(\w{2,20})(?::$| totals as )", re.MULTILINE)
_TOOL = r"[a-z]{2,20}\.read"
_PLACE = re.compile(rf"\(({_TOOL}(?:(?:, | and | & ){_TOOL}){{0,5}})\)")


def _by_day(covers: Iterable[DayCover]) -> dict[str, int]:
    """Each source read day by day, and for how many days it had numbers at most."""
    days: dict[str, int] = {}
    for cover in covers:
        days[cover.source.casefold()] = max(cover.days, days.get(cover.source.casefold(), 0))
    return days


def _figures(line: str) -> int:
    return len(_FIGURE.findall(_NO_FIGURE.sub(" ", _DATE.sub(" ", line))))


def _says(line: str, pattern: re.Pattern[str]) -> str:
    """The word of ``pattern`` that a sentence of ``line`` states, not one it denies or supposes; or ""."""
    for sentence in _SENTENCE.split(line):
        found = pattern.search(sentence)
        if found is not None and not _HEDGED.search(sentence):
            return found[0].lower()
    return ""


def _readings(line: str, days: Mapping[str, int], *, others: bool) -> int:
    """How many dated readings ``line`` can rest on; :data:`ENOUGH` when that is not known."""
    said = _FACTS.sub(" ", line).casefold()
    dates = set(_DATE.findall(said))
    mine = len(dates) + (1 if re.search(r"\b(?:today|now)\b", said) else 0)
    places = [name for name in map(str.casefold, _OURS) if re.search(rf"\b{name}\b", said)]
    if not places and (others or re.search(r"\bteam\b", said)):
        return ENOUGH
    return max(mine, *(days.get(name, 1) for name in places or days), 1)


def thin_trend(body: str, read: Collection[str], covers: Iterable[DayCover]) -> str:
    """The word by which ``body`` makes a trend of fewer than :data:`ENOUGH` readings; or ""."""
    if _FEW.search(body):
        return ""
    days, others = _by_day(covers), bool(set(read) - _KNOWN)
    for line in body.splitlines():
        word = "" if MARKER.search(line) or not _figures(line) else _says(line, _TREND)
        if word and _readings(line, days, others=others) < ENOUGH:
            return word
    return ""


def bare_rise(body: str, *, why: bool) -> tuple[bool, bool]:
    """(a rise is told without two numbers, a rise is told without a reason though the task asks why)."""
    rises = [line for line in body.splitlines() if not MARKER.search(line) and _says(line, _GREW)]
    return any(_figures(line) < 2 for line in rises), why and bool(rises) and not _REASON.search(body)


def unsaid(bodies: Sequence[str], shown: Mapping[str, str]) -> tuple[str, ...]:
    """What the project's own number tools called unknown, when no finding says that anything is."""
    if any(_SAYS_UNKNOWN.search(body) for body in bodies):
        return ()
    found: dict[str, None] = {}
    for tool in (*SERVICES, REVENUE_READ):
        text = shown.get(tool, "")
        found.update(dict.fromkeys([*_GONE.findall(text), *_UNKNOWN.findall(text)]))
        if _NO_PAYMENTS.search(text):
            found["revenue (no payment service is connected)"] = None
    return tuple(found)[:MAX_NAMED]


def asks(  # noqa: PLR0913  # the answer, and what its run could read and did
    bodies: Sequence[str],
    *,
    task: str,
    tools: Collection[str],
    read: Collection[str],
    shown: Mapping[str, str],
    covers: Sequence[DayCover],
) -> list[str]:
    """What the run is told of its numbers, a sentence or two each; nothing for one without such tools."""
    by_day = [tool for tool in BY_DAY if tool in tools]
    if not by_day or not read:
        return []
    said = []
    if word := next(filter(None, (thin_trend(body, read, covers) for body in bodies)), ""):
        said.append(
            f'You say "{word}", but what you read holds fewer than {ENOUGH} dated readings of that number. '
            "Give the readings you have with their dates, and say that they are too few to show a trend."
        )
    rises = [bare_rise(body, why=_WHY.search(task) is not None) for body in bodies]
    if any(bare for bare, _ in rises):
        said.append(
            "You say that something rose, but not from what to what. Name the service and the number, and "
            "give both readings with their dates."
        )
    if any(no_reason for _, no_reason in rises):
        said.append(
            "The task asks why. Give the reason only if a tool showed it; if none did, write that the reason "
            "is unknown and what would show it."
        )
    if missing := unsaid(bodies, shown):
        said.append(
            f"Your tools could not give everything: {', '.join(missing)}. Say what is not known, and why, as "
            "the tool put it."
        )
    return said


def notes(body: str, tools: Collection[str], read: Collection[str], covers: Sequence[DayCover]) -> list[str]:
    """The note on a finding that still makes a trend of too few readings."""
    if not set(BY_DAY) & set(tools) or not (word := thin_trend(body, read, covers)):
        return []
    return [f'It says "{word}" over fewer than {ENOUGH} dated readings: that shows no trend.']


def named(text: str, shown: Mapping[str, str]) -> str:
    """``text`` with a place written as a tool's name given the service's own; no word of a claim changes."""
    paid = {name for name in _ANSWERED.findall(shown.get(REVENUE_READ, "")) if name in _PAYMENTS}
    names = {tool: name for tool, name in SERVICES.items() if tool in shown}
    if len(paid) == 1:  # of two services, only the writer knows which one is meant
        names[REVENUE_READ] = next(iter(paid))

    def service(found: re.Match[str]) -> str:
        tools = re.findall(_TOOL, found[1])
        if not all(tool in names for tool in tools):
            return found[0]
        return f"({', '.join(dict.fromkeys(names[tool] for tool in tools))})"

    return _PLACE.sub(service, text)


__all__ = ["asks", "bare_rise", "named", "notes", "thin_trend", "unsaid"]
