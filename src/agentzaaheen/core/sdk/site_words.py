"""The words a website or app shows its visitors, found in its code: for a project with no product document.

Many projects say what they are only on their own home page, and that page is
code (React, Vue, Svelte, plain HTML). Two steps, the same for every project:

- :func:`pick_site_files`: which files hold those words: landing-page text,
  the home page itself, and the layout that carries the site's description;
- :func:`site_words`: those words alone. Comments, imports, addresses and
  styling are left out: a comment is a note between developers, not something
  the product says to its customers.

Which strings are sentences is told by simple rules, so a stray line of code may
stay and a very short label may go. An item the page marks as live, in beta or
only planned (:mod:`~agentzaaheen.core.sdk.site_status`) is one line that starts
with that status, however short: ``[planned] Shared lists | One list for the
whole house.`` What is kept is still untrusted text.
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath

from agentzaaheen.core.sdk.site_status import (
    LIVE,
    MIN_WORDS,
    PLANNED,
    marked_items,
    mostly_words,
    plain_words,
    status_of,
)

MAX_SITE_FILES = 3
_PAGE_SUFFIXES = frozenset({".tsx", ".jsx", ".vue", ".svelte", ".html"})
_WORD_SUFFIXES = _PAGE_SUFFIXES | {".ts", ".js"}
# Files named for what visitors read first. Never a test, a story or an email.
_LANDING = re.compile(r"(?:^|[-_./])(?:landing|marketing|hero|home-?page)(?:[-_./]|$)", re.IGNORECASE)
_HOME = re.compile(
    r"(?:^|/)(?:app|pages|routes|views)/(?:\([^/]+\)/)*(?:page|index|_index|home)\.\w+$|(?:^|/)index\.html$",
    re.IGNORECASE,
)
_LAYOUT = re.compile(r"(?:^|/)app/(?:\([^/]+\)/)*layout\.\w+$", re.IGNORECASE)
_NOT_SITE = re.compile(
    r"(?:^|[-_./])(?:tests?|specs?|stories|e2e|mocks?|fixtures?|examples?|emails?|docs|debugging|embeds?|admin"
    r"|dist|build|public|vendor|api)(?:[-_./]|$)",
    re.IGNORECASE,
)
# What opens a comment, a style or a script, and what closes it. Looked up one by one: a single pattern for
# both ends reads the rest of the file again for every opening that is never closed.
_COMMENT = re.compile(r"/\*|<!--|(?<![:\"'`\w])//[^\n]*")
_COMMENT_ENDS = {"/*": "*/", "<!--": "-->"}
_CODE_BLOCK = re.compile(r"<(style|script)\b[^<>]*+>", re.IGNORECASE)
_BLOCK_ENDS = {"style": "</style>", "script": "</script>"}
_IMPORT = re.compile(r"^[ \t]*+(?:import|export)\b[^;\n]*\bfrom\b[^\n]*$", re.MULTILINE)
_STYLE = re.compile(r"\b(?:className|class|style|d|viewBox|src|href)=(?:\"[^\"]*\"|'[^']*'|\{`[^`]*`\})")
# Text between two tags, or a quoted string: in the order they stand in the file.
_TEXT = re.compile(
    r">([^<>{}]++)<|(?<!\\)\"((?:[^\"\\\n]|\\.)*+)\"|(?<!\\)'((?:[^'\\\n]|\\.)*+)'"
    r"|(?<!\\)`((?:[^`\\]|\\.)*+)`",
    re.DOTALL,
)
_META = re.compile(r"<meta\b[^<>]*\bcontent=\"([^\"]{15,})\"", re.IGNORECASE)
_MARK = re.compile(r"\[(planned|live)\] (.+)")
_BETWEEN = " | "  # between the texts of one marked item
_MAX_NAME_WORDS = 6  # a longer text beside a mark is a sentence about the item, not its name


def pick_site_files(paths: Sequence[str]) -> list[str]:
    """The files that hold what visitors read, most telling first, at most :data:`MAX_SITE_FILES`."""
    usable = sorted((p for p in paths if not _NOT_SITE.search(p)), key=lambda p: (p.count("/"), p.lower()))

    def first(pattern: re.Pattern[str], suffixes: frozenset[str], most: int) -> list[str]:
        return [p for p in usable if PurePosixPath(p).suffix in suffixes and pattern.search(p)][:most]

    landing = first(_LANDING, _WORD_SUFFIXES, 2)
    home = first(_HOME, _PAGE_SUFFIXES, 1)
    layout = first(_LAYOUT, _PAGE_SUFFIXES, 1)
    return list(dict.fromkeys([*landing, *home, *layout]))[:MAX_SITE_FILES]


def is_site_file(path: str) -> bool:
    """Whether the file is one :func:`pick_site_files` could pick (so only its words are read)."""
    return bool(pick_site_files([path]))


def site_words(text: str) -> str:
    """The sentences in a page's code, one a line, each once; a marked item starts with its status."""
    body = _IMPORT.sub("", _without(text, _COMMENT, _COMMENT_ENDS))
    said = [html.unescape(m) for m in _META.findall(body)]
    body = _STYLE.sub("", _without(body, _CODE_BLOCK, _BLOCK_ENDS))
    items = marked_items(body)
    lines = [(item.at, f"[{item.status}] {_BETWEEN.join(dict.fromkeys(item.parts))}") for item in items]
    marked = {part for item in items for part in item.parts}
    for match in _TEXT.finditer(body):
        words = plain_words(match.group(match.lastindex or 0))
        if words in marked or status_of(words, expected=False):  # said in its item's line; or only the mark
            continue
        if mostly_words(words, MIN_WORDS):
            lines.append((match.start(), words))
    return "\n".join(dict.fromkeys([*said, *(line for _, line in sorted(lines, key=lambda at: at[0]))]))


def planned_names(words: str) -> tuple[str, ...]:
    """The names of the items :func:`site_words` marked as planned, unless the page also has them live."""
    names: dict[str, list[str]] = {PLANNED: [], LIVE: []}
    for line in words.splitlines():
        mark = _MARK.fullmatch(line)
        if mark:
            names[mark.group(1)] += [
                part
                for part in mark.group(2).split(_BETWEEN)
                if len(part.split()) <= _MAX_NAME_WORDS and not part.endswith((".", "!", "?"))
            ]
    return tuple(name for name in dict.fromkeys(names[PLANNED]) if name not in names[LIVE])


def _without(text: str, opening: re.Pattern[str], ends: Mapping[str, str]) -> str:
    """``text`` with every block that is opened and closed again replaced by a space."""
    lower = text.lower()
    if len(lower) != len(text):  # a letter whose small form is longer: the places would not match
        lower = text
    kept: list[str] = []
    unclosed: set[str] = set()  # ends that do not come any more
    at = 0
    while match := opening.search(text, at):
        kind = (match.group(1) if opening.groups else match.group()).lower()
        end = match.end()
        if kind in ends:
            found = -1 if kind in unclosed else lower.find(ends[kind], end)
            if found < 0:
                unclosed.add(kind)
                kept.append(text[at:end])
                at = end
                continue
            end = found + len(ends[kind])
        kept.append(text[at : match.start()] + " ")
        at = end
    return "".join(kept) + text[at:]


__all__ = ["MAX_SITE_FILES", "is_site_file", "pick_site_files", "planned_names", "site_words"]
