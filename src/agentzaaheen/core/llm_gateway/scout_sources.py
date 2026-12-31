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
cannot read for meaning. It adds the cheap checks it can do for certain
(:meth:`Sources.unknown_words`, :meth:`Sources.service_not_found`): a number, a
name or a service in the claim must be in those texts or in code's own facts.
The rest is for the person who approves the brief, who is given the quotes.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass
from functools import cached_property
from itertools import accumulate
from pathlib import PurePosixPath

from agentzaaheen.core.llm_gateway.scout_planned import name_key
from agentzaaheen.core.sdk import RepoBundle, RepoFile, RepoProfile
from agentzaaheen.core.sdk.doc_status import doc_planned, planned_heading
from agentzaaheen.core.sdk.docs import is_doc
from agentzaaheen.core.sdk.repo_profile import PROVIDERS
from agentzaaheen.core.sdk.site_status import BETWEEN, MARK
from agentzaaheen.core.sdk.site_words import is_site_file, planned_names

MIN_QUOTE_WORDS = 3  # a shorter quote counts only when it is a whole line or list item
_GUIDES = frozenset({"agents.md", "claude.md", "contributing.md"})  # for people who change the code
_NOT_WORDS = re.compile(r"requirements[\w.-]*\.txt", re.IGNORECASE)  # a list of packages, not a document
_MANIFESTS = frozenset({"package.json", "pyproject.toml", "cargo.toml", "composer.json", "pubspec.yaml"})
_DESCRIPTION = re.compile(r"\s*\"?description\"?\s*[:=]\s*(\S.*)", re.IGNORECASE)
_HEADING = re.compile(r"\s{0,3}#{1,6}\s+(\S.*)")
_BULLET = re.compile(r"\A(?:[-+]|\d{1,3}[.)])\s+(?:\[[ x]\]\s+)?")
_LINK = re.compile(r"\[([^\[\]\n]{1,200})\]\([^()\s]{0,300}\)")
_SAME = str.maketrans(
    {"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-", "\u2011": "-"}
    | dict.fromkeys("*_`#>", "")
)
_SAYS_LATER = re.compile(
    r"\b(?:coming|soon|later|eventually|planned|roadmap|upcoming|future|not yet|will|plan to)\b",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_NAME = re.compile(r"[^\W\d_]\w*(?:[-.]\w+)*")
_SENTENCE_START = re.compile(r"(?:\A|[.!?:]\s+)[\"'(]?\w+")
_COMMON = frozenset({"i", "ai", "api", "app", "csv", "pdf", "sms", "url", "web"})  # said of any product
# The name as a sentence says it ("Expo (EAS)": "Expo"). Matched with its capitals: "render" is a word.
_SERVICES = tuple((rule, re.compile(rf"\b{re.escape(rule.name.split(' (')[0])}\b")) for rule in PROVIDERS)
_USES = re.compile(r"\b(?:uses?|using|powered|built|runs?|hosted|via|through)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Place:
    """Where a quote stands. ``planned``: that line is marked, or listed, as not there yet."""

    path: str
    line: str
    planned: bool
    says_later: bool


@dataclass(frozen=True)
class _Line:
    path: str
    raw: str
    plain: str
    planned: bool
    says_later: bool


class Sources:
    """The product texts of one bundle, and what code knows of the project."""

    def __init__(self, bundle: RepoBundle, profile: RepoProfile | None) -> None:
        self._lines = [line for f in bundle.files for line in _lines(f)]
        self._known = [bundle.repo]
        self._found: frozenset[str] | None = None  # providers code found; ``None``: it could not look
        if profile is not None:
            self._known += [lang.name for lang in profile.languages] + [p.name for p in profile.providers]
            self._found = frozenset(p.id for p in profile.providers)
        self.planned = _planned(bundle)

    @property
    def empty(self) -> bool:
        """Whether nothing the scout was given says what the product is."""
        return not self._lines

    def find(self, quote: str) -> Place | None:
        """Where the quote stands word for word (capitals, spaces and Markdown signs aside), or ``None``.

        A line that says it works goes before one that says it is planned. A short quote ("Shared
        lists") must be a whole line, list item or name: three letters are found everywhere.
        """
        wanted = _plain(quote).strip("\"'. ").removesuffix("...")
        wanted = _BULLET.sub("", wanted).strip()
        if not wanted:
            return None
        if len(wanted.split()) < MIN_QUOTE_WORDS:
            found = [n for n, line in enumerate(self._lines) if wanted in _pieces(line.plain)]
        else:
            found = self._holding(wanted)
        best = min(found, key=lambda n: (self._lines[n].planned, n), default=None)
        if best is None:
            return None
        line = self._lines[best]
        return Place(line.path, line.raw, line.planned, line.says_later)

    def unknown_words(self, claim: str) -> tuple[str, ...]:
        """The numbers and names in the claim that no product text and no fact holds."""
        numbers = [n for n in _NUMBER.findall(claim) if n not in self._numbers]
        starts = {m.end() for m in _SENTENCE_START.finditer(claim)}
        names = [
            m.group()
            for m in _NAME.finditer(claim)
            if m.group()[0].isupper()
            and not any(m.start() < end <= m.end() for end in starts)
            and not self._holds(m.group())
        ]
        return tuple(dict.fromkeys([*numbers, *names]))

    def service_not_found(self, claim: str, quote: str = "") -> str | None:
        """A service the claim says the project uses though code did not find it, or ``None``.

        A product may be *about* a service ("backs up Stripe"): then its own text says so in the quote.
        But a quote that only lists a service is no proof that the project uses it.
        """
        for rule, named in _SERVICES:
            if not named.search(claim) or (self._found is not None and rule.id in self._found):
                continue
            if not named.search(quote) or (self._found is not None and _USES.search(claim)):
                return rule.name
        return None

    def _holding(self, wanted: str) -> list[int]:
        """The lines in which the words start; they may run on into the next line of the same text."""
        found: list[int] = []
        at = self._all.find(wanted)
        while at >= 0:
            line = bisect_right(self._starts, at) - 1
            found.append(line)
            following = self._starts[line + 1] if line + 1 < len(self._starts) else len(self._all)
            at = self._all.find(wanted, following)
        return found

    def _holds(self, name: str) -> bool:
        parts = [p for p in re.split(r"[-.]", name.casefold()) if p]
        return all(p in _COMMON or p in self._words or p.removesuffix("s") in self._words for p in parts)

    @cached_property
    def _all(self) -> str:
        return " ".join(line.plain for line in self._lines)

    @cached_property
    def _starts(self) -> list[int]:
        return [0, *accumulate(len(line.plain) + 1 for line in self._lines[:-1])] if self._lines else []

    @cached_property
    def _words(self) -> frozenset[str]:
        said = re.findall(r"[^\W_]+", " ".join([self._all, *self._known]).casefold())
        return frozenset(said) | {w.removesuffix("s") for w in said}

    @cached_property
    def _numbers(self) -> frozenset[str]:
        return frozenset(_NUMBER.findall(self._all))


def suggested_services(bundle: RepoBundle, profile: RepoProfile | None) -> list[tuple[str, str]]:
    """Services a product text names that code did not find in use, each with the file that names it.

    The same on every run, so a suggestion does not depend on the model's mood. Only names that are
    distinctive (the rules' own ``words``): "Render" and "Segment" are ordinary words too.
    """
    found = {p.id for p in profile.providers} if profile is not None else set()
    said: list[tuple[str, str]] = []
    for rule, named in _SERVICES:
        if rule.words and rule.id not in found:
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


def _lines(f: RepoFile) -> list[_Line]:
    if not _is_product_text(f):
        return [_Line(f.path, d, _plain(d), planned=False, says_later=False) for d in _description(f)]
    listed = {_plain(line) for _, line in doc_planned(f.text)} if not is_site_file(f.path) else set()
    lines: list[_Line] = []
    under_plans = False
    for raw in f.text.splitlines():
        if heading := _HEADING.match(raw):
            under_plans = planned_heading(heading.group(1))
        plain = _plain(raw)
        if plain:
            marked = raw.startswith(MARK) or _BULLET.sub("", plain) in listed
            later = under_plans or marked or _SAYS_LATER.search(raw) is not None
            lines.append(_Line(f.path, raw.strip(), plain, marked, later))
    return lines


def _planned(bundle: RepoBundle) -> tuple[tuple[str, str, str], ...]:
    """What code itself found to be planned: the name, the file and the line that says so, each once."""
    itself = name_key(bundle.repo.rpartition("/")[2])  # the project's own name is no feature of it
    found: dict[str, tuple[str, str, str]] = {}
    for f in bundle.files:
        if is_site_file(f.path):
            marks = [line for line in f.text.splitlines() if line.startswith(MARK)]
            items = [(name, line) for line in marks for name in planned_names(line)]
        else:
            items = doc_planned(f.text) if _is_product_text(f) else []
        for name, line in items:
            if (key := name_key(name)) and key != itself:
                found.setdefault(key, (name, f.path, line))
    return tuple(found.values())


def _plain(text: str) -> str:
    return " ".join(_LINK.sub(r"\1", text).translate(_SAME).casefold().split())


def _pieces(plain: str) -> list[str]:
    """A line, and the parts it holds: without its bullet, its mark, and between the bars of an item."""
    parts = _BULLET.sub("", plain).removeprefix(MARK.strip()).split(BETWEEN.strip())
    return [plain, *(p.strip(" .") for p in parts)]


__all__ = ["Place", "Sources", "product_files", "suggested_services"]
