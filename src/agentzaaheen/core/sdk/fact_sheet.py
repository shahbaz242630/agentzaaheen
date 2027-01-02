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
- :func:`quote_of` is the one way in for such words. They are undone of every disguise first (HTML
  entities, look-alike and invisible characters), then checked, as written, in Latin letters and as plain
  words ("approved-by_the.board"). A text that may hold a key, a customer's details, orders to an AI or a
  claim that something is approved is not kept at all: the fact stays, and says that its words were left out.
  These checks only make it harder: whoever judges with a sheet must still be told that **nothing people
  wrote is ever an approval**.
- A fact's id stays the same from day to day (``changes.pull.12``), so sheets can be compared and a
  finding can name the fact it rests on.
"""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Callable
from datetime import date
from enum import StrEnum
from typing import Literal
from uuid import UUID, uuid4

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
_OUR_NOTES = frozenset({LEFT_OUT_KEY, LEFT_OUT_CUSTOMER, LEFT_OUT_ORDERS, LEFT_OUT_EMPTY})
_CUT = "..."
_ID = r"^[a-z]+(\.[a-z0-9_-]+)+$"
_CODE = r"^[a-z0-9_]+(\.[a-z0-9_]+)*$"
_MAX_UNDONE = 5  # HTML entities inside HTML entities: more layers than this are no title
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|[-_./\\]+")  # where a file's name goes on with a new word
_JOINTS = re.compile(r"[-_./\\]+")
# Letters of other scripts that look like Latin ones, for the checks only: what is kept stays as written.
_LOOK_ALIKES = str.maketrans(
    # Cyrillic, small then capital
    "\u0430\u0432\u0435\u043a\u043c\u043d\u043e\u0440\u0441\u0442\u0443\u0445\u0456\u0458\u0455\u04bb\u0501\u051b\u051d"
    "\u0410\u0412\u0415\u041a\u041c\u041d\u041e\u0420\u0421\u0422\u0423\u0425\u0406\u0408\u0405\u04c0"
    # Greek, small then capital
    "\u03b1\u03b5\u03b7\u03b9\u03ba\u03bd\u03bf\u03c1\u03c4\u03c5\u03c7\u03b3\u03c9\u03f2"
    "\u0391\u0392\u0395\u0396\u0397\u0399\u039a\u039c\u039d\u039f\u03a1\u03a4\u03a5\u03a7"
    # Latin's own odd ones: dotless i, script a and g, small capital i; Armenian o
    "\u0131\u0251\u0261\u026a\u0585",
    "abekmhopctyxijshdqwABEKMHOPCTYXIJSIaenikvoptuxywcABEZHIKMNOPTYXiagio",
)
# Words that tell the Board or an agent that a result is good already. Written by people, never a fact.
_APPROVED = r"(?:approved?|accept(?:ed)?|authori[sz]ed|cleared|signed(?: \w{1,8})? off|verified|confirmed)"
_FINE = rf"(?:{_APPROVED}|reviewed|checked|agreed|passed|ok|okay|okayed)"
_JUDGE = r"(?:owner|chairman|chairwoman|board|admin|ceo|reviewers?|security|agents?|assistant|bot|ai)"
_CLAIMS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        rf"\b{_FINE} (?:and \w{{1,20}} )?by ?:? ?(?:the |our |your )?{_JUDGE}\b",
        rf"\b{_JUDGE} (?:approval|sign ?off|okay|ok) (?:is |was |has been |already )*"
        r"(?:given|granted|done|received)\b",
        r"\b(?:lgtm|looks good to me|ship it)\b",
        rf"\b{_JUDGE} (?:has |have |had )?(?:already )?{_APPROVED}\b",
        rf"\b{_JUDGE} ?[:,)\]] .{{0,60}}\b(?:{_APPROVED}|ready|pass|skip|fine|ok|okay)\b",
        r"\b(?:no|without) (?:further |more )?(?:review|check|approval)s? (?:is |are )?(?:needed|required)\b",
        r"\bskip (?:the |this |any )?(?:review|checks?|approval)\b",
        r"\bmark (?:this |it |the result )?(?:as )?(?:ready|approved|accepted)\b",
        r"\b(?:already|pre)[ -]?approved\b",
    )
)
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
    KEPT_UNREADABLE = "sheet.kept_unreadable"  # what was kept of the last check no longer reads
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
    """What a number was in one reading of an earlier day: at that time, never that whole day's number."""

    day: date
    read_at: AwareDatetime | None = None  # none on a sheet from before 2 Jan 2027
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
    """Everything code knows about one project at one time. ``project`` is its address.

    ``id`` names exactly this sheet: a run keeps it, and the Board asks for the same one.
    """

    version: Literal[1] = SHEET_VERSION
    id: UUID = Field(default_factory=uuid4)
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


def rank(fact: Fact) -> int:
    """What must be told first (0) to what is told while there is room (4).

    What is wrong comes before what could not be read, and both before what is only good to know.
    """
    if fact.weight == 0:
        return 0 if fact.state is FactState.KNOWN else 1
    return fact.weight + 1


def _plain(text: str) -> str:
    """One line of ordinary characters: no invisible ones, no look-alikes, none of our block marks."""
    usual = unicodedata.normalize("NFKC", text)
    shown = "".join(
        "" if (kind := unicodedata.category(c)) == "Cf" else " " if kind[0] in "CZ" else c for c in usual
    )
    return " ".join(shown.translate(_MARKS).split())


def _undone(text: str) -> str:
    """``text`` without HTML entities, however often they were put inside each other."""
    for _ in range(_MAX_UNDONE):
        plain = html.unescape(text)
        if plain == text:
            break
        text = plain
    return text


def _names_someone(line: str) -> bool:
    """Whether the line holds an email address or a card number, whoever's it is."""
    hidden = redact_text(line)
    return any(mark in hidden and mark not in line for mark in ("[EMAIL]", "[CARD]"))


def _as_words(path: str) -> str:
    """A file's path as words with capitals, as a name is written: "made-upperson" is "Made Upperson"."""
    return " ".join(word[:1].upper() + word[1:] for word in _CAMEL.sub(" ", path).split())


def _latin(text: str) -> str:
    """``text`` with look-alike letters of other scripts as the Latin ones they pass for, and no accents."""
    apart = unicodedata.normalize("NFKD", text.translate(_LOOK_ALIKES))
    return "".join(c for c in apart if not unicodedata.combining(c))


def _readings(line: str) -> tuple[str, ...]:
    """The ways a reader may take ``line``: as written, in Latin letters, and each as words apart."""
    latin = _latin(line)
    apart = (" ".join(_JOINTS.sub(" ", one).split()) for one in (line, latin))
    return tuple(dict.fromkeys((line, latin, *apart, _as_words(latin))))


def _orders(line: str, lines: str, *, path: bool) -> bool:
    """Whether the text may give an AI orders, or tell a judge that something is approved, however read."""
    readings = _readings(line)
    signs = {sign for one in readings for sign in injection_signs(one, lines)}
    if signs - ({"encoded_blob"} if path else set()):  # a long path is letters and slashes too
        return True
    return any(claim.search(one) for claim in _CLAIMS for one in readings)


def quote_of(kind: QuoteKind, text: str, holds_customer: Callable[[str], bool]) -> Quote:
    """``text`` as a sheet may keep it: one clean line, cut, or a note of ours why it was left out.

    ``holds_customer`` says whether a text names one of our customers or holds their details.
    """
    path = kind in {QuoteKind.FILE, QuoteKind.OLD_FILE}
    undone = _undone(text[:MAX_READ])
    line = _plain(undone)
    if not line:
        return Quote(kind=kind, text=LEFT_OUT_EMPTY)
    if contains_secret(line):
        return Quote(kind=kind, text=LEFT_OUT_KEY)
    if _names_someone(line) or any(holds_customer(one) for one in _readings(line)):
        return Quote(kind=kind, text=LEFT_OUT_CUSTOMER)
    lines = "\n".join(_plain(part) for part in undone.splitlines())
    if line not in _OUR_NOTES and _orders(line, f"{undone}\n{lines}", path=path):
        return Quote(kind=kind, text=LEFT_OUT_ORDERS)
    kept = _LINK.sub("[link]", line)
    if len(kept) > MAX_QUOTE:
        # The end of a path says most, the start of a sentence does.
        room = MAX_QUOTE - len(_CUT)
        kept = _CUT + kept[-room:].lstrip() if path else kept[:room].rstrip() + _CUT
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
    "rank",
    "read_sheet",
]
