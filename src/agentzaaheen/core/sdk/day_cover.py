"""Which days a day-by-day answer really has numbers for, in one fixed line.

A tool asked for 30 days may hold numbers for fewer (a service connected last
week, a day whose read failed). It says so in this line, and the runner reads
the same line back to note it on the finding: a reader then learns it even when
the model leaves it out (seen live, 24 Dec 2026).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

_DAY = r"\d{4}-\d{2}-\d{2}"
_LINE = re.compile(
    rf"^Days with numbers: (\d{{1,3}}) of the (\d{{1,3}}) days asked for "
    rf"\(([^()\n]{{1,60}}), ({_DAY}) to ({_DAY})\)(?:, the first ({_DAY}) and the last ({_DAY}))?\.",
    re.MULTILINE,
)
_NOTE = re.compile(
    r"^\(?[^()\n]{1,60} had (?:no numbers|numbers for only) [^()\n]*days asked for[^()\n]*\)?$", re.M
)


@dataclass(frozen=True)
class DayCover:
    """The days asked for from one source, and those it has numbers for."""

    source: str
    asked_from: date
    asked_to: date
    days: int  # with numbers
    first: date | None = None  # the first day with numbers
    last: date | None = None

    @property
    def asked(self) -> int:
        """How many days were asked for."""
        return (self.asked_to - self.asked_from).days + 1

    @property
    def whole(self) -> bool:
        """Whether nothing worth saying is missing: today's numbers may simply not be kept yet."""
        short = self.asked - self.days
        return short <= 0 or (short == 1 and self.last == self.asked_to - timedelta(days=1))


def cover_of(source: str, asked_from: date, asked_to: date, days: Sequence[date]) -> DayCover:
    """The cover of ``days`` (those with numbers, oldest first) in the days asked for."""
    ends = (days[0], days[-1]) if days else (None, None)
    return DayCover(source, asked_from, asked_to, len(days), *ends)


def cover_line(cover: DayCover) -> str:
    """The fixed line, and what to do about it when days are missing."""
    window = f"{cover.source}, {cover.asked_from.isoformat()} to {cover.asked_to.isoformat()}"
    head = f"Days with numbers: {cover.days} of the {cover.asked} days asked for ({window})"
    if cover.first is None or cover.last is None:
        return f"{head}."
    first = cover.first.isoformat()
    line = f"{head}, the first {first} and the last {cover.last.isoformat()}."
    if cover.first == cover.asked_from:
        return line
    return (
        f"{line} There are no {cover.source} numbers before {first}: say so in your answer, and never call "
        f"{first} the start of the period."
    )


def covers_in(text: str) -> tuple[DayCover, ...]:
    """Every cover line in a tool's answer."""
    found = []
    for days, _asked, source, *window, first, last in _LINE.findall(text):
        try:
            asked_from, asked_to = (date.fromisoformat(d) for d in window)
            ends = tuple(date.fromisoformat(d) if d else None for d in (first, last))
        except ValueError:  # not a real day: not our line
            continue
        found.append(DayCover(source, asked_from, asked_to, int(days), *ends))
    return tuple(found)


def cover_note(cover: DayCover) -> str:
    """The note on a finding: which days its numbers cover."""
    start, end = cover.asked_from.isoformat(), cover.asked_to.isoformat()
    window = f"the {cover.asked} days asked for, from {start} to {end}"
    if cover.first is None or cover.last is None:
        return f"{cover.source} had no numbers for {window}."
    return (
        f"{cover.source} had numbers for only {cover.days} of {window}. The first is from "
        f"{cover.first.isoformat()} and the last from {cover.last.isoformat()}."
    )


def notes_for(covers: Iterable[DayCover], texts: Sequence[str]) -> list[tuple[str, ...]]:
    """The notes for each finding in ``texts``: each source where it is named, else on the first.

    A source read twice is noted once, for the longer stretch asked for.
    """
    widest: dict[str, DayCover] = {}
    for cover in covers:
        if cover.source not in widest or cover.asked > widest[cover.source].asked:
            widest[cover.source] = cover
    notes: list[tuple[str, ...]] = [() for _ in texts]
    for cover in widest.values():
        if cover.whole or not notes:
            continue
        named = [n for n, text in enumerate(texts) if cover.source.casefold() in text.casefold()]
        for n in named or [0]:
            notes[n] = (*notes[n], cover_note(cover))
    return notes


def without_cover_notes(text: str) -> str:
    """``text`` without these notes: their count of days moves on every day, which is no news."""
    return _NOTE.sub("", text)


__all__ = [
    "DayCover",
    "cover_line",
    "cover_note",
    "cover_of",
    "covers_in",
    "notes_for",
    "without_cover_notes",
]
