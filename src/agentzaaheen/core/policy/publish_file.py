r"""The one Markdown file a publication adds, built by code from an accepted result (ADR-SEC-024 point 4).

Pure code: no network, no store, no model. The text was written by a model, perhaps from outside text, and
many sites **run** ``.md`` files as code (MDX, Liquid, Hugo, Nunjucks, Vue). So :func:`build_file` either
gives the exact file, or refuses with a plain-English reason (:class:`Refusal`). It never changes the words
to make them fit: the only change ever made is ``\r\n`` to ``\n`` and blank lines at the two ends.

**One file from a result with several parts.** The first part's title is the page's title (front matter). Its
text comes first; each further part follows as a section under its own title (``## title``), in order.
So everything it is handed is in the file, and nothing else: what only an editor needs (source numbers, the
list of claims, this app's notes) was taken out before (:mod:`~agentzaaheen.core.policy.clean_draft`).

**Code examples are not special.** Markdown engines disagree about what code is, so this never asks: every
rule holds on every line and in every title, whatever stands around it. A code example with a tag or a brace
in it is refused, which is the accepted cost.

**Refused everywhere:** ``<`` not followed by a space, ``{``, lines starting ``import`` or ``export``,
images, reference links and definitions, character references (``&#58;``, ``&colon;``), characters nobody
can see, ``javascript:`` and its like, ``//host``, email addresses, and any link not written as plain
``https://`` in the usual way. Also every backslash but one before ``*``, ``_`` or ``#``: engines show that
same character, and none of the three can be part of ``://``, ``www.`` or ``@``.

**Commands to a website** are refused by where they stand, not by name, as each engine has its own. Nuxt's
``::iframe`` with a few lines of settings made a live page inside the page. A line, once its indent and any
quote, list, number or heading marks are taken off, may not begin with one of ``: ! @ % = ^ & ; / \ ?``,
``+++`` or ``[[``. That covers directives and containers (``::name``, ``:::``), admonitions, tabs and blocks
(``!!!``, ``???``, ``===``, ``///``), file includes (``@import``, ``@include``, ``@[code]``, ``!!!include``,
``/file``, ``;--8<--``), and comments and marks of Obsidian and Pandoc (``%%``, ``^id``). Inside a line,
``:name`` after a space or a mark, ``!!!include``, ``embed:file`` (a Gatsby add-on reads that file from the
build machine), ``[[`` and ``$$`` are refused.

**What is given back:** ``links`` is every ``https`` address in the file. ``names`` are bare names
(``example.com``) that some engines turn into links by themselves; engines differ on those, so that list is
a help, not a promise.

What is left about code is only for a readable page: a block's mark may be followed by one ordinary language
name (some sites give other words there a meaning), and every block must be closed.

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
    HTML = "publish.html"
    BRACES = "publish.braces"
    IMPORT_EXPORT = "publish.import_export"
    IMAGE = "publish.image"
    LINK = "publish.link"
    REFERENCE_LINK = "publish.reference_link"
    CHARACTER_CODE = "publish.character_code"
    BACKSLASH = "publish.backslash"
    CODE_BLOCK = "publish.code_block"
    COMMAND = "publish.website_command"
    STARTS_LIKE_HEADER = "publish.starts_like_header"


_AGAIN = "Ask for the text again without it."
_NO_SAMPLES = "Code samples with tags or curly brackets cannot be published yet."
SAYS: dict[FileCode, str] = {
    FileCode.EMPTY: "This result has no title or no text, so there is nothing to publish.",
    FileCode.TOO_LONG: f"The text is longer than {MAX_FILE_CHARS:,} characters, the most one page may be.",
    FileCode.BAD_TITLE: f"A title must be one line of at most {MAX_TITLE_CHARS} characters.",
    FileCode.HIDDEN_CHARACTERS: "The text holds characters nobody can see (control, text-direction, blank or "
    f"invisible ones), which can hide words from the person approving it. {_AGAIN}",
    FileCode.HTML: "The text holds a '<' that a website could read as a tag, even inside a code example. "
    f"{_NO_SAMPLES} Only a '<' followed by a space is allowed, as in 5 < 7.",
    FileCode.BRACES: "The text holds a '{'. Some websites run what follows it as code, even inside a code "
    f"example. {_NO_SAMPLES}",
    FileCode.IMPORT_EXPORT: "A line starts with 'import' or 'export'. Some websites run such a line as "
    "code, even inside a code example. Ask for that line to be worded differently.",
    FileCode.IMAGE: "The text holds an image. Images are not published yet. Ask for the text again without "
    "it.",
    FileCode.LINK: "The text holds an email address, a link that is not a plain https:// address in the "
    "usual form [words](https://...), or a word such as javascript: or data: that can start a harmful one. "
    "An address may not touch a curly quote or a long dash. Ask for each link to be written in full, "
    "starting https://.",
    FileCode.REFERENCE_LINK: "The text holds a link or footnote defined elsewhere in it ('[words][1]' or "
    "'[1]:'), so where it leads is easy to miss. Ask for plain links: [words](https://...).",
    FileCode.CHARACTER_CODE: "The text writes a character as a code, such as '&#58;' or '&amp;'. A website "
    "shows another character there, which can hide a link. Ask for the character itself.",
    FileCode.BACKSLASH: "The text holds a backslash. A website can drop it or read what follows as a "
    "code, which can hide a link. Ask for the text again without it, Windows paths too.",
    FileCode.COMMAND: "A line begins with a mark such as : ! @ % = / or ?, or the text holds :name, [[ or "
    "$$. Some websites take those as a command to load something. Ask for the line to begin with a word.",
    FileCode.CODE_BLOCK: "A code block is never closed, or its first line holds more than one ordinary "
    "language name (such as python). Ask for the block to be written plainly.",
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
    """The exact file, its title, every https link in it, and the bare names a site may link by itself."""

    path: str
    title: str
    text: str
    links: tuple[str, ...]
    names: tuple[str, ...]


class _RefusedError(Exception):
    def __init__(self, code: FileCode, line: int | None = None) -> None:
        super().__init__(code.value)
        self.refusal = Refusal(code, line)


# Characters nobody can see, besides Unicode's own control, format, private and unassigned ones: the rest of
# its Default_Ignorable_Code_Point list (DerivedCoreProperties.txt), and the blank Braille pattern.
_BLANKS = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0\ufff0-\ufff8"
    "\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
)
_HIDDEN_KINDS = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
# The three real writing needs: the joiners (Persian, Indic scripts, emoji) and the emoji mark. Each only
# right after a character it can belong to, so a row of them cannot carry a hidden message.
_JOINERS = frozenset({"\u200c", "\u200d"})
_EMOJI_MARK = "\ufe0f"
_TAG = re.compile(r"<(?! +[^\s|])")  # a space, and then more words: engines trim one that ends a piece
_IMPORT = re.compile(r"^\s*(?:import|export)(?![A-Za-z0-9_-])")
_CHARACTER_CODE = re.compile(r"&(?:#|[A-Za-z][A-Za-z0-9]*;)")
_BACKSLASH = re.compile(r"\\(?![*_#])")
# What a line may stand behind: indent, quote, list, number and heading marks, as often as they come.
_BEFORE_LINE = re.compile(r"(?:[\s>#]|[-*+](?=\s)|[0-9]{1,9}[.)](?=\s))*")
_LINE_COMMANDS = (*":!@%=^&;/\\?", "+++", "[[")
_COMMAND = re.compile(r"(?<![^\W_]):(?=[^\W\d_]|\[)|\[\[|\$\$|!!!\s*include|embed:(?=\S)", re.IGNORECASE)
_MARK = re.compile(r"(?:`{3,}|~{3,})(.*)")  # a run of three, wherever it stands, and what follows it
_LANGUAGES = frozenset(
    [
        "bash",
        "bat",
        "c",
        "console",
        "cpp",
        "cs",
        "csharp",
        "css",
        "csv",
        "dart",
        "diff",
        "dockerfile",
        "go",
        "html",
        "http",
        "ini",
        "java",
        "javascript",
        "js",
        "json",
        "kotlin",
        "kt",
        "lua",
        "makefile",
        "markdown",
        "md",
        "perl",
        "php",
        "plaintext",
        "powershell",
        "ps1",
        "py",
        "python",
        "r",
        "rb",
        "rs",
        "ruby",
        "rust",
        "scala",
        "sh",
        "shell",
        "sql",
        "swift",
        "text",
        "toml",
        "ts",
        "txt",
        "typescript",
        "xml",
        "yaml",
        "yml",
        "zsh",
    ]
)
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]{0,30}:/")
# What starts a link, or something worse, without being a plain https address.
_BAD_START = re.compile(
    r"javascript:|vbscript:|(?<![A-Za-z0-9])(?:www\.|(?:mailto|xmpp):|(?:data|file):(?=\S))", re.IGNORECASE
)
_HOST_ONLY = re.compile(r"//(?=\S)")
# An email address, which sites link too: something, an @, then a name with a dot and no number after it. So
# package@18.2, `@scope/package` and (@someone) are not one.
_MAIL = re.compile(r"[^\s/(\[]@[^\s@/]*\.(?=[^\s\d])")
# An address standing in a sentence: all of it up to a plain space (some engines stop at no other), or to the
# end of a link's words, must be a good one.
_TWO_IN_ONE = re.compile(r"//|[^/]@[\w.-]*\.")  # a second address or an email inside one: engines cut there
_WORD_END = re.compile(r"[ \t]|\]\(|$")
_LINK_START = re.compile(r"\]\(|https://")
_URL = re.compile(
    r"https://[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62})){1,8}(?::[0-9]{1,5})?"
    r"(?:[/?#][A-Za-z0-9/?#:@!&+,;=._~%-]*)?"  # no ' * or $: some engines end an address there
)
_TRAILING = ".,;:!?*_~'\")]"  # after an address in a sentence: not part of it
# Bare names some engines link by themselves (linkify): the endings they know, or any two letters.
_ENDINGS = frozenset(
    "biz com edu gov net org pro web xxx aero asia coop info museum name shop".split()  # noqa: SIM905
)
_MAX_NAME = 253  # a host name is never longer
_NAME_WORD = re.compile(r"[^\s<>|`~]+")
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
    links, names = _checked(titles[0], body)
    # JSON's double-quoted text is YAML's too; no control character can be in it (checked above).
    header = f"---\ntitle: {json.dumps(titles[0], ensure_ascii=False)}\ndate: {day.isoformat()}\n---\n"
    return BuiltFile(
        path=f"{folder}/{day.isoformat()}-{slug_of(titles[0], review_id)}.md",
        title=titles[0],
        text=f"{header}\n{body}\n",
        links=links,
        names=names,
    )


def _title(title: str) -> str:
    """The title on one line, under every rule the text is under."""
    plain = title.strip()
    if len(plain) > MAX_TITLE_CHARS or any(mark in plain for mark in "\n\r\t"):
        raise _RefusedError(FileCode.BAD_TITLE)
    _line(plain, None)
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
    if text.isascii() and text.replace("\t", " ").isprintable():
        return  # plain letters, digits and signs, none of them hidden: most lines, and the long ones quickly
    before = " "
    for char in text:
        if char in _JOINERS or char == _EMOJI_MARK:
            follows_mark = before == _EMOJI_MARK and char in _JOINERS  # a joined emoji: mark, then joiner
            if before in _JOINERS or before.isspace() or (before == _EMOJI_MARK and not follows_mark):
                raise _RefusedError(FileCode.HIDDEN_CHARACTERS, line)
            if char in _JOINERS and before.isascii():
                raise _RefusedError(FileCode.HIDDEN_CHARACTERS, line)
        elif char != "\t" and (unicodedata.category(char) in _HIDDEN_KINDS or _BLANKS.match(char)):
            raise _RefusedError(FileCode.HIDDEN_CHARACTERS, line)
        before = char


def _checked(title: str, body: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Every rule on every line; the links and bare names, the title's too. Raises at the first refusal."""
    lines = body.split("\n")
    if lines[0].strip() in {"---", "+++"}:
        raise _RefusedError(FileCode.STARTS_LIKE_HEADER, 1)
    links, names = (dict.fromkeys(found) for found in _line(title, None))
    marked = [number for number, line in enumerate(lines, start=1) if _MARK.search(line)]
    for number, line in enumerate(lines, start=1):
        more_links, more_names = _line(line, number)
        links |= dict.fromkeys(more_links)
        names |= dict.fromkeys(more_names)
    if len(marked) % 2:  # blocks open and close in pairs: the last one here is never closed
        raise _RefusedError(FileCode.CODE_BLOCK, marked[-1])
    return tuple(links), tuple(names)


def _line(line: str, number: int | None) -> tuple[list[str], list[str]]:
    """One line, whatever it is part of: every rule; its https links and its bare names."""
    _no_hidden(line, number)
    before = _BEFORE_LINE.match(line)
    begins = line if before is None else line[before.end() :]
    for code, wrong in (
        (FileCode.HTML, _TAG.search(line)),
        (FileCode.BRACES, "{" in line),
        (FileCode.IMPORT_EXPORT, _IMPORT.match(line)),
        (FileCode.IMAGE, "![" in line),
        (FileCode.CHARACTER_CODE, _CHARACTER_CODE.search(line)),
        (FileCode.BACKSLASH, _BACKSLASH.search(line)),
        (FileCode.REFERENCE_LINK, "][" in line or "]:" in line),
        (FileCode.LINK, _BAD_START.search(line) or _MAIL.search(line)),
        (FileCode.COMMAND, begins.startswith(_LINE_COMMANDS) or _COMMAND.search(line)),
    ):
        if wrong:
            raise _RefusedError(code, number)
    mark = _MARK.search(line)
    if mark is not None and mark[1].strip(" \t").lower() not in {"", *_LANGUAGES}:
        raise _RefusedError(FileCode.CODE_BLOCK, number)
    return _links(line, number)


def _links(text: str, number: int | None) -> tuple[list[str], list[str]]:
    """Every link in a line, each a plain https address (anything like one is refused), and its names."""
    if any(not text.startswith("https://", scheme.start()) for scheme in _SCHEME.finditer(text)):
        raise _RefusedError(FileCode.LINK, number)
    found: list[str] = []
    rest: list[str] = []  # what stands between the addresses
    at = 0
    while (start := _LINK_START.search(text, at)) is not None:
        rest.append(text[at : start.start()])
        if start[0] == "](":
            url = _URL.match(text, start.end())
            address, at = ("", at) if url is None else (url[0], url.end())
            whole = text.startswith(")", at)
        else:
            end = _WORD_END.search(text, start.start())
            at = len(text) if end is None else end.start()
            ticked = (
                start.start() > 0 and text[start.start() - 1] == "`"
            )  # `https://...`: not its closing mark
            address = text[start.start() : at].rstrip(_TRAILING + "`" if ticked else _TRAILING)
            whole = _URL.fullmatch(address) is not None
        if not whole or not address or _TWO_IN_ONE.search(address, 8):
            raise _RefusedError(FileCode.LINK, number)
        found.append(address)
    rest.append(text[at:])
    if any(_HOST_ONLY.search(piece) for piece in rest):
        raise _RefusedError(FileCode.LINK, number)
    return found, [name for piece in rest for name in _names(piece)]


def _names(text: str) -> list[str]:
    """The bare names in ``text`` some engines link, each with its path. Reads each character once."""
    found: list[str] = []
    for word in _NAME_WORD.findall(text):
        start = 0
        for at, char in enumerate(f"{word} "):
            if char != " " and (char in "._-" or unicodedata.category(char)[0] != "P"):
                continue
            name = word[start:at].strip("._-")
            if _links_itself(name):
                whole = word[start:] if char in ":/?#" else name
                found.append(whole.strip("._-" + _TRAILING))
                if whole is not name:
                    break  # the rest of the word is its path
            start = at + 1
    return found


def _links_itself(name: str) -> bool:
    ending = name.rpartition(".")[2].lower()
    known = ending in _ENDINGS or ending.startswith("xn--") or (len(ending) == 2 and ending.isalpha())
    return "." in name and len(name) <= _MAX_NAME and known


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
