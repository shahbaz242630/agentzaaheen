"""Which figures of an answer a tool really gave in its run, and how many calls the run made (2 Jan 2027).

The Board's reviewer was told which tools answered, never what they said. So a number newer than the day's
fact sheet looked made up to it, and it sent right work back (seen live 1 Jan 2027). Sending it the answers
would send far more to a cloud model than the result itself. Instead code compares, and keeps with the
finding only **the result's own figures** that stand in a tool's answer too (:func:`figure_marks`), and how
many of its calls the run made (:func:`calls_mark`).

The other way round too: a figure that stands in nothing the run was shown is named (:func:`unseen_marks`).
Without that the list above lent its weight to a wrong number beside it (trial with the real reviewer).

Only that a figure stands there is known, not that the result uses it rightly: that stays the reviewer's.
A figure of one digit is left out, as it stands in nearly every answer; so are dates, issue numbers, source
numbers and names with digits in them, like a commit's.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping
from decimal import Decimal, InvalidOperation
from uuid import UUID

FIGURES = "figures:"
UNSEEN = "unseen:"
KEPT = "kept:"
TEAM = "team:"
FOUND = "found:"
CALLS = "calls:"
MAX_MARK = 128  # an evidence entry's size
MAX_FOUND = 36  # findings kept with one result: three to an entry
MAX_FIGURES = 60  # of one tool kept with one finding
MAX_DIGITS = 24  # of one figure: a longer row of digits is no number anybody reads
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_DAY = r"(?:0?[1-9]|[12]\d|3[01])"
_NOT_FIGURES = re.compile(
    r"\b\d{4}-\d{2}(?:-\d{2})?(?=T\d{2}:|\b)T?"  # a date, and the T before its time
    rf"|\b{_DAY}(?:st|nd|rd|th)?\s+{_MONTH}(?:,?\s+\d{{4}})?\b"  # 22 December 2026
    rf"|\b{_MONTH}\s+{_DAY}(?:st|nd|rd|th)?\b(?:,?\s+\d{{4}}\b)?"  # Dec 22, 2026
    r"|\[\d{1,2}(?:\s*,\s*\d{1,2})*\]"  # a source number
    r"|#\d+",
    re.IGNORECASE,
)
_TIME = r"\d{1,2}:\d{2}(?=(?::\d{2}(?:\.\d+)?)?Z?(?![\w:]))"
_NUMBER = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\d,]|\.\d)|\d+(?:\.\d+)*"
_TOKEN = re.compile(rf"(?<![\w.:])(?<!\w-)(?:{_TIME}|(?:{_NUMBER})(?!\w|:\d|\.\d)\s?%?)")
_SPACED = re.compile(
    r"(?<![\d.,])\d{1,3}(?:[ \u00a0\u202f]\d{3}){1,5}(?![ \u00a0\u202f]?[\d.,]{0,20}\d)"
)  # 1 200
# What a tool showed is read far more widely: "orders":412, +45/-12, 45ms, v4.13.1, 1.5k.
_ANY = re.compile(r"(?<![\d.])\d+(?:\.\d+)*")
_ANY_TIME = re.compile(r"(?<!\d)\d{1,2}:\d{2}(?!\d)")
_THOUSANDS = re.compile(r"(?<![\d.,])\d{1,3}(?:,\d{3})+(?:\.\d+)?(?!\d)")
_SCALE = re.compile(
    r"(?<![\w.,])(\d[\d,]{0,15}(?:\.\d{1,6})?)\s?"
    r"(?:([kK]|[Tt]housand)|(M|[Mm]illion|mn)|([Bb]illion|[Bb]n))(?![\w])"
)
_ISO_DATE = re.compile(r"\b(\d{4})-\d{2}-\d{2}")
# No space between them, so that a row of figures is never read as the number of a card.
_KEPT = re.compile(r"[\d.:]+%?(?:\|[\d.:]+%?)*")
_ROLE = re.compile(r"[a-z][a-z0-9]{0,24}(?:-[a-z0-9]{1,24}){0,3}")
_ID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_IDS = re.compile(rf"{_ID}(?:\|{_ID}){{0,2}}")
_MADE = re.compile(r"(\d{1,3})/(\d{1,3})")


def scaled(text: str) -> str:
    """``text`` with "12k" and "1.5 million" written out: a figure is its whole value, never the 12 alone."""

    def full(found: re.Match[str]) -> str:
        times = 1_000 if found[2] else 1_000_000 if found[3] else 1_000_000_000
        return f" {_plain(str(Decimal(found[1].replace(',', '')) * times))} "

    return _SCALE.sub(full, text)


def figures(text: str) -> dict[str, str]:
    """Each figure an answer states: its plain value (``1,200.50`` is ``1200.5``), and how it is shown."""
    found: dict[str, str] = {}
    joined = _SPACED.sub(lambda m: re.sub(r"\s", "", m[0]), _NOT_FIGURES.sub(" ", scaled(text)))
    for match in _TOKEN.finditer(joined):
        shown = re.sub(r"[\s,]", "", match[0])
        if 1 < sum(c.isdigit() for c in shown) <= MAX_DIGITS:
            found.setdefault(_plain(shown.rstrip("%")), shown)
    return found


def _plain(text: str) -> str:
    if ":" in text:  # a time of day: 08:05
        return text.zfill(5)
    try:
        return f"{Decimal(text).normalize():f}"
    except InvalidOperation:  # 4.13.1, a version: as written
        return text


def _shown(text: str) -> set[str]:
    """Every number that can be read in what a run was shown, however it is written there.

    Wider than :func:`figures` on purpose: to miss one here calls a true figure unsupported. Only a day's own
    date is left out, or its parts would stand for any 12 or 31.
    """
    plain = scaled(_ISO_DATE.sub(r" \1 ", text))  # of a day's date, only the year stands alone
    found = {_plain(n) for n in _ANY.findall(plain) if len(n) <= MAX_DIGITS}
    found |= {_plain(re.sub(r"[,\s]", "", m[0])) for one in (_THOUSANDS, _SPACED) for m in one.finditer(plain)
              if len(m[0]) <= MAX_DIGITS}  # fmt: skip
    found |= {_plain(n) for n in _ANY_TIME.findall(plain)}
    return found


def _rounded(value: str, known: Collection[str]) -> bool:
    """Whether ``value`` is a longer number of ``known``, rounded."""
    try:
        said = Decimal(value)
    except InvalidOperation:  # a time, a version
        return False
    places = len(value.partition(".")[2])
    half = Decimal(5).scaleb(-places - 1)
    return any(
        len(k.partition(".")[2]) > places and abs(Decimal(k) - said) <= half
        for k in known
        if k.count(".") == 1
    )


def figure_marks(answer: str, read: Mapping[str, str]) -> tuple[str, ...]:
    """The evidence entries of ``answer``'s figures that stand in what each tool of ``read`` answered."""
    mine = figures(answer)
    marks: list[str] = []
    for tool, said in read.items():
        theirs = _shown(said)
        marks += _entries(
            f"{FIGURES}{tool[:80].rstrip('.')}:", [shown for value, shown in mine.items() if value in theirs]
        )
    return tuple(marks)


def unseen_marks(answer: str, shown: Iterable[str], sent_back: str = "") -> tuple[str, ...]:
    """The evidence entries of ``answer``'s figures that stand in nothing the run was ``shown``.

    ``sent_back``: its own last version and the notes on it. A figure that stands only there is told apart: it
    may have been read in the run before, and it may be the very one that was made up.
    """
    known = {value for text in shown for value in _shown(text)}
    before = _shown(sent_back)
    rest = {v: said for v, said in figures(answer).items() if v not in known and not _rounded(v, known)}
    return (
        *_entries(UNSEEN, [shown for value, shown in rest.items() if value not in before]),
        *_entries(KEPT, [shown for value, shown in rest.items() if value in before]),
    )


def _entries(head: str, found: Iterable[str], most: int = MAX_FIGURES) -> tuple[str, ...]:
    """``found`` in as few entries as their size allows."""
    entries: list[str] = []
    line = ""
    for shown in list(found)[:most]:
        if len(head) + len(line) + len(shown) + 1 > MAX_MARK:
            entries.append(head + line)
            line = ""
        line = f"{line}|{shown}".strip("|")
    return (*entries, head + line) if line else tuple(entries)


def team_marks(roles: Iterable[str]) -> tuple[str, ...]:
    """The evidence entries of the agents whose findings a run read: their role's id, never a word more."""
    return _entries(TEAM, dict.fromkeys(r for r in roles if _ROLE.fullmatch(r)))


def read_team(rest: str) -> tuple[str, ...]:
    """The roles an entry holds; () for one of another shape."""
    roles = tuple(rest.split("|"))
    return roles if all(_ROLE.fullmatch(r) for r in roles) else ()


def found_marks(ids: Iterable[UUID]) -> tuple[str, ...]:
    """The evidence entries of the team's findings a run was shown: their ids, never a word of them."""
    return _entries(FOUND, dict.fromkeys(map(str, ids)), MAX_FOUND)


def read_found(rest: str) -> tuple[UUID, ...]:
    """The findings' ids an entry holds; () for one of another shape."""
    return tuple(map(UUID, rest.split("|"))) if _IDS.fullmatch(rest) else ()


def calls_mark(made: int, most: int) -> str:
    """The evidence entry of how many of its ``most`` tool calls a run asked for."""
    return f"{CALLS}{made}/{most}"


def read_figures(rest: str) -> tuple[str, ...]:
    """The figures an entry holds after its tool's name; () for one of another shape."""
    return tuple(rest.split("|")) if _KEPT.fullmatch(rest) else ()


def read_calls(marks: Iterable[str | None]) -> tuple[int, int] | None:
    """(calls asked for, calls one run may make) from a run's entries; ``None`` when none says so."""
    for mark in marks:
        found = _MADE.fullmatch((mark or "").removeprefix(CALLS)) if (mark or "").startswith(CALLS) else None
        if found is not None:
            return int(found[1]), int(found[2])
    return None


__all__ = [
    "CALLS",
    "FIGURES",
    "FOUND",
    "KEPT",
    "MAX_FOUND",
    "TEAM",
    "UNSEEN",
    "calls_mark",
    "figure_marks",
    "figures",
    "found_marks",
    "read_calls",
    "read_figures",
    "read_found",
    "read_team",
    "scaled",
    "team_marks",
    "unseen_marks",
]
