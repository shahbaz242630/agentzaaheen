"""Which figures of an answer a tool really gave in its run, and how many calls the run made (2 Jan 2027).

The Board's reviewer was told which tools answered, never what they said. So a number newer than the day's
fact sheet looked made up to it, and it sent right work back (seen live 1 Jan 2027). Sending it the answers
would send far more to a cloud model than the result itself. Instead code compares, and keeps with the
finding only **the result's own figures** that stand in a tool's answer too (:func:`figure_marks`), and how
many of its calls the run made (:func:`calls_mark`).

Only that a figure stands there is known, not that the result uses it rightly: that stays the reviewer's.
A figure of one digit is left out, as it stands in nearly every answer; so are dates, issue numbers, source
numbers and names with digits in them, like a commit's.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from decimal import Decimal, InvalidOperation

FIGURES = "figures:"
CALLS = "calls:"
MAX_MARK = 128  # an evidence entry's size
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
        head = f"{FIGURES}{tool[:80].rstrip('.')}:"
        line = ""
        for shown in [shown for value, shown in mine.items() if value in theirs][:MAX_FIGURES]:
            if len(head) + len(line) + len(shown) + 1 > MAX_MARK:
                marks.append(head + line)
                line = ""
            line = f"{line}|{shown}".strip("|")
        if line:
            marks.append(head + line)
    return tuple(marks)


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


__all__ = ["CALLS", "FIGURES", "calls_mark", "figure_marks", "figures", "read_calls", "read_figures"]
