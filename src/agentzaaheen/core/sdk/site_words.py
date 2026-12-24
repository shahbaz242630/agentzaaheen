"""The words a website or app shows its visitors, found in its code: for a project with no product document.

Many projects say what they are only on their own home page, and that page is
code (React, Vue, Svelte, plain HTML). Two steps, the same for every project:

- :func:`pick_site_files`: which files hold those words: landing-page text,
  the home page itself, and the layout that carries the site's description;
- :func:`site_words`: those words alone. Comments, imports, addresses and
  styling are left out: a comment is a note between developers, not something
  the product says to its customers.

Which strings are sentences is told by simple rules, so a stray line of code may
stay and a very short label may go. What is kept is still untrusted text.
"""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from pathlib import PurePosixPath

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
_COMMENT = re.compile(r"/\*.*?\*/|<!--.*?-->|(?<![:\"'`\w])//[^\n]*", re.DOTALL)
_CODE_BLOCK = re.compile(r"<(style|script)\b[^>]*>.*?</\1>", re.DOTALL | re.IGNORECASE)
_IMPORT = re.compile(r"^\s*(?:import|export)\b[^;\n]*\bfrom\b[^\n]*$", re.MULTILINE)
_STYLE = re.compile(r"\b(?:className|class|style|d|viewBox|src|href)=(?:\"[^\"]*\"|'[^']*'|\{`[^`]*`\})")
# Text between two tags, or a quoted string: in the order they stand in the file.
_TEXT = re.compile(
    r">([^<>{}]+)<|\"((?:[^\"\\\n]|\\.)*)\"|'((?:[^'\\\n]|\\.)*)'|`((?:[^`\\]|\\.)*)`", re.DOTALL
)
_META = re.compile(r"<meta\b[^>]*\bcontent=\"([^\"]{15,})\"", re.IGNORECASE)
_PLAIN_WORD = re.compile(
    r"[^\W\d_]+(?:['\u2019][^\W\d_]+)?[,.;:!?)]*|\(?[^\W\d_]+\)?|&|[-\u2013\u2014]|[£$€]?\d[\d,.%]*"
)
_CODE_MARK = re.compile(r"=>|&&|\|\||===|[{};]\s*$|\bconst\b|\breturn\b|\$\{")
MIN_WORDS = 3
_MOSTLY = 0.75  # of a string's parts that must be plain words, or it is styling or code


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
    """The sentences in a page's code, one a line, each once."""
    body = _IMPORT.sub("", _COMMENT.sub(" ", text))
    said = [html.unescape(m) for m in _META.findall(body)]
    body = _STYLE.sub("", _CODE_BLOCK.sub(" ", body))
    for groups in _TEXT.findall(body):
        words = " ".join(html.unescape("".join(groups)).replace("\\n", " ").replace("\\", "").split())
        if _is_sentence(words):
            said.append(words)
    return "\n".join(dict.fromkeys(said))


def _is_sentence(words: str) -> bool:
    parts = words.split()
    if len(parts) < MIN_WORDS or _CODE_MARK.search(words):
        return False
    return sum(_PLAIN_WORD.fullmatch(p) is not None for p in parts) >= _MOSTLY * len(parts)


__all__ = ["MAX_SITE_FILES", "is_site_file", "pick_site_files", "site_words"]
