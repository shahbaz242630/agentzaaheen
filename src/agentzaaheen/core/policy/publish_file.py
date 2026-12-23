r"""The one Markdown file a publication adds, built by code from an accepted result (ADR-SEC-024 point 4).

Pure code: no network, no store, no model. The text was written by a model, perhaps from outside text, and
many sites **run** ``.md`` files as code (MDX, Liquid, Hugo, Nunjucks, Vue). So :func:`build_file` either
gives the exact file, or refuses with a plain-English reason (:class:`Refusal`). It never changes the words
to make them fit: the only change ever made is ``\r\n`` to ``\n`` and blank lines at the two ends.

**One file from a result with several parts.** The first part's title is the page's title (front matter). The
first part's text comes first; each further part follows as a section under its own title (``## title``), in
order. So everything the person accepted is in the file, and nothing else.

**What is code, and what is text.** ``{`` and ``<`` are safe only inside code, so everything rests on agreeing
with every Markdown engine about what code is. Only the two plain forms all of them read the same way count:

- a **fenced block**: three or more backticks or tildes at the very start of a line, at most one plain word
  after them, closed by exactly the same mark, also at the very start. One that is indented, quoted,
  in a list, never closed or oddly closed is refused, not guessed at;
- a **code span** opened and closed on one line. A backtick with no partner on its line is refused (it could
  pair with one further down and turn "code" into text), and so is one after a backslash. A span holding ``|``
  counts as text: in a table the row is cut at the ``|`` first.

Code by four spaces of indent is **text** here (MDX reads it as text).

**Refused in the text:** ``<`` followed by anything but a space (tags, comments, ``<https://...>``, JSX),
``{``, lines starting ``import`` or ``export``, images, and any link not written as plain ``https://`` in the
usual way: reference links and definitions, ``//host``, ``javascript:``, ``data:``, ``http://``, ``www.``.
**Refused even in code:** ``{{``, ``{%`` and ``<%`` (template engines run before Markdown is read). **Refused
everywhere:** control, bidirectional and invisible characters.

:func:`clean_folder` checks the folder the owner approves; :func:`slug_of` makes the file's name from the
title.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from uuid import UUID

MAX_FILE_CHARS = 100_000
MAX_TITLE_CHARS = 200
MAX_SLUG_CHARS = 60
MAX_FOLDER_CHARS = 100
MAX_FOLDER_DEPTH = 6


class FileCode(StrEnum):
    """Why a result cannot be a file. Safe to log, audit and show (each has plain words in :data:`SAYS`)."""

    EMPTY = "publish.nothing_to_publish"
    TOO_LONG = "publish.too_long"
    BAD_TITLE = "publish.bad_title"
    HIDDEN_CHARACTERS = "publish.hidden_characters"
    TEMPLATE_CODE = "publish.template_code"
    HTML = "publish.html"
    BRACES = "publish.braces"
    IMPORT_EXPORT = "publish.import_export"
    IMAGE = "publish.image"
    LINK = "publish.link"
    REFERENCE_LINK = "publish.reference_link"
    CODE_UNCLEAR = "publish.code_unclear"
    STARTS_LIKE_HEADER = "publish.starts_like_header"


_AGAIN = "Ask for the text again without it."
SAYS: dict[FileCode, str] = {
    FileCode.EMPTY: "This result has no title or no text, so there is nothing to publish.",
    FileCode.TOO_LONG: f"The text is longer than {MAX_FILE_CHARS:,} characters, the most one page may be.",
    FileCode.BAD_TITLE: f"A title must be one line of plain words, at most {MAX_TITLE_CHARS} characters, "
    "with no tags or curly brackets.",
    FileCode.HIDDEN_CHARACTERS: "The text holds characters nobody can see (control, text-direction or "
    f"invisible ones), which can hide words from the person approving it. {_AGAIN}",
    FileCode.TEMPLATE_CODE: "The text holds '{{', '{%' or '<%'. Many websites run those as code, even "
    f"inside a code example. {_AGAIN}",
    FileCode.HTML: "The text holds a '<' that a website could read as HTML. Only a '<' followed by a "
    f"space, or one inside a code example, is allowed. {_AGAIN}",
    FileCode.BRACES: "The text holds a '{' outside a code example. Some websites run what follows it as "
    f"code. {_AGAIN}",
    FileCode.IMPORT_EXPORT: "A line starts with 'import' or 'export'. Some websites run such a line as "
    "code. Ask for that sentence to be worded differently.",
    FileCode.IMAGE: "The text holds an image. Images are not published yet. Ask for the text again without "
    "it.",
    FileCode.LINK: "The text holds a link that is not a plain https:// address in the usual form "
    "[words](https://...). Links with spaces, brackets, titles or letters outside plain English in the "
    "address, http:// and www. addresses are refused. Ask for the link to be written in full, starting "
    "https://.",
    FileCode.REFERENCE_LINK: "The text holds a link or footnote defined elsewhere in it ('[words][1]' or "
    "'[1]:'), so where it leads is easy to miss. Ask for plain links: [words](https://...).",
    FileCode.CODE_UNCLEAR: "The text marks code in a way websites read differently: a code block must "
    "start and end at the very start of a line, and a ` must be closed on its own line. Ask for the code "
    "to be written that way.",
    FileCode.STARTS_LIKE_HEADER: "The text starts with a line of '---' or '+++', which a website could "
    f"read as the page's settings. {_AGAIN}",
}


@dataclass(frozen=True)
class Refusal:
    """Why no file was built: a code, and where (a line of the text), never the text itself."""

    code: FileCode
    line: int | None = None

    @property
    def says(self) -> str:
        """The reason in plain words, with the line when there is one."""
        where = "" if self.line is None else f" (Line {self.line} of the text.)"
        return SAYS[self.code] + where


@dataclass(frozen=True)
class BuiltFile:
    """The exact file, its title and every link in it, in the order they appear."""

    path: str
    title: str
    text: str
    links: tuple[str, ...]


class _RefusedError(Exception):
    def __init__(self, code: FileCode, line: int | None = None) -> None:
        super().__init__(code.value)
        self.refusal = Refusal(code, line)


# Invisible characters that carry meaning in real writing: joiners in Persian, Indic scripts and emoji.
_JOINERS = frozenset({"\u200c", "\u200d"})
_LINE_MARKS = frozenset({"\n", "\t"})
# Control, format (bidirectional marks and overrides, zero-width space, tags), surrogate, private, unassigned,
# and the two odd line ends.
_HIDDEN_KINDS = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
_TEMPLATE = ("{{", "{%", "<%")
_FENCE_OPEN = re.compile(r"^(`{3,}|~{3,})([A-Za-z0-9_+#.-]{0,40}) *$")
_FENCE_MARKS = ("```", "~~~")
_TICKS = re.compile(r"`+")
_IMPORT = re.compile(r"^\s*(?:import|export)(?![A-Za-z0-9_-])")
_TAG = re.compile(r"<(?! )")
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{0,30}:/")
# Addresses some engines turn into links by themselves, that are not https ones.
_BARE_BAD = re.compile(r"(?<![A-Za-z0-9])(?:www\.|mailto:|xmpp:)", re.IGNORECASE)
# An address standing in a sentence: all of it up to a space (or the end of a link's words) must be a good
# one.
_BARE_URL = re.compile(r"https://(?:(?!\]\()\S)*")
_URL = re.compile(
    r"https://[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})){1,8}(?::[0-9]{1,5})?"
    r"(?:[/?#][A-Za-z0-9/?#:@!$&'*+,;=._~%-]*)?"
)
_TRAILING = ".,;:!?*_~'\")]"  # after an address in a sentence: not part of it
_CODE = (
    "\x00"  # stands for a code span once it is known to be one (a control character, so never in the text)
)
_FOLDER_PART = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*$")


def clean_folder(folder: str) -> str | None:
    """The folder as it is kept (no slashes at its ends), or ``None`` if it may not be used.

    Plain ASCII parts that start with a letter, a digit or ``_``: so never ``..``, never hidden, never
    ``.github``.
    """
    plain = folder.strip().strip("/")
    parts = plain.split("/")
    if len(plain) > MAX_FOLDER_CHARS or len(parts) > MAX_FOLDER_DEPTH:
        return None
    if not all(_FOLDER_PART.fullmatch(part) and ".." not in part for part in parts):
        return None
    return plain


def slug_of(title: str, review_id: UUID) -> str:
    """A file name from the title: lower-case letters, digits and single dashes, cut at a word.

    A title with no letter this can spell (Arabic, Chinese, emoji) gives ``post-`` and eight characters of the
    result's id: always something, always the same for the same result.
    """
    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii").lower()
    slug = "-".join(re.findall(r"[a-z0-9]+", plain))
    if len(slug) > MAX_SLUG_CHARS:
        cut = slug[: MAX_SLUG_CHARS + 1].rpartition("-")[0]
        slug = cut or slug[:MAX_SLUG_CHARS]
    return slug or f"post-{review_id.hex[:8]}"


def build_file(
    parts: Sequence[tuple[str, str]], *, folder: str, day: date, review_id: UUID
) -> BuiltFile | Refusal:
    """The file for a result's ``parts`` (title, text) in ``folder``, dated ``day``; or why not."""
    try:
        return _built(parts, folder, day, review_id)
    except _RefusedError as exc:
        return exc.refusal


def _built(parts: Sequence[tuple[str, str]], folder: str, day: date, review_id: UUID) -> BuiltFile:
    if clean_folder(folder) != folder:  # checked when it was approved; never trusted here
        raise ValueError("the folder is not one a person could have approved")
    if not parts or not all(title.strip() and body.strip() for title, body in parts):
        raise _RefusedError(FileCode.EMPTY)
    if sum(len(title) + len(body) for title, body in parts) > MAX_FILE_CHARS:
        raise _RefusedError(FileCode.TOO_LONG)
    titles = [_title(title) for title, _ in parts]
    sections = [
        _trimmed(body) if n == 0 else f"## {titles[n]}\n\n{_trimmed(body)}"
        for n, (_, body) in enumerate(parts)
    ]
    body = "\n\n".join(sections)
    links = _checked(body)
    # JSON's double-quoted text is YAML's too; no control character can be in it (checked above).
    header = f"---\ntitle: {json.dumps(titles[0], ensure_ascii=False)}\ndate: {day.isoformat()}\n---\n"
    return BuiltFile(
        path=f"{folder}/{day.isoformat()}-{slug_of(titles[0], review_id)}.md",
        title=titles[0],
        text=f"{header}\n{body}\n",
        links=links,
    )


def _title(title: str) -> str:
    plain = title.strip()
    if len(plain) > MAX_TITLE_CHARS or "\n" in plain or "\r" in plain or "\t" in plain:
        raise _RefusedError(FileCode.BAD_TITLE)
    _no_hidden(plain, None)
    if "{" in plain or _TAG.search(plain):
        raise _RefusedError(FileCode.BAD_TITLE)
    return plain


def _trimmed(body: str) -> str:
    """The text with plain line ends and no blank lines at its two ends; every other character as it was."""
    lines = body.replace("\r\n", "\n").split("\n")
    while lines and not lines[0].strip():
        del lines[0]
    while lines and not lines[-1].strip():
        del lines[-1]
    return "\n".join(lines)


def _no_hidden(text: str, line: int | None) -> None:
    for char in text:
        if char in _JOINERS or char == "\t":
            continue
        if unicodedata.category(char) in _HIDDEN_KINDS:
            raise _RefusedError(FileCode.HIDDEN_CHARACTERS, line)


def _checked(body: str) -> tuple[str, ...]:
    """Every rule on the body, line by line; the links in it. Raises on the first line that breaks one."""
    lines = body.split("\n")
    if lines[0].strip() in {"---", "+++"}:
        raise _RefusedError(FileCode.STARTS_LIKE_HEADER, 1)
    links: dict[str, None] = {}
    fence: str | None = None
    opened = 0
    for number, line in enumerate(lines, start=1):
        _no_hidden(line, number)
        if any(mark in line for mark in _TEMPLATE):
            raise _RefusedError(FileCode.TEMPLATE_CODE, number)
        if fence is not None:
            if _closes(line, fence, number):
                fence = None
            continue
        opening = _FENCE_OPEN.fullmatch(line)
        if opening is not None:
            fence, opened = opening.group(1), number
            continue
        for link in _text_line(line, number):
            links[link] = None
    if fence is not None:
        raise _RefusedError(FileCode.CODE_UNCLEAR, opened)
    return tuple(links)


def _closes(line: str, fence: str, number: int) -> bool:
    """Whether ``line`` ends the block ``fence`` opened; one only some engines take as its end: refused."""
    mark = line.strip()
    if len(mark) < len(fence) or set(mark) != {fence[0]}:
        return False
    if line.rstrip() != fence:  # indented, or longer than the opening: engines differ on whether that ends it
        raise _RefusedError(FileCode.CODE_UNCLEAR, number)
    return True


def _text_line(line: str, number: int) -> list[str]:
    """One line outside a code block: its rules, and its links."""
    if any(mark in line for mark in _FENCE_MARKS) or "\\`" in line:
        raise _RefusedError(FileCode.CODE_UNCLEAR, number)
    text = _without_spans(line, number)
    if _TAG.search(text):
        raise _RefusedError(FileCode.HTML, number)
    if "{" in text:
        raise _RefusedError(FileCode.BRACES, number)
    if _IMPORT.match(text):
        raise _RefusedError(FileCode.IMPORT_EXPORT, number)
    if "![" in text:
        raise _RefusedError(FileCode.IMAGE, number)
    if "][" in text or "]:" in text:
        raise _RefusedError(FileCode.REFERENCE_LINK, number)
    return _links(text, number)


def _without_spans(line: str, number: int) -> str:
    """The line with each code span replaced by one mark. A backtick with no partner here is refused."""
    out: list[str] = []
    at = 0
    while (start := _TICKS.search(line, at)) is not None:
        end = next((t for t in _TICKS.finditer(line, start.end()) if len(t[0]) == len(start[0])), None)
        if end is None:
            raise _RefusedError(FileCode.CODE_UNCLEAR, number)
        inside = line[start.end() : end.start()]
        out += [line[at : start.start()], _CODE, inside + _CODE if "|" in inside else ""]
        at = end.end()
    out.append(line[at:])
    return "".join(out)


def _links(text: str, number: int) -> list[str]:
    """Every link in a line of text, each a plain https address; anything else that could be one: refused."""
    if _BARE_BAD.search(text):
        raise _RefusedError(FileCode.LINK, number)
    for scheme in _SCHEME.finditer(text):
        if not text.startswith("https://", scheme.start()):
            raise _RefusedError(FileCode.LINK, number)
    found: list[str] = []
    at = 0
    while True:
        inline, bare = text.find("](", at), text.find("https://", at)
        if inline == -1 and bare == -1:
            return found
        if inline != -1 and (bare == -1 or inline < bare):
            url = _URL.match(text, inline + 2)
            if url is None or not text.startswith(")", url.end()):
                raise _RefusedError(FileCode.LINK, number)
            found.append(url[0])
            at = url.end()
            continue
        word = _BARE_URL.match(text, bare)
        address = "" if word is None else word[0].rstrip(_TRAILING)
        if word is None or _URL.fullmatch(address) is None:
            raise _RefusedError(FileCode.LINK, number)
        found.append(address)
        at = word.end()


__all__ = [
    "MAX_FILE_CHARS",
    "MAX_TITLE_CHARS",
    "SAYS",
    "BuiltFile",
    "FileCode",
    "Refusal",
    "build_file",
    "clean_folder",
    "slug_of",
]
