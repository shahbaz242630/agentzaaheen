"""Whether an answer says where its own numbers came from, and what a change started from.

A web claim carries a source number (``[1]``). A number read with a tool (a payment system, a code
host, the team's findings) has no link, so before this an answer over four tools ended with one
line naming all four, and "a 100% increase" could leave out the number it grew from (seen live
23 Dec 2026). Two checks, the same for every agent, tool and workspace:

- **Which tool.** With two or more places read, a line with a figure names the place it came from
  (``(Paddle)`` for ``paddle.read``, "the team" for the team's findings), or stands under a heading
  that does. With one place read there is nothing to mix up, so nothing is asked.
  ``revenue.read`` answers from the payment services a project connected, so there the place is the
  service's own name (``(Stripe)``), never just "revenue".
- **From what.** A sentence that gives a change ("up 20%", "doubled") gives the number it started
  from, there or in the sentence before.

A line with source numbers is left to the citation checks. Dates, times, spans ("30 days"),
versions, issue numbers and code are not figures. A number of the project's fact sheet is named
``(facts, 2026-12-31)``, with that sheet's own day: only for a run that was given one.
These read words only: a wrong tool named for a number is not noticed here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from agentzaaheen.core.runner.source_prices import MARKER
from agentzaaheen.core.sdk.revenue import PAYMENT_SERVICES, REVENUE_READ

_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_NOT_FIGURES = re.compile(
    r"`[^`\n]*`"  # code
    r"|\b\d{4}-\d{2}(?:-\d{2})?(?:[T ]\d{2}:\d{2}(?::\d{2})?)?"  # 2026-12-01, with a time
    rf"|\b\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH}(?:,?\s+\d{{4}})?\b"  # 22 December 2026
    rf"|\b{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?\b(?:,?\s+\d{{4}}\b)?"  # Dec 22, 2026
    rf"|\b{_MONTH}\s+\d{{4}}\b"  # December 2026
    r"|\b\d{1,2}:\d{2}(?::\d{2})?\b"  # 08:10
    r"|\bv?\d+(?:\.\d+){2,}\b|\bv\d+(?:\.\d+)*\b"  # 4.39.7, v2
    r"|#\d+"  # issue 12
    r"|\b\d+[- ]?(?:minutes?|mins?|hours?|hrs?|h|days?|weeks?|months?|years?)\b",
    re.IGNORECASE,
)


def _names_facts(line: str, day: str) -> bool:
    """Whether ``line`` names the fact sheet of ``day``, exactly as the run was told to write it."""
    return bool(day) and re.search(rf"\(facts,\s*{re.escape(day)}\)", line, re.IGNORECASE) is not None


_LIST_MARK = re.compile(r"^\s*(?:[-*•]|\d{1,2}[.)])\s+")
_HEADING = re.compile(r"^\s*#{1,6}\s|:\W*$")
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_CHANGE = re.compile(
    r"\d\s?%\s+(?:\w+\s+){0,2}(?:increase|decrease|growth|rise|drop|fall|decline|jump|gain|more|less|higher|lower)\b"
    r"|\b(?:increase[sd]?|decrease[sd]?|grew|grown|growth|rose|risen|dropped|fell|fallen|declined|down|up)\b"
    r"\s+(?:by\s+|of\s+)?(?:about\s+|over\s+|nearly\s+)?\d[\d.,]*\s?%"
    r"|\b(?:doubled|tripled|halved)\b",
    re.IGNORECASE,
)
# "Uptime target: up 99.91% over 28 days" is how long it was up, not a change.
_UPTIME = re.compile(r"uptime|availab|online|target", re.IGNORECASE)
_WAS_UP = re.compile(r"\bup\s+9\d(?:\.\d+)?\s?%", re.IGNORECASE)
_AMOUNT = r"(?:[A-Z]{3}\s?|[$€£]\s?)?\d"
# "from USD 5.00", "was 1", "5 to 10", "1 -> 2"
_START = re.compile(
    rf"\b(?:from|was|were|started\s+(?:at|with))\s+(?:only\s+|just\s+|about\s+)?{_AMOUNT}[\d.,]*(?!\s?%\s+(?:in|de)crease)"
    rf"|\d\s*(?:\w+\s+)?(?:to|→|->)\s*{_AMOUNT}"
)
_OF_BRIEF = re.compile(
    r"\((?:the )?project(?:'s)? brief\)", re.IGNORECASE
)  # the owner's own words: a place too
# Places whose name in an answer is another word than the tool's own.
_WORDS = {"findings": "team"}
# What ``revenue.read`` read. An answer names the service itself; no custom server can have this name.
_PAYMENTS = "payment service"
_SERVICES = tuple(service.name.lower() for service in PAYMENT_SERVICES)


def place(tool: str) -> str:
    """The word an answer names ``tool`` by: ``paddle`` for ``paddle.read``, the server for a custom one."""
    if tool == REVENUE_READ:
        return _PAYMENTS
    parts = tool.split(".")
    name = parts[1] if parts[0] == "mcp" and len(parts) > 1 else parts[0]
    return _WORDS.get(name, name)


def places(read: Iterable[str]) -> tuple[str, ...]:
    """The different places a run read, in order."""
    return tuple(dict.fromkeys(place(tool) for tool in read))


def _names(line: str, known: Sequence[str]) -> bool:
    said = line.lower().replace("_", " ")
    words = [w for word in known for w in (_SERVICES if word == _PAYMENTS else (word,))]
    return any(re.search(rf"\b{re.escape(word.replace('_', ' '))}\b", said) for word in words)


def _asked(place_read: str) -> str:
    """How the run is told to write a place, in brackets."""
    if place_read == _PAYMENTS:
        return f"(the payment service {REVENUE_READ} named, like {PAYMENT_SERVICES[0].name})"
    return f"({'the team' if place_read == 'team' else place_read})"


def _beside_team(line: str, known: Sequence[str]) -> str:
    """The part of ``line`` whose figures still need a place: "" when the line names one.

    "The team" is also an everyday word, so it speaks only for its own sentence: "Sales are at 40. The
    team saw nothing new." does not say where the 40 came from (seen live 22 Dec 2026).
    """
    if _names(line, [word for word in known if word != "team"]):
        return ""
    if "team" not in known:
        return line
    return " ".join(s for s in _SENTENCE.split(line) if not _names(s, ("team",)))


def _figures(text: str) -> str:
    return _NOT_FIGURES.sub(" ", _LIST_MARK.sub("", text))


def unplaced(body: str, read: Iterable[str], *, facts: str = "") -> int:
    """How many lines with a figure do not say which of the places read it came from.

    ``facts``: the day of the fact sheet the run was given ("" for none): a line may name that as its place.
    """
    known = places(read)
    if len(known) < 2 or known == ("web",):  # one place: nothing to mix up
        return 0
    missing, under = 0, False
    for line in body.splitlines():
        if not line.strip():
            continue
        by_facts = _names_facts(line, facts)
        named = by_facts or _names(line, known)
        if _HEADING.search(line):
            under = named
        placed = under or by_facts or _OF_BRIEF.search(line) is not None
        if not placed and not MARKER.search(line) and re.search(r"\d", _figures(_beside_team(line, known))):
            missing += 1
    return missing


def unstarted_changes(body: str) -> int:
    """How many changes ("a 100% increase") are given without the number they started from."""
    missing = 0
    for line in body.splitlines():
        before = ""
        for sentence in _SENTENCE.split(line):
            plain = _figures(sentence)
            if _UPTIME.search(sentence):
                plain = _WAS_UP.sub(" ", plain)
            if (
                _CHANGE.search(plain)
                and not MARKER.search(sentence)
                and not _START.search(plain)
                and not _START.search(before)
            ):
                missing += 1
            before = plain
    return missing


def faults(bodies: Sequence[str], read: Sequence[str], *, facts: str = "") -> tuple[bool, bool]:
    """(some figure names no place, some change has no start) over an answer's findings."""
    if set(places(read)) <= {"web"}:  # nothing of its own read: a web claim has its source number
        return False, False
    return any(unplaced(b, read, facts=facts) for b in bodies), any(unstarted_changes(b) for b in bodies)


def ask(found: tuple[bool, bool], read: Sequence[str], *, facts: str = "") -> str:
    """What the run is told, once; "" when nothing is missing."""
    no_place, no_start = found
    words = []
    if no_place:
        named = ", ".join(_asked(p) for p in places(read))
        named += f", (facts, {facts})" if facts else ""
        words.append(
            "Some numbers do not say where they came from. End each line that has numbers with the place "
            f"they came from, in brackets: {named}."
        )
    if no_start:
        words.append(
            "A change is given without the number it started from. Write both numbers with their dates: "
            '"from 4 on the first date to 8 on the second", not only "a 100% increase".'
        )
    if not words:
        return ""
    words.append(
        "Give the whole answer again with this added and everything else kept. Use only numbers the tools "
        "gave you; if one is not known, say so."
    )
    return " ".join(words)


def notes(found: tuple[bool, bool]) -> tuple[str, ...]:
    """The plain notes on an answer that still leaves it out."""
    no_place, no_start = found
    return (
        *(("Some numbers do not say which source they came from.",) if no_place else ()),
        *(("A change is given without the number it started from.",) if no_start else ()),
    )
