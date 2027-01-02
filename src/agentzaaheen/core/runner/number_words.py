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

**No word of anybody else is repeated.** What the run is told holds our own names only (:data:`LABELS`, our
services, the trend words here): it stands outside the fence around a tool's answer.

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
# What an answer of ours counts, several words of which also name other things: see _LIMIT.
_COUNTED = (
    r"\b(?:revenue|mrr|sales|income|subscribers|subscriptions|customers|users|sign-?ups|usage|requests|traffic"
    r"|disk|storage|bandwidth|delivery|open issues|(?:open )?pull requests|costs|spending|bills?)\b"
    r"(?!(?:\s\w{1,12})?\s(?:limit|timeout|quota|gate|size|page|screen|form|text|chart|service)s?\b)"
)
_IS = (
    r"(?::|\b(?:is|are|remains?|remained|stays?|stayed|keeps?|looks?|holds?|held|still|been|being)\b)"
    r"\s(?:\w{2,12}ly\s|very\s|still\s|also\s|now\s|on the\s)?"
)
_MOVES = r"growing|rising|falling|climbing|declining|shrinking|increasing|decreasing"
# What may follow such a word when it is the whole claim: "stable at 13", "rose to 40", "growing." An object
# or a purpose after it is another sentence: "increasing the timeout", "falling back to", "stable version 4".
_ENDS = (
    r"\b(?=[\s*_]{0,4}(?:$|[.,;:!?()\[\]\u2013\u2014]|-\s)|\s(?:at|with|from|since|by|and|but|this|last|today"
    r"|now|again|during|between|compared|overall|too|faster|fast|a lot|\w{2,12}ly|day by day|each|every"
    r"|over (?:the|time)|in (?:the (?:last|past)|\d{4}|december|january))\b"
    r"|\sfor \d|\sto (?:\w{4,6} |[A-Z]{3}\s?|[$\u20ac\u00a3])?\d)"
)
_TREND = re.compile(
    rf"{_COUNTED}[^\n]{{0,60}}?{_IS}(?:stable|steady|trending|rise|{_MOVES}){_ENDS}"
    rf"|^[\s*_#>-]{{0,12}}(?:trend|stable|steady|{_MOVES})[*_]{{0,2}}:"
    r"|\b(?:steady|stable|rising|falling|clear|strong|growing|growth|upward|downward|positive|negative)\s"
    rf"trend{_ENDS}|\btrend (?:in|of|for)\b"
    rf"|\b(?:shows?|steady|strong|clear|continued|healthy|slow|rapid|usage|revenue)\sgrowth{_ENDS}"
    rf"|\bsteadily{_ENDS}",
    re.IGNORECASE,
)
_ANY_COUNTED = re.compile(rf"{_COUNTED}|\b(?:database|backend|supabase)\b", re.IGNORECASE)
_WORD = re.compile(rf"\b(?:trend(?:ing)?|growth|stable|steady|steadily|rise|{_MOVES})\b", re.IGNORECASE)
_QUOTED = re.compile(r"\"[^\"\n]{1,200}\"|\u201c[^\u201d\n]{1,200}\u201d|`[^`\n]{1,200}`")  # a title, code
_HEDGED = re.compile(  # denied, asked or supposed
    r"\b(?:not|no|nothing|none|never|cannot|without|whether|if|unless|until|would|should|could|might|goals?|aims?|targets?|forecast|expect\w{0,3}|(?-i:may)"
    r"|unknown|unconfirmed)\b|n['\u2019]t\b",
    re.IGNORECASE,
)
_FEW = re.compile(  # it says itself that the readings are few
    r"\btoo (?:few|little|early|short)\b|\bnot enough\b"
    r"|\b(?:only|just|a single|single)\s(?:\w+\s){0,2}(?:readings?|days?|counts?|data points?)\b"
    r"|\b(?:one|two|1|2)\s(?:\w+\s){0,2}(?:readings?|data points?)\b"
    r"|\b\d{1,3}\s(?:daily |dated )?readings\b",  # or how many it has
    re.IGNORECASE,
)
_GREW = re.compile(
    rf"(?:{_COUNTED}|\b(?:database|backend|supabase)\b(?!\s(?:limit|timeout|quota|size)s?\b))[^\n]{{0,60}}?"
    r"\b(?:grew|grown|rose|risen|climbed|jumped|went up|gone up|growing|rising|climbing"
    r"|(?<!was )(?<!were )(?<!been )(?<!be )increased|(?:is|are|keeps?) increasing)"
    rf"{_ENDS}",
    re.IGNORECASE,
)
_REASON = re.compile(
    r"\b(?:because|due to|caus\w{1,4}|reasons?|why|driven by|comes? from|came from|expla\w{2,7}|owing to"
    r"|thanks to|result of)\b",
    re.IGNORECASE,
)
_WHY = re.compile(r"\bwhy\b", re.IGNORECASE)
# The names of the cards' numbers (core.api.code, backend, revenue). Only these are ever said to the run as
# ours: a tool's answer also holds what people wrote, and no word of theirs may come back in our voice.
LABELS = frozenset(
    {
        "Open issues", "Open pull requests", "Failing workflows", "Services healthy", "Disk used",
        "API requests (24h)", "MRR", "Active subscribers", "Trials", "Failed payments", "Refunds",
        "Revenue this month", "Revenue excl. tax", "Refunds this month", "Failed payments this month",
    }
)  # fmt: skip
_LABEL = "|".join(re.escape(label) for label in sorted(LABELS, key=len, reverse=True))
# What our own tools write of a number or a service they could not give (core.api.facts, connector_reads).
_UNKNOWN = re.compile(
    rf"^  - ((?:{_LABEL})(?: \([A-Z]{{3}}\))?): unknown \((?!revenue\.not_given\))[a-z0-9_.]{{1,80}}\)",
    re.MULTILINE,
)
_GONE = re.compile(
    rf"^({'|'.join(_OURS)}) is (?:not connected to this app for|connected, but)\b", re.MULTILINE
)
# The head of a pull request or a file, which people wrote: such an answer is never searched.
_WRITTEN = re.compile(r"^Project: [^\n]{1,300}?\), (?:pull request #\d|file )", re.MULTILINE)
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
    """What a sentence of ``line`` states by ``pattern``, not one it denies, supposes or quotes; or ""."""
    for sentence in _SENTENCE.split(_QUOTED.sub(" ", line)):
        found = pattern.search(sentence)
        if found is not None and _ANY_COUNTED.search(sentence) and not _HEDGED.search(sentence):
            return found[0]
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
            return str(_WORD.findall(word)[-1]).lower()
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
        if tool in SERVICES and _WRITTEN.search(text):  # all of it: what stands beside it costs one question
            continue
        mine = _PAYMENTS if tool == REVENUE_READ else (SERVICES[tool],)
        gone = [name for name in _GONE.findall(text) if name in mine]
        found.update(dict.fromkeys([*gone, *_UNKNOWN.findall(text)]))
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
    revenue = shown.get(REVENUE_READ, "")
    paid = {name for name in _ANSWERED.findall(revenue) if name in _PAYMENTS}
    about = {name for name in _PAYMENTS if re.search(rf"\b{name}\b", f"{revenue}\n{text}", re.IGNORECASE)}
    names = {tool: name for tool, name in SERVICES.items() if tool in shown}
    if len(paid) == 1 and about == paid:  # with another one in sight, only the writer knows which is meant
        names[REVENUE_READ] = next(iter(paid))

    def service(found: re.Match[str]) -> str:
        tools = re.findall(_TOOL, found[1])
        if not all(tool in names for tool in tools):
            return found[0]
        return f"({', '.join(dict.fromkeys(names[tool] for tool in tools))})"

    return _PLACE.sub(service, text)


__all__ = ["asks", "bare_rise", "named", "notes", "thin_trend", "unsaid"]
