"""A product document cut into short passages, each under the heading it sits in (ADR-037, F12 slice 1).

Only plain text is kept. Markdown (``.md``, ``.mdx``, ``.txt``) keeps its
headings as passage titles; HTML inside it (a README's logo banner) loses its
tags. A website page (``.astro``) loses its front matter,
scripts, styles, ``{...}`` expressions (values filled in at build time, which
we cannot see: a price written as ``{PLANS.monthly}`` is simply missing) and
tags; its ``<h1>``-``<h3>`` become headings and its list items lines.

Each passage holds at most :data:`MAX_PIECE_CHARS`, cut at a paragraph where
possible, then at a line, then at a space. It is titled with its heading path,
"file title > heading > sub-heading", so a search hit says where it came from
and a sub-section keeps the words of the section it sits in. A table too long
for one passage is cut between its rows, and each later passage repeats the
table's header row, so a row is never read without its column names. A
document gives at most :data:`MAX_PIECES` passages.

:data:`CUT_VERSION` names how documents are cut: when it changes, :func:`kept_id`
changes for every document, so the knowledge readers read every document again
(and ask for new meanings) on their next round, with no step by hand.

The text is still a document someone wrote: whoever reads a passage treats it
as data, never as instructions.
"""

from __future__ import annotations

import hashlib
import html
import re
from dataclasses import dataclass

DOC_SUFFIXES = (".md", ".mdx", ".txt", ".astro")
# Short passages: each one shown costs the server's CPU model about 7 s to read (~27 tokens a second).
MAX_PIECE_CHARS = 700
MAX_TITLE_CHARS = 200
MAX_PIECES = 200
# How documents are cut; raise it whenever a change here cuts the same file differently (see kept_id).
# 2: heading paths in titles; long tables cut between rows with their header row repeated (19 Dec 2026).
CUT_VERSION = 2
_SEPARATOR = " > "

_FRONT_MATTER = re.compile(r"\A---\s*\n.*?\n---\s*\n", re.DOTALL)
_BLOCKS = re.compile(r"<(script|style)\b.*?</\1\s*>", re.DOTALL | re.IGNORECASE)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_EXPRESSION = re.compile(r"\{[^{}]*\}")
_HEADING_TAG = re.compile(r"<h([1-3])\b[^>]*>(.*?)</h\1\s*>", re.DOTALL | re.IGNORECASE)
_ITEM = re.compile(r"<li\b[^>]*>", re.IGNORECASE)
_BREAK = re.compile(r"</?(p|div|section|ul|ol|br|tr|table|article|header|footer)\b[^>]*>", re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")
_MD_HEADING = re.compile(r"^(#{1,3})\s+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_SPACES = re.compile(r"[ \t\f\v]+")
_TABLE_RULE = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?$")  # a Markdown table's "|---|---|"


@dataclass(frozen=True)
class DocPiece:
    """One passage: where it sits (``title``) and its words."""

    title: str
    body: str


def is_doc(path: str) -> bool:
    """Whether ``path`` is a kind of document this module can read."""
    return path.lower().endswith(DOC_SUFFIXES)


def kept_id(blob_id: str) -> str:
    """The id a document's passages are kept under: its git blob id and :data:`CUT_VERSION` together.

    40 hex characters, like a blob id. A changed file, or a change in how files are cut, gives a new id,
    so the reader reads the document again; an unchanged file cut the same way keeps its id.
    """
    return hashlib.sha1(f"cut {CUT_VERSION}\0{blob_id}".encode(), usedforsecurity=False).hexdigest()


def doc_words(path: str, text: str) -> str:
    """The document's words in reading order, for a reader with little room (a page without its code)."""
    if not path.lower().endswith(".astro"):
        return text
    return re.sub(r"\n\s*\n+", "\n\n", _astro_text(text)).strip()


def doc_pieces(path: str, text: str) -> list[DocPiece]:
    """``text`` (the file at ``path``) as titled passages, in order; none if it holds no words."""
    plain = _astro_text(text) if path.lower().endswith(".astro") else _markdown_text(text)
    sections = _sections(plain)
    name = next((heading for level, heading in sections if level == 1 and heading), None) or path
    pieces: list[DocPiece] = []
    above: list[tuple[int, str]] = []  # the headings this section sits under, its own last
    for (level, heading), body in zip(sections, _bodies(plain), strict=True):
        if heading:
            above = [(at, words) for at, words in above if at < level] + [(level, heading)]
        title = _title(name, [words for _, words in above if words != name])
        for chunk in _chunks(body):
            pieces.append(DocPiece(title=title, body=chunk))
            if len(pieces) == MAX_PIECES:
                return pieces
    return pieces


def _markdown_text(text: str) -> str:
    """A Markdown file's words: front matter, comments and any HTML tags taken out."""
    body = _COMMENT.sub(" ", _BLOCKS.sub(" ", _FRONT_MATTER.sub("", text)))
    return html.unescape(_TAG.sub("", body))


def _astro_text(text: str) -> str:
    """A website page's words, with its headings as Markdown headings and its list items as lines."""
    body = _FRONT_MATTER.sub("", text)
    body = _COMMENT.sub(" ", _BLOCKS.sub(" ", body))
    body = _EXPRESSION.sub("", body)
    body = _HEADING_TAG.sub(lambda m: f"\n\n{'#' * int(m.group(1))} {_TAG.sub('', m.group(2))}\n\n", body)
    body = _ITEM.sub("\n- ", body)
    body = _BREAK.sub("\n\n", body)
    return html.unescape(_TAG.sub("", body))


def _lines(text: str) -> list[tuple[int, str] | str]:
    """Each line as ``(level, heading)`` or plain text; headings inside code fences are text."""
    found: list[tuple[int, str] | str] = []
    fenced = False
    for line in text.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
            continue
        heading = None if fenced else _MD_HEADING.match(line)
        if heading:
            found.append((len(heading.group(1)), _clean(heading.group(2))))
        else:
            found.append(line)
    return found


def _sections(text: str) -> list[tuple[int, str]]:
    """Each section's heading (``(0, "")`` for words before the first heading)."""
    return [(0, "")] + [line for line in _lines(text) if isinstance(line, tuple)]


def _bodies(text: str) -> list[str]:
    """Each section's words, in the same order as :func:`_sections`."""
    bodies: list[list[str]] = [[]]
    for line in _lines(text):
        if isinstance(line, tuple):
            bodies.append([])
        else:
            bodies[-1].append(line)
    return ["\n".join(lines) for lines in bodies]


def _title(name: str, path: list[str]) -> str:
    """``name > heading > sub-heading`` in at most ``MAX_TITLE_CHARS``: middle headings go first."""
    parts = [name, *path]
    while len(parts) > 2 and len(_SEPARATOR.join(parts)) > MAX_TITLE_CHARS:  # name and own
        del parts[1]
    return _short(_SEPARATOR.join(parts), MAX_TITLE_CHARS)


def _chunks(body: str) -> list[str]:
    """``body`` in passages of at most ``MAX_PIECE_CHARS``, cut between paragraphs where possible."""
    paragraphs = [p for p in (_clean(block) for block in re.split(r"\n\s*\n", body)) if p]
    chunks: list[str] = []
    current = ""
    for paragraph in paragraphs:
        for part in _split_long(paragraph):
            if current and len(current) + 2 + len(part) > MAX_PIECE_CHARS:
                chunks.append(current)
                current = part
            else:
                current = f"{current}\n\n{part}" if current else part
    if current:
        chunks.append(current)
    return chunks


def _split_long(paragraph: str) -> list[str]:
    """A paragraph longer than a passage, cut between lines (a table: between rows), a long line at spaces.

    A table's later passages start with its header row again (when that row is short), so each row
    still reads with its column names.
    """
    if len(paragraph) <= MAX_PIECE_CHARS:
        return [paragraph]
    lines = paragraph.split("\n")
    header = _table_header(lines)
    parts: list[str] = []
    current = ""
    for at, line in enumerate(lines):
        repeat = header if header and at >= 2 and line.startswith("|") else ""  # header + rule
        room = MAX_PIECE_CHARS - (len(repeat) + 1 if repeat else 0)
        for piece in _split_spaces(line, room):
            if current and len(current) + 1 + len(piece) > MAX_PIECE_CHARS:
                parts.append(current)
                current = ""
            if not current and repeat:
                current = repeat
            current = f"{current}\n{piece}" if current else piece
    if current:
        parts.append(current)
    return parts


def _table_header(lines: list[str]) -> str:
    """A Markdown table's header row and rule (``| a | b |`` then ``|---|---|``), if short; else ``""``."""
    if len(lines) > 2 and lines[0].startswith("|") and _TABLE_RULE.match(lines[1]):
        header = f"{lines[0]}\n{lines[1]}"
        if len(header) <= MAX_PIECE_CHARS // 4:
            return header
    return ""


def _split_spaces(line: str, room: int) -> list[str]:
    """``line`` in pieces of at most ``room`` characters, cut at spaces where possible."""
    parts: list[str] = []
    rest = line
    while len(rest) > room:
        cut = rest.rfind(" ", 0, room)
        cut = cut if cut > room // 2 else room
        parts.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    return [*parts, rest] if rest else parts


def _clean(text: str) -> str:
    """Spaces squeezed and each line trimmed; blank lines dropped."""
    lines = (_SPACES.sub(" ", line).strip() for line in text.splitlines())
    return "\n".join(line for line in lines if line)


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
