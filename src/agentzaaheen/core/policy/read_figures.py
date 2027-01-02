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
from collections.abc import Iterable, Mapping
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
MAX_FIGURES = 30  # of one tool kept with one finding
_NOT_FIGURES = re.compile(
    r"\b\d{4}-\d{2}(?:-\d{2})?(?=T\d{2}:|\b)T?"  # a date, and the T before its time
    r"|\[\d{1,2}(?:\s*,\s*\d{1,2})*\]"  # a source number
    r"|#\d+"
)
_TOKEN = re.compile(
    r"(?<![\w.,:-])(?:\d{1,2}:\d{2}(?=(?::\d{2}(?:\.\d+)?)?Z?(?![\w:]))|\d+(?:[.,]\d+)*(?![\w:])\s?%?)"
)
# No space between them, so that a row of figures is never read as the number of a card.
_KEPT = re.compile(r"[\d.:]+%?(?:\|[\d.:]+%?)*")
_ROLE = re.compile(r"[a-z][a-z0-9]{0,24}(?:-[a-z0-9]{1,24}){0,3}")
_ID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_IDS = re.compile(rf"{_ID}(?:\|{_ID}){{0,2}}")
_MADE = re.compile(r"(\d{1,3})/(\d{1,3})")


def figures(text: str) -> dict[str, str]:
    """Each figure of ``text``: its plain value (``1,200.50`` is ``1200.5``), and how it is shown."""
    found: dict[str, str] = {}
    for match in _TOKEN.finditer(_NOT_FIGURES.sub(" ", text)):
        shown = re.sub(r"\s", "", match[0])
        value = _plain(shown.rstrip("%"))
        if sum(c.isdigit() for c in shown) > 1:
            found.setdefault(value, shown.replace(",", ""))
    return found


def _plain(text: str) -> str:
    if ":" in text:  # a time of day: 08:05
        return text.zfill(5)
    try:
        return f"{Decimal(re.sub(r',(?=\d{3}(?!\d))', '', text)).normalize():f}"
    except InvalidOperation:  # 4.13.1, a version: as written
        return text


def figure_marks(answer: str, read: Mapping[str, str]) -> tuple[str, ...]:
    """The evidence entries of ``answer``'s figures that stand in what each tool of ``read`` answered."""
    mine = figures(answer)
    marks: list[str] = []
    for tool, said in read.items():
        theirs = figures(said)
        marks += _entries(
            f"{FIGURES}{tool[:80].rstrip('.')}:", [shown for value, shown in mine.items() if value in theirs]
        )
    return tuple(marks)


def unseen_marks(answer: str, shown: Iterable[str], sent_back: str = "") -> tuple[str, ...]:
    """The evidence entries of ``answer``'s figures that stand in nothing the run was ``shown``.

    ``sent_back``: its own last version and the notes on it. A figure that stands only there is told apart: it
    may have been read in the run before, and it may be the very one that was made up.
    """
    known = {value for text in shown for value in figures(text)}
    before = figures(sent_back)
    rest = {value: shown for value, shown in figures(answer).items() if value not in known}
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
    "team_marks",
    "unseen_marks",
]
