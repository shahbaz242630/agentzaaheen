"""Which figures of a text stand in none of the texts its writer was shown (2 Jan 2027).

The Board's own version of a result may hold no figure it was not shown. A figure is compared as what it is,
never by its digits alone:

- a **date** as a whole day, however it is written (``2026-12-31``, ``31 Dec 2026``, ``Dec 31``). The digits
  of a known date are no known numbers ("12 orders" does not follow from a day in December), and the
  parts of two known dates never make a third. Only a year counts on its own, as a number too;
- a **time** as a whole time (``14:20``);
- an **identifier**, letters and digits in one word, whole: a commit id such as ``4abc12d`` is neither 4 nor
  12, and "12k" or "12 thousand" is 12,000, never 12. A number with its unit (``415ms``,
  ``6.4GB``, ``USD20``, ``v2.1``) is a number;
- a **number** by its value: ``1,200`` is ``1200``, and ``99.50`` is ``99.5``.

Nothing is worked out: "the other 8" of 9 is a new figure, for code cannot tell how many were set apart.

What it does not see: the same number said of another thing, or with another unit ("28%" where 28 days were
shown). Source numbers (``[1]``) and a list's own numbers are no figures here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from agentzaaheen.core.policy.read_figures import scaled
from agentzaaheen.core.runner.source_prices import MARKER

_LIST_NUMBER = re.compile(  # "1. ", "- **2.** ", "### 3) ", "(4) ", "Step 5"
    r"^[ \t]*(?:[-*#>\u2022]{1,6}[ \t]*){0,3}\(?\d{1,2}[.)](?:\*\*)?[ \t]+"
    r"|\(\d\)(?=\s+(?-i:[A-Z]))|\bstep \d{1,2}\b(?!\.\d)",
    re.MULTILINE | re.IGNORECASE,
)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:t(?:ember)?)?"
    r"|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\b\.?"
)
_DAY = r"(?:0?[1-9]|[12]\d|3[01])"
_DAYS = re.compile(  # "30-31 December 2026": two dates
    rf"(?<![\w-])({_DAY})\s?(?:-|\u2013|and|to)\s?({_DAY})(\s+{_MONTH}(?:,?\s+\d{{4}})?)(?!\w)"
)
_SLASHED = re.compile(r"(?<![\d/])(1[3-9]|2\d|3[01])/(0?[1-9]|1[0-2])/(\d{4})(?![\d/])")  # the day is sure
_HOUR = re.compile(r"(?<![\w:.,])(1[0-2]|[1-9])\s?([AaPp])\.?[Mm]\b")  # "3 pm"
_SPACED = re.compile(
    r"(?<![\d.,])\d{1,3}(?:[ \u00a0\u202f]\d{3}){1,5}(?![ \u00a0\u202f]?[\d.,]{0,20}\d)"
)  # 1 200
_WITH_WORD = re.compile(
    r"(?<![\w-])(?:[A-Za-z]{1,12}-?(\d+)|(\d{1,15}(?:[.,]\d{1,9}){0,4})[A-Za-z]{1,12})(?![\w-])"
)
_NO_MORE = r"(?![^\W\d_]*\d)"  # no word with a digit goes on here, so no digit is ever passed over
# The first that fits counts, and every digit of a text ends up in one of them.
_FIGURE = re.compile(
    rf"(?<![^\W_])(?P<iso_y>\d{{4}})-(?P<iso_m>0[1-9]|1[0-2])(?:-(?P<iso_d>0[1-9]|[12]\d|3[01]))?"
    rf"(?!-?\d)(?:T(?=\d\d:)|{_NO_MORE})"
    rf"|(?<![^\W_])(?P<dmy_d>{_DAY})(?:st|nd|rd|th)?\s+(?P<dmy_m>{_MONTH})(?:,?\s+(?P<dmy_y>\d{{4}}){_NO_MORE})?"
    rf"|(?<![^\W_])(?P<mdy_m>{_MONTH})\s+(?P<mdy_d>{_DAY})(?:st|nd|rd|th)?{_NO_MORE}(?![^\W_]|[.,:]\d)"
    rf"(?:,?\s+(?P<mdy_y>\d{{4}}){_NO_MORE})?"
    rf"|(?<![^\W_])(?P<my_m>{_MONTH})\s+(?P<my_y>\d{{4}}){_NO_MORE}"
    rf"|(?<!\d)(?P<hour>[01]?\d|2[0-3]):(?P<minute>[0-5]\d)(?::(?P<second>[0-5]\d))?(?!:?\d){_NO_MORE}"
    r"(?:\s?(?P<half>[AaPp])\.?[Mm]\b)?"
    r"|(?<![^\W_])(?P<lead>[^\W\d_]*)(?P<number>\d+(?:[.,]\d+)*)(?P<tail>[^\W_]*)"
)
# An identifier in parts ("GHSA-ab12-cd34", "ISO-27001"): capitals, then parts with a dash.
_IN_PARTS = re.compile(r"(?<![^\W_])[A-Z]{2,}(?:-[A-Za-z0-9]+)+")
_LEADS = frozenset({"", "v", "usd", "aed", "eur", "gbp"})
_UNITS = frozenset({
    "", "ms", "s", "sec", "secs", "m", "min", "mins", "h", "hr", "hrs", "d", "day", "days", "w", "am", "pm",
    "b", "kb", "mb", "gb", "tb", "px", "x", "st", "nd", "rd", "th", "usd", "aed", "eur", "gbp",
})  # fmt: skip

type _Date = tuple[int | None, int, int | None]  # year, month, day: a year or a day may not be said


@dataclass(frozen=True)
class NewFigures:
    """How many figures of each kind were not shown. Counts only, so it is safe to log."""

    numbers: int = 0
    dates: int = 0
    times: int = 0
    identifiers: int = 0

    def __bool__(self) -> bool:
        return bool(self.numbers or self.dates or self.times or self.identifiers)


@dataclass(frozen=True)
class _Figures:
    numbers: frozenset[str]
    dates: frozenset[_Date]
    times: frozenset[str]
    identifiers: frozenset[str]


def new_figures(text: str, shown: str) -> NewFigures:
    """How many figures of ``text`` are not in ``shown``, each counted once."""
    said, known = _read(text), _read(shown)
    # A number grown together with a word ("PR-116", "150req/s") was shown; one in a commit's id was not.
    apart = {_value(n) for found in _WITH_WORD.findall(shown) for n in found if n}
    years = {str(year) for year, _, _ in known.dates if year is not None}
    return NewFigures(
        numbers=len(said.numbers - known.numbers - years - apart),
        dates=sum(not _known_date(date, known, years) for date in said.dates),
        times=len(said.times - known.times - {time[:5] for time in known.times}),
        identifiers=len(said.identifiers - known.identifiers),
    )


def _known_date(date: _Date, known: _Figures, years: set[str]) -> bool:
    year, month, day = date
    if any(
        month == m and (year is None or year == y) and (day is None or day == d) for y, m, d in known.dates
    ):
        return True
    # "31 Dec" was shown without its year, and the year stands elsewhere.
    return (None, month, day) in known.dates and str(year) in known.numbers | years


def _read(text: str) -> _Figures:
    numbers: set[str] = set()
    dates: set[_Date] = set()
    times: set[str] = set()
    identifiers: set[str] = set()

    def in_parts(found: re.Match[str]) -> str:
        if not any(c.isdigit() for c in found[0]):
            return found[0]
        identifiers.add(found[0].lower())
        return " "

    plain = scaled(_LIST_NUMBER.sub(" ", MARKER.sub(" ", text)))
    plain = _SPACED.sub(lambda m: re.sub(r"\s", "", m[0]), _HOUR.sub(r"\1:00 \2m", plain))
    plain = _SLASHED.sub(lambda m: f"{m[3]}-{int(m[2]):02}-{m[1]}", _DAYS.sub(r"\1\3, \2\3", plain))
    plain = _IN_PARTS.sub(in_parts, plain)
    for found in _FIGURE.finditer(plain):
        if found["number"] is not None:
            lead, tail = found["lead"].lower(), found["tail"]
            # "5M" is millions, "5m" minutes or metres.
            if lead in _LEADS and tail.lower() in _UNITS and tail != "M":
                numbers.add(_value(found["number"]))
            else:
                identifiers.add(found[0].lower())
        elif found["hour"] is not None:
            times.add(_time(found))
        else:
            dates.add(_date(found))
    return _Figures(frozenset(numbers), frozenset(dates), frozenset(times), frozenset(identifiers))


def _value(number: str) -> str:
    """A number as its value, so that two ways of writing it are one; a version stays as it is written."""
    plain = re.sub(r",(?=\d{3}(?!\d))", "", number)
    if "," in plain or plain.count(".") > 1:
        return plain
    return f"{Decimal(plain).normalize():f}"


def _time(found: re.Match[str]) -> str:
    hour = int(found["hour"])
    if found["half"] is not None:
        hour = hour % 12 + (12 if found["half"].lower() == "p" else 0)
    return f"{hour:02}:{found['minute']}" + (f":{found['second']}" if found["second"] else "")


def _date(found: re.Match[str]) -> _Date:
    if found["iso_y"] is not None:
        return int(found["iso_y"]), int(found["iso_m"]), int(found["iso_d"]) if found["iso_d"] else None
    month = found["dmy_m"] or found["mdy_m"] or found["my_m"]
    year = found["dmy_y"] or found["mdy_y"] or found["my_y"]
    day = found["dmy_d"] or found["mdy_d"]
    return (
        int(year) if year else None,
        _MONTHS.index(month[:3].lower()) + 1,
        int(day) if day else None,
    )


__all__ = ["NewFigures", "new_figures"]
