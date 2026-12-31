"""A project's fact sheet: what code found out about it, one checked fact at a time (31 Dec 2026).

Code bots collect, AI agents explain. Each night's agents used to fetch and piece together the same
facts on a small model; now plain code makes **one sheet per project** and every agent, and the Board
that checks them, is given facts from that same sheet. One wrong fact would mislead all of them, so
the shapes here hold these rules, whoever builds a sheet:

- A fact has a **state**. ``known``: read, and when. ``unknown``: not known, and why. ``not_set_up``:
  nothing is connected that could say. ``stale``: read once, and too old to be true now. Only a known
  fact or a stale one holds a value; the others can never carry a 0 that looks like an answer.
- :attr:`Fact.says` is **our own words only**. Whatever people or outside services wrote (the title of
  a pull request, a file's name, a branch, a line of a card) is a :class:`Quote`: cleaned, cut, and
  kept apart, so whoever shows a sheet can always fence it (:mod:`~agentzaaheen.core.sdk.fact_view`).
- :func:`quote_of` is the one way in for such words. A text that may hold a key, a customer's details
  or orders to an AI is not kept at all: the fact stays, and says that its words were left out.
- A fact's id stays the same from day to day (``changes.pull.12``), so sheets can be compared and a
  finding can name the fact it rests on.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from datetime import date
from enum import StrEnum
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator

from agentzaaheen.core.sdk.injection import injection_signs
from agentzaaheen.core.sdk.log import contains_secret, redact_text

SHEET_VERSION: Literal[1] = 1
MAX_FACTS = 200
MAX_SAYS = 300
MAX_QUOTE = 100  # characters kept of anything people wrote
MAX_QUOTES = 3
MAX_VALUE = 80
MAX_READ = 2_000  # characters looked at: a longer text is cut before it is checked
LEFT_OUT_KEY = "(left out: it may hold a key)"
LEFT_OUT_CUSTOMER = "(left out: it may hold customer details)"
LEFT_OUT_ORDERS = "(left out: it may be orders to an AI)"
LEFT_OUT_EMPTY = "(no words)"
_ID = r"^[a-z]+(\.[a-z0-9_-]+)+$"
_CODE = r"^[a-z0-9_]+(\.[a-z0-9_]+)*$"
_LINK = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_MARKS = str.maketrans({"<": " ", ">": " ", "`": "'"})  # nothing kept can open or close a block of ours


class Section(StrEnum):
    """The parts of a sheet, in the order they are shown."""

    CHANGES = "changes"
    HEALTH = "health"
    NUMBERS = "numbers"
    CONNECTED = "connected"
    OPEN = "open"


class FactState(StrEnum):
    """How far a fact can be relied on."""

    KNOWN = "known"
    UNKNOWN = "unknown"
    NOT_SET_UP = "not_set_up"
    STALE = "stale"


class SheetReason(StrEnum):
    """Our own reasons why a fact is not known (a source's failure keeps its own code)."""

    FIRST_CHECK = "sheet.first_check"  # nothing earlier to compare with
    OTHER_REPO = "sheet.other_repo"  # the project reads another repository than at the last check
    HISTORY_GONE = "sheet.history_gone"  # the last checked commit is no longer in the repository
    RULES_CHANGED = "sheet.rules_changed"  # our own rules changed, so before and after do not compare
    PARTLY_READ = "sheet.partly_read"  # some sources were read and others were not
    TOO_MANY = "sheet.too_many"  # more than one check looks at
    NOT_READ_YET = "sheet.not_read_yet"  # connected, and never read so far
    NOT_CHECKED = "sheet.not_checked"  # we could not even look whether it is connected
    STOPPED = "sheet.stopped"  # its key can now change things, so it is no longer read


class QuoteKind(StrEnum):
    """What a quoted text is, in our own words."""

    TITLE = "title"
    FILE = "file"
    OLD_FILE = "earlier file"
    ITEM = "item"
    LINE = "line"
    DETAIL = "detail"


class _Shape(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Quote(_Shape):
    """Words someone else wrote, made safe to keep by :func:`quote_of`. Always shown inside a fence."""

    kind: QuoteKind
    text: str = Field(min_length=1, max_length=MAX_QUOTE)

    @model_validator(mode="after")
    def _is_clean(self) -> Quote:
        if self.text != _plain(self.text) or contains_secret(self.text):
            raise ValueError("a quote is made with quote_of")
        return self


class Earlier(_Shape):
    """What a number was on an earlier day."""

    day: date
    value: str = Field(min_length=1, max_length=MAX_VALUE)
    amount: int | None = None


class Fact(_Shape):
    """One fact. ``weight``: 0 must be told, 1 matters, 2 is told while there is room."""

    id: str = Field(pattern=_ID, max_length=120)
    section: Section
    state: FactState
    says: str = Field(min_length=1, max_length=MAX_SAYS)
    source: str = Field(min_length=1, max_length=60)
    read_at: AwareDatetime | None = None
    reason: str | None = Field(default=None, pattern=_CODE, max_length=80)
    value: str | None = Field(default=None, min_length=1, max_length=MAX_VALUE)
    amount: int | None = None  # the value as a whole number (cents, a count, hundredths of a percent)
    unit: str | None = Field(default=None, pattern=r"^([A-Z]{3}|count|bp)$")
    earlier: Earlier | None = None
    quotes: tuple[Quote, ...] = Field(default=(), max_length=MAX_QUOTES)
    weight: Literal[0, 1, 2] = 1

    @model_validator(mode="after")
    def _state_and_value_agree(self) -> Fact:
        if self.says != _plain(self.says):
            raise ValueError("our own words are one plain line")
        if self.state in {FactState.KNOWN, FactState.STALE} and self.read_at is None:
            raise ValueError("a fact that was read says when")
        if (self.reason is None) == (self.state in {FactState.UNKNOWN, FactState.STALE}):
            raise ValueError("a fact that is not known, or too old, says why, and no other does")
        if self.state in {FactState.UNKNOWN, FactState.NOT_SET_UP} and self.value is not None:
            raise ValueError("a fact that is not known has no value")
        if self.value is None and (self.amount is not None or self.earlier is not None):
            raise ValueError("an amount goes with its value")
        if (self.amount is None) != (self.unit is None):
            raise ValueError("an amount says what it counts")
        return self


class FactSheet(_Shape):
    """Everything code knows about one project on one day. ``project`` is its address."""

    version: Literal[1] = SHEET_VERSION
    project: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    day: date
    made_at: AwareDatetime
    facts: tuple[Fact, ...] = Field(max_length=MAX_FACTS)

    @model_validator(mode="after")
    def _each_fact_once(self) -> FactSheet:
        if len({fact.id for fact in self.facts}) != len(self.facts):
            raise ValueError("a fact is on the sheet twice")
        return self

    def of(self, section: Section) -> tuple[Fact, ...]:
        """The facts of one section, in the sheet's order."""
        return tuple(fact for fact in self.facts if fact.section is section)

    def get(self, fact_id: str) -> Fact | None:
        """One fact by its id."""
        return next((fact for fact in self.facts if fact.id == fact_id), None)


def read_sheet(kept: object) -> FactSheet | None:
    """A saved sheet read back, or ``None`` if it no longer reads as one (then it is made again)."""
    try:
        return FactSheet.model_validate(kept)
    except ValidationError:
        return None


def _plain(text: str) -> str:
    """One line with no invisible or direction-changing characters and none of our block marks."""
    shown = "".join(" " if unicodedata.category(c)[0] in "CZ" else c for c in text)
    return " ".join(shown.translate(_MARKS).split())


def _names_someone(line: str) -> bool:
    """Whether the line holds an email address or a card number, whoever's it is."""
    hidden = redact_text(line)
    return any(mark in hidden and mark not in line for mark in ("[EMAIL]", "[CARD]"))


def quote_of(kind: QuoteKind, text: str, holds_customer: Callable[[str], bool]) -> Quote:
    """``text`` as a sheet may keep it: one clean line, cut, or a note of ours why it was left out.

    ``holds_customer`` says whether a text names one of our customers or holds their details.
    """
    line = _plain(text[:MAX_READ])
    if not line:
        return Quote(kind=kind, text=LEFT_OUT_EMPTY)
    if contains_secret(line):
        return Quote(kind=kind, text=LEFT_OUT_KEY)
    if _names_someone(line) or holds_customer(line):
        return Quote(kind=kind, text=LEFT_OUT_CUSTOMER)
    path = kind in {QuoteKind.FILE, QuoteKind.OLD_FILE}
    signs = set(injection_signs(line, text[:MAX_READ]))
    if signs - ({"encoded_blob"} if path else set()):  # a long path is letters and slashes too
        return Quote(kind=kind, text=LEFT_OUT_ORDERS)
    kept = _LINK.sub("[link]", line)
    if len(kept) > MAX_QUOTE:
        # The end of a path says most, the start of a sentence does.
        kept = "…" + kept[-(MAX_QUOTE - 1) :].lstrip() if path else kept[: MAX_QUOTE - 1].rstrip() + "…"
    # Cutting can leave half of something that now reads as a key: then it goes too.
    return Quote(kind=kind, text=LEFT_OUT_KEY if contains_secret(kept) else kept)


__all__ = [
    "LEFT_OUT_CUSTOMER",
    "LEFT_OUT_EMPTY",
    "LEFT_OUT_KEY",
    "LEFT_OUT_ORDERS",
    "MAX_FACTS",
    "MAX_QUOTE",
    "Earlier",
    "Fact",
    "FactSheet",
    "FactState",
    "Quote",
    "QuoteKind",
    "Section",
    "SheetReason",
    "quote_of",
    "read_sheet",
]
