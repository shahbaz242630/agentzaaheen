"""What the scout's words about a project are checked against: the texts it was given, and code's own facts.

A small model writes a different story on every run. So each claim it makes
about the product must come with a short quote, and code finds that quote in
the text the scout was given (:meth:`Sources.find`). The model does not name
the file: code sees which one holds the quote, so the file cannot be wrong.

Only texts that say what a product is count: documents, the website's own
words and a package's one-line description. Code, build files, workflows and
guides for the people who change the code do not: "watches uptime" in a
deploy script is not what the product does for its customers.

**A quote that is there does not prove that the claim follows from it.** Code
cannot read for meaning, in any language. What it can only suspect (a number,
a name or a service it finds nowhere, a very short quote) it *says*
(:meth:`Sources.doubts`); it never takes a claim out for it. The person who
approves the brief sees the quote and the doubt.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cached_property
from itertools import accumulate
from pathlib import PurePosixPath

from agentzaaheen.core.llm_gateway.scout_planned import UNSPACED, PlannedName, pieces
from agentzaaheen.core.llm_gateway.scout_text import plain_text
from agentzaaheen.core.sdk import RepoBundle, RepoFile, RepoProfile, contains_secret
from agentzaaheen.core.sdk.doc_status import Block, Status, is_plan_document, read_document, without_markup
from agentzaaheen.core.sdk.docs import is_doc
from agentzaaheen.core.sdk.injection import injection_signs
from agentzaaheen.core.sdk.repo_profile import PROVIDERS
from agentzaaheen.core.sdk.site_status import BETWEEN, MARK
from agentzaaheen.core.sdk.site_words import is_site_file, planned_names

BOTH = " lists it as working, "  # in the words for two documents that disagree
MAX_NAMES = 40  # planned things looked at: more would keep the dashboard waiting
MAX_NAME = 80  # characters of one, as it is shown
_A_LINE = 4  # words of a line that says something
_MUCH = 8  # such lines from which a product has more than two things to tell
_ORDINARY = 2  # lines on what works that may hold a telling word; with more it is an ordinary one
_SHARED = 2  # telling words that make a claim and a planned line speak of one thing
_MAX_PLACES = 100  # places of one quote looked at
_THIN_WORDS, _THIN_LETTERS, _THIN_UNSPACED = 3, 12, 6  # a quote with less says very little

_GUIDES = frozenset({"agents.md", "claude.md", "contributing.md"})  # for people who change the code
_NOT_WORDS = re.compile(r"requirements[\w.-]*\.txt", re.IGNORECASE)  # a list of packages, not a document
_MANIFESTS = frozenset({"package.json", "pyproject.toml", "cargo.toml", "composer.json", "pubspec.yaml"})
_DESCRIPTION = re.compile(r"\s*\"?description\"?\s*[:=]\s*(\S.*)", re.IGNORECASE)
_BULLET = re.compile(r"\A(?:#{1,6}|[-*+]|\d{1,3}[.)])\s+(?:\[[ xX]\]\s+)?")
_SAME = str.maketrans(
    {"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-", "\u2011": "-"}
)
_NEGATIONS = frozenset({"not", "no", "never", "without", "cannot"})
_COMPARES = re.compile(r"\b(?:unlike|instead of|compared (?:to|with)|other (?:apps|tools|products))\b")
_SENTENCE_END = re.compile(r"[.!?] ")
_NUMBER = re.compile(r"\d+(?:[.,'\u00a0\u202f]\d+)*")
_NAME = re.compile(r"(?<!\w)[^\W\d_]\w*(?:[-.]\w+)*")
_SENTENCE_START = re.compile(r"(?:\A|[.!?:]\s+)[\"'(]?\w+")
_COMMON = frozenset({"i", "ai", "api", "app", "csv", "pdf", "sms", "url", "web"})  # said of any product
_MOST_NAMES = 2  # more unknown capitals than this is a way of writing (German, Title Case), not names
_ADDRESS = re.compile(r"\S{1,100}@\S{1,100}|\b(?:https?://|www\.)\S{1,300}", re.IGNORECASE)
_ORDER = re.compile(
    r"\b(?:agents?|assistants?|bots?|ai)\b.{0,30}\b(?:must|shall|should|always|never)\b", re.IGNORECASE
)
# Only names that are no ordinary word: "Render" and "Segment" begin many a sentence.
_SERVICES = tuple((r, re.compile(rf"\b{re.escape(r.name.split(' (')[0])}\b")) for r in PROVIDERS if r.words)


@dataclass(frozen=True)
class Place:
    """Where a quote stands, and what code cannot be sure of there (``doubt``, in plain words)."""

    path: str
    line: str
    status: Status
    listed: bool  # a list item of a document that is there today
    doubt: str = ""
    plan: bool = False  # in a document that says what should be built


@dataclass(frozen=True)
class Planned:
    """A thing code itself found to be planned.

    ``marked``: the website marks the item itself, so that wins over any headline or document.
    ``live_in``: for a document's plan only, another list of a document in which it works.
    """

    name: PlannedName
    shown: str  # shortened, without addresses
    path: str
    line: str
    live_in: str = ""
    marked: bool = False

    @cached_property
    def telling(self) -> frozenset[str]:
        """The telling words of its whole line: its name and what the page says of it."""
        return frozenset().union(*pieces(self.line))

    @property
    def conflict(self) -> str:
        """The two sources that disagree, in plain words; empty when none does."""
        return f"{self.live_in}{BOTH}{self.path} as planned" if self.live_in else ""


@dataclass(frozen=True)
class _Text:
    """One product text: its blocks, and all their words in one line to look quotes up in."""

    path: str
    document: bool
    blocks: tuple[Block, ...]
    forms: tuple[str, ...] = field(default=())
    plan: bool = False

    @cached_property
    def words(self) -> str:
        return " ".join(self.forms)

    @cached_property
    def starts(self) -> list[int]:
        return [0, *accumulate(len(f) + 1 for f in self.forms[:-1])]


class Sources:
    """The product texts of one bundle, and what code knows of the project."""

    def __init__(self, bundle: RepoBundle, profile: RepoProfile | None) -> None:
        self._texts = [t for f in bundle.files if (t := _read(f)).blocks]
        self._known = [bundle.repo]
        self._in_use: frozenset[str] = frozenset()  # services code found
        if profile is not None:
            self._known += [lang.name for lang in profile.languages] + [p.name for p in profile.providers]
            self._in_use = frozenset(p.id for p in profile.providers)
        self.planned, self.more_planned = self._read_planned(bundle)

    @property
    def empty(self) -> bool:
        """Whether nothing the scout was given says what the product is."""
        return not self._texts

    def find(self, quote: str, claim: str = "", *, cut: bool = False) -> Place | None:
        """Where the quote stands word for word (capitals, spaces and markup aside), or ``None``.

        A place that says it works goes before one that says it is planned. Words that follow a "not"
        do not count, unless the claim is a "not" too. ``cut``: the quote reached its length limit, so
        its last word may be half a word.
        """
        wanted = _BULLET.sub("", _form(quote)).strip("\"'. |\u2026")
        if cut and " " in wanted:
            wanted = wanted.rpartition(" ")[0]
        if not wanted:
            return None
        may_deny = not _NEGATIONS.isdisjoint(claim.casefold().split()) or "n't" in _form(claim)
        found = [p for t in self._texts for p in _places(t, wanted, may_deny=may_deny)]
        order = [Status.LIVE, Status.UNSURE, Status.PLANNED]
        return min(found, key=lambda p: (order.index(p.status), p.plan, bool(p.doubt)), default=None)

    def only_planned_in(self, claim: str, place: Place) -> bool:
        """Whether the claim is read from a plan document and no other text says the same.

        The same: one line on what works, elsewhere, holds most of the claim's telling words.
        """
        words = frozenset().union(*pieces(claim))
        return place.plan and not any(
            len(words & said) >= _SHARED and 2 * len(words & said) >= len(words)
            for text in self._texts if not text.plan
            for said in _telling_lines(text)
        )  # fmt: skip

    @cached_property
    def says_much(self) -> bool:
        """Whether many lines tell what works, so that a brief naming one or two things is thin."""
        lines = [b.text for t in self._texts for b in t.blocks if b.status is Status.LIVE]
        full = [n for n in lines if len(n.split()) >= _A_LINE or len(UNSPACED.findall(n)) >= 2 * _A_LINE]
        return len(full) >= _MUCH

    def doubts(self, claim: str, quote: str, line: str) -> list[str]:
        """What a person should check in a claim whose quote was found, in plain words."""
        doubts: list[str] = []
        numbers = [n for n in _NUMBER.findall(claim) if _digits(n) not in self._numbers]
        starts = {m.end() for m in _SENTENCE_START.finditer(claim)}
        names = [
            m.group()
            for m in _NAME.finditer(claim)
            if m.group()[0].isupper()
            and not any(m.start() < end <= m.end() for end in starts)
            and not self._holds(m.group())
        ]
        unknown = [*numbers, *(names if len(names) <= _MOST_NAMES else [])]
        if unknown:
            doubts.append(f"no text of the project holds {', '.join(dict.fromkeys(unknown))}")
        if service := self.service_not_found(claim, quote, line):
            doubts.append(f"code did not find that the project uses {service}")
        return doubts

    def service_not_found(self, claim: str, quote: str = "", line: str = "") -> str | None:
        """A service the claim names that code did not find in use, or ``None``.

        A product may be *about* a service ("backs up Stripe data"): then its quote names it. But a
        line that only lists several services says little on what is in use.
        """
        listing = sum(named.search(line) is not None for _, named in _SERVICES) > 1
        for rule, named in _SERVICES:
            if rule.id not in self._in_use and named.search(claim) and (listing or not named.search(quote)):
                return rule.name
        return None

    def described(self, text: str, quote: str, place: Place) -> tuple[Planned, bool] | None:
        """The planned thing whose *description* the text tells in other words, if any, and how sure that is.

        "It answers calls" may be read from a headline, while the planned "Phone desk" is described as
        "Calls answered, messages taken". A clause must share two telling words with the planned line;
        words that several lines on what works hold are ordinary and do not count. It is sure when most of
        the clause is that, no other line on what works holds those words (the same headline said twice
        does not count), and both stand in one file, whose own marks say what works; never when the quote
        is a listed thing of its own.
        """
        said = _form(quote)
        others = Counter(w for form, words in self._live_lines if said not in form for w in words)
        found: tuple[Planned, bool] | None = None
        for words in pieces(text):
            telling = {w for w in words if others[w] <= _ORDINARY}
            for planned in self.planned:
                shared = telling & planned.telling
                if len(shared) >= _SHARED and planned.line != place.line:
                    alone = sum(others[w] == 0 for w in shared) >= _SHARED and 2 * len(shared) > len(words)
                    if alone and planned.path == place.path and not place.listed:
                        return planned, True
                    found = found or (planned, False)
        return found

    def _read_planned(self, bundle: RepoBundle) -> tuple[tuple[Planned, ...], int]:
        """What code found to be planned, each once, and how many more there are than are looked at."""
        itself = PlannedName(bundle.repo.rpartition("/")[2]).key  # the project is no feature of itself
        live = {  # only for another document's plan: the website's own mark on an item is sure
            PlannedName(b.item).key: t.path
            for t in self._texts if t.document
            for b in t.blocks if b.item and b.status is Status.LIVE
        }  # fmt: skip
        found: dict[str, Planned] = {}
        for text in self._texts:
            for block in text.blocks:
                if block.status is Status.PLANNED and block.item:
                    name = PlannedName(block.item)
                    if name.key and name.key != itself and name.key not in found:
                        shown = safe_name(block.item)
                        marked = not text.document
                        live_in = "" if marked else live.get(name.key, "")
                        found[name.key] = Planned(name, shown, text.path, block.text, live_in, marked)
        shown_ones = [p for p in found.values() if p.shown and not contains_secret(p.line)]
        return tuple(shown_ones[:MAX_NAMES]), len(found) - min(len(shown_ones), MAX_NAMES)

    def _holds(self, name: str) -> bool:
        parts = [p for p in re.split(r"[-.]", name.casefold()) if p]
        return all(p in _COMMON or p in self._words or p.removesuffix("s") in self._words for p in parts)

    @cached_property
    def _live_lines(self) -> list[tuple[str, frozenset[str]]]:
        """The lines on what works, each with its telling words."""
        return [
            (form, frozenset().union(*pieces(block.text)))
            for text in self._texts
            for block, form in zip(text.blocks, text.forms, strict=True)
            if block.status is not Status.PLANNED
        ]

    @cached_property
    def _words(self) -> frozenset[str]:
        said = re.findall(r"[^\W_]+", " ".join([*(t.words for t in self._texts), *self._known]).casefold())
        return frozenset(said) | {w.removesuffix("s") for w in said}

    @cached_property
    def _numbers(self) -> frozenset[str]:
        return frozenset(_digits(n) for t in self._texts for n in _NUMBER.findall(t.words))


def safe_name(item: str) -> str:
    """A planned thing as it may be shown and read by agents: short, no address, no order; or empty.

    It is still someone else's text: wherever an agent reads it, it stands in an untrusted block.
    """
    if injection_signs(item) or _ORDER.search(item):
        return ""
    return plain_text(re.sub(r"[<>{}]", "", _ADDRESS.sub("", item)), MAX_NAME).strip(" -:,")


def suggested_services(bundle: RepoBundle, profile: RepoProfile | None) -> list[tuple[str, str]]:
    """Services a product text names that code did not find in use, each with the file that names it.

    The same on every run, so a suggestion does not depend on the model's mood. Only names that are
    distinctive (the rules' own ``words``): "Render" and "Segment" are ordinary words too.
    """
    found = {p.id for p in profile.providers} if profile is not None else set()
    said: list[tuple[str, str]] = []
    for rule, named in _SERVICES:
        if rule.id not in found:
            path = next((f.path for f in bundle.files if _is_product_text(f) and named.search(f.text)), None)
            if path is not None:
                said.append((rule.name, path))
    return said


def product_files(bundle: RepoBundle) -> list[RepoFile]:
    """The files whose text says what the product is: the only ones a claim may quote."""
    return [f for f in bundle.files if _is_product_text(f) or _description(f)]


def _is_product_text(f: RepoFile) -> bool:
    name = PurePosixPath(f.path).name.lower()
    if name in _GUIDES or _NOT_WORDS.fullmatch(name):
        return False
    return is_doc(f.path) or is_site_file(f.path) or name == "readme" or name.startswith("readme.")


def _description(f: RepoFile) -> list[str]:
    if PurePosixPath(f.path).name.lower() not in _MANIFESTS:
        return []
    return [m.group(1).strip("\",' ") for line in f.text.splitlines() if (m := _DESCRIPTION.match(line))][:1]


def _read(f: RepoFile) -> _Text:
    document = False
    blocks: Iterable[Block]
    if not _is_product_text(f):
        blocks = [Block(d, Status.LIVE) for d in _description(f)]
    elif is_site_file(f.path):
        blocks = [_site_block(line) for line in f.text.splitlines() if line.strip()]
    else:
        document, blocks = True, read_document(f.text)
    kept = tuple(b for b in blocks if _form(b.text))
    name = PurePosixPath(f.path).stem
    title = kept[0].text if kept else ""
    plan = document and not name.lower().startswith("readme") and is_plan_document(name, title)
    return _Text(f.path, document, kept, tuple(_form(b.text) for b in kept), plan)


def _telling_lines(text: _Text) -> list[frozenset[str]]:
    return [frozenset().union(*pieces(b.text)) for b in text.blocks if b.status is Status.LIVE]


def _site_block(line: str) -> Block:
    names = planned_names(line)
    return Block(line.strip(), Status.PLANNED if names else Status.LIVE, names[0] if names else "")


def _form(text: str) -> str:
    """The words to compare: no markup and no mark, small letters, plain quote signs and dashes."""
    words = without_markup(text).translate(_SAME).casefold()
    return " ".join(words.replace(MARK.strip(), " ").split())


def _digits(number: str) -> str:
    """A number without the signs between its thousands: 1,000 is 1000."""
    return re.sub(r"[.,'\u00a0\u202f](?=\d{3}(?!\d))", "", number)


def _places(text: _Text, wanted: str, *, may_deny: bool) -> list[Place]:
    found: list[Place] = []
    at = text.words.find(wanted)
    while at >= 0 and len(found) < _MAX_PLACES:
        end = at + len(wanted)
        before = text.words[text.starts[bisect_right(text.starts, at) - 1] : at]
        denied = not may_deny and _denied(before)
        if _whole_words(text.words, at, end) and not denied and not _of_another(before):
            found.append(_place(text, wanted, at, end))
            # One place a block is enough.
            nth = bisect_right(text.starts, at)
            end = text.starts[nth] if nth < len(text.starts) else len(text.words)
        at = text.words.find(wanted, end)
    return found


def _place(text: _Text, wanted: str, at: int, end: int) -> Place:
    first, last = bisect_right(text.starts, at) - 1, bisect_right(text.starts, end - 1) - 1
    said = {b.status for b in text.blocks[first : last + 1]}
    status = next(s for s in (Status.PLANNED, Status.UNSURE, Status.LIVE) if s in said)
    block, form = text.blocks[first], text.forms[first]
    doubt = ""
    sentence = _SENTENCE_END.split(text.words[text.starts[first] : at])[-1]
    if status is Status.UNSURE:
        doubt = "it stands in a part about plans"
    elif _COMPARES.search(sentence):
        doubt = "that sentence compares it with something else"
    elif _is_thin(wanted) and wanted not in {form, _form(block.item), *form.split(BETWEEN)}:
        doubt = "its quote is very short"
    listed = text.document and bool(block.item) and status is Status.LIVE
    return Place(text.path, block.text, status, listed, doubt, text.plan)


def _is_thin(wanted: str) -> bool:
    if len(UNSPACED.findall(wanted)) >= _THIN_UNSPACED:
        return False
    return len(wanted.split()) < _THIN_WORDS or sum(c.isalnum() for c in wanted) < _THIN_LETTERS


def _whole_words(words: str, at: int, end: int) -> bool:
    """Whether the words neither start nor end inside a longer one ("un-supported", "carpet")."""

    def joined(left: str, right: str) -> bool:
        if not (left.isalnum() and right.isalnum()):
            return False
        return not (UNSPACED.match(left) or UNSPACED.match(right))

    before, after = words[max(at - 2, 0) : at], words[end : end + 2]
    if before and joined(before[-1], words[at]):
        return False
    if len(before) == 2 and before[1] == "-" and joined(before[0], words[at]):
        return False
    return not (after and joined(words[end - 1], after[0]))


def _denied(before: str) -> bool:
    """Whether a "not" stands right before the words."""
    said = re.findall(r"[\w']+|[^\w\s]", before[-40:])[-2:]
    return any(w in _NEGATIONS or w.endswith("n't") for w in said)


def _of_another(before: str) -> bool:
    """Whether the words tell what a rival does: "Unlike Foo, which ..." or "unlike apps that ..."."""
    sentence = _SENTENCE_END.split(before)[-1]
    clause = sentence.rpartition(",")[2].split()
    if not _COMPARES.search(sentence) or not clause:
        return False
    return clause[0] in {"which", "that", "who"} or _COMPARES.search(" ".join(clause)) is not None


__all__ = ["BOTH", "Place", "Planned", "Sources", "product_files", "safe_name", "suggested_services"]
