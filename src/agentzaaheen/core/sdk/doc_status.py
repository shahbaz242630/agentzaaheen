"""What a project's own document says, block by block, and which of it is not there yet.

The counterpart of :mod:`~agentzaaheen.core.sdk.site_status` for a README or a
product document. :func:`read_document` is the **one rule** for "this text is
planned"; the scout uses it for quotes, for the list of planned things and for
its checks. A block is a paragraph, a list item or a table row, its wrapped
lines joined and its markup taken away. It is

- **planned** under a heading that says only that ("Roadmap", "Coming soon"),
  or when it says so itself ("Shared lists (coming soon)", "Coming soon: ...");
- **live** otherwise: also under "Done" inside a roadmap, and when it is ticked
  off or marked as done;
- **unsure** where a document leaves doubt: struck out, or under a bold line
  inside a roadmap, which may start another part.

The planned thing is the whole item: "Payments: Apple Pay" plans Apple Pay, not
payments. "Will" alone plans nothing: "it will remind you" is said of things
that work. Code blocks, images and comments say nothing about a product.
The words are untrusted text.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from enum import StrEnum

from agentzaaheen.core.sdk.site_status import is_planned


class Status(StrEnum):
    """Whether what a block says is there today."""

    LIVE = "live"
    UNSURE = "unsure"
    PLANNED = "planned"


@dataclass(frozen=True)
class Block:
    """``text`` without markup; ``item``: the thing it lists, without its status, if it lists one.

    ``opening``: it stands before the document's first part, where a README says what the project is.
    """

    text: str
    status: Status
    item: str = ""
    opening: bool = False


_IMAGE = re.compile(r"!\[[^\[\]\n]{0,300}\](?:\([^()\n]{0,500}\)|\[[^\[\]\n]{0,100}\])")
_LINK = re.compile(r"\[([^\[\]\n]{0,300})\](?:\([^()\n]{0,500}\)|\[[^\[\]\n]{0,100}\])")
_FOOTNOTE = re.compile(r"\[\^[^\[\]\n]{1,40}\]:?")
_TAG = re.compile(r"</?[A-Za-z][^<>]{0,500}>")
_SIGNS = re.compile(r"[*`]|~~|(?<!\w)_+|_+(?!\w)")

_FENCE = re.compile(r"\s{0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r"\s{0,3}(#{1,6})\s+(\S.*)")
_HTML_HEADING = re.compile(r"\s*<h([1-6])\b[^<>]{0,300}>(.{1,300}?)</h[1-6]>\s*", re.IGNORECASE)
_BOLD_LINE = re.compile(r"\s*(\*\*|__)([^*_]{1,80})\1\s*:?\s*")
_UNDERLINE = re.compile(r"\s{0,3}(=+|-{2,})\s*")
_RULE = re.compile(r"[\s*_=-]+")
_REFERENCE = re.compile(r"\s{0,3}\[[^\[\]\n]{1,100}\]:\s")
_ITEM = re.compile(r"\s*(?:[-*+]|\d{1,3}[.)])\s+(\S.*)")
_TABLE_RULE = re.compile(r"[|\s:-]+")
_BOX = re.compile(r"\[([ xX])\]\s+")
_TICK = re.compile(r"[\u2705\u2611\u2714]\ufe0f?|:(?:white|heavy)_check_mark:|:ballot_box_with_check:")
_STRUCK = re.compile(r"~~.{1,500}~~[.\s]*|<(?:del|s)>.{1,500}</(?:del|s)>[.\s]*", re.IGNORECASE)
_BOLD_LEVEL = 7  # below every real heading

_PLANS = re.compile(
    r"(?:\w+ )?road ?map|(?:what (?:is|s) )?(?:planned|upcoming)(?: features?| work)?|planned for later"
    r"|future(?: features?| plans?| work)?|not (?:yet )?(?:built|there|done)(?: yet)?|not yet"
)
_DONE = re.compile(
    r"(?:already |now |recently )?(?:done|completed?|finished|shipped|released|launched|implemented|live"
    r"|available)(?: now| today| already| features?| items?)?"
)
_TAIL = re.compile(r"\(([^()]{1,60})\)[\s.]*\Z|(?:: | - | ?[\u2013\u2014] ?)([^:()\u2013\u2014]{1,60})\Z")
_COMMA_TAIL = re.compile(r", ([^,]{1,60})\Z")
_HEAD = re.compile(r"([^:\n]{1,40}):\s+(\S.*)", re.DOTALL)
_ONE_SENTENCE = re.compile(r"[^.!?]*[.!?]*")


# Documents that say what should be built, by a word in their name or title. Only words that mean little else:
# "Plans" is what a price page is called, and "system requirements" are what a customer's computer needs.
_PLAN_WORDS = re.compile(
    r"(?<![^\W_])(?:brd|prd|srs|frd|rfc|(?<!system )(?<!system-)requirements?|specification|proposal"
    r"|blueprint|roadmap|(?:project|product|build|business|implementation) plan|(?:statement|scope) of work"
    r"|lastenheft|pflichtenheft|anforderung\w*|cahier des charges|exigences|requisitos|requisiti|vereisten"
    r"|wymagania|gereksinim\w*|требовани\w*|متطلبات)(?![^\W_])|要件|要求仕様|需求|요구사항",
    re.IGNORECASE,
)


def is_plan_document(name: str, title: str) -> bool:
    """Whether a document says what should be built, told by its name or title; ``False`` when unsure."""
    return any(_PLAN_WORDS.search(re.sub(r"[_-]+", " ", words)) is not None for words in (name, title))


def without_markup(text: str) -> str:
    """The words a reader sees: no images, tags, link targets, footnotes, entities or emphasis signs."""
    text = _LINK.sub(r"\1", _IMAGE.sub(" ", _FOOTNOTE.sub("", _without_comments(text))))
    text = _LINK.sub(r"\1", text)  # a badge is an image inside a link
    return " ".join(html.unescape(_SIGNS.sub("", _TAG.sub("", text))).split())


def _without_comments(text: str) -> str:
    """The text without ``<!-- ... -->``; one that is never closed stays. Each end is looked for once."""
    kept: list[str] = []
    at = 0
    while (start := text.find("<!--", at)) >= 0 and (end := text.find("-->", start + 4)) >= 0:
        kept += [text[at:start], " "]
        at = end + 3
    return "".join(kept) + text[at:]


def said_status(words: str) -> Status | None:
    """What words that say *only* a status say ("Roadmap 2031", "v1.0 (shipped)", "done"); else ``None``."""
    tail = _TAIL.search(words)
    if tail and tail.group(1) and (inside := said_status(tail.group(1))):
        return inside
    plain = " ".join(re.sub(r"[^\w ]+|\bv?\d+\b", " ", words.lower()).split())
    if _DONE.fullmatch(plain):
        return Status.LIVE
    return Status.PLANNED if is_planned(words) or _PLANS.fullmatch(plain) else None


def read_document(text: str) -> list[Block]:
    """The document's blocks in reading order."""
    return _Reader().read(_without_comments(text).splitlines())


class _Reader:
    """One pass over the lines; it keeps the headings we are under and the block that is still open."""

    def __init__(self) -> None:
        self._blocks: list[Block] = []
        self._under: list[tuple[int, Status]] = []  # headings, outermost first
        self._open: list[str] = []
        self._is_item = False

    def read(self, lines: list[str]) -> list[Block]:
        fence, blank, skip = "", True, False
        for n, raw in enumerate(lines):
            following = lines[n + 1] if n + 1 < len(lines) else ""
            was_blank, blank = blank, not raw.strip()
            if skip:
                skip = False
            elif fence:
                fence = "" if raw.strip().startswith(fence) else fence
            elif opening := _FENCE.match(raw):
                self._close()
                fence = opening.group(1)
            elif blank or _REFERENCE.match(raw):
                self._close()
            elif was_blank and raw.startswith(("    ", "\t")) and not self._is_item:
                continue  # an indented code block
            elif self._heading(raw, following):
                skip = _UNDERLINE.fullmatch(following) is not None and not raw.lstrip().startswith("#")
            elif _RULE.fullmatch(raw):
                self._close()
            elif raw.lstrip().startswith("|"):
                self._row(raw, header=_is_table_rule(following))
            elif item := _ITEM.match(raw):
                self._close()
                self._open, self._is_item = [item.group(1)], True
            else:
                if self._is_item and not raw[0].isspace():
                    self._close()  # not indented: words of its own, not the item's
                self._is_item = self._is_item and bool(self._open)
                self._open.append(raw.strip())
        self._close()
        return self._blocks

    @property
    def _status(self) -> Status:
        return self._under[-1][1] if self._under else Status.LIVE

    def _heading(self, raw: str, following: str) -> bool:
        """Whether the line is a heading; if so, what stands under it has its status."""
        if found := _HEADING.match(raw):
            level, words = len(found.group(1)), found.group(2).rstrip("# ")
        elif found := _HTML_HEADING.fullmatch(raw):
            level, words = int(found.group(1)), found.group(2)
        elif found := _BOLD_LINE.fullmatch(raw):
            level, words = _BOLD_LEVEL, found.group(2)
        elif (
            (line := _UNDERLINE.fullmatch(following))
            and not self._open
            and not _ITEM.match(raw)
            and "|" not in raw
        ):
            level, words = (1 if "=" in line.group(1) else 2), raw
        else:
            return False
        self._close()
        words = without_markup(words)
        while self._under and self._under[-1][0] >= level:
            self._under.pop()
        inherited = Status.UNSURE if level == _BOLD_LEVEL and self._status is Status.PLANNED else self._status
        self._under.append((level, said_status(words) or inherited))
        self._is_item = False
        if words:
            self._blocks.append(Block(words, Status.LIVE if self._status is Status.LIVE else Status.UNSURE))
        return True

    def _row(self, raw: str, *, header: bool) -> None:
        self._close()
        if _is_table_rule(raw):
            return
        cells = [c for c in (without_markup(c) for c in raw.strip().strip("|").split("|")) if c]
        if not cells:
            return
        said = next((s for s in map(said_status, cells[1:]) if s), None)
        status = said or self._status
        self._blocks.append(Block(" | ".join(cells), status, "" if header else cells[0]))

    def _close(self) -> None:
        """End the open paragraph or item and keep it with its status."""
        lines, is_item = self._open, self._is_item
        self._open = []
        if not lines:
            return
        raw = " ".join(lines)
        ticked = False
        if is_item and (box := _BOX.match(raw)):
            ticked, raw = box.group(1) != " ", raw[box.end() :]
        ticked = ticked or (is_item and _TICK.search(raw) is not None)
        words = without_markup(_TICK.sub("", raw))
        if not words:
            return
        said, thing = _own_status(words, is_item=is_item)
        status = said or self._status
        if _STRUCK.fullmatch(raw.strip()):
            status = Status.UNSURE
        elif ticked:
            status = Status.LIVE
        listed = is_item or (said is Status.PLANNED and thing != words)
        opening = all(level == 1 for level, _ in self._under)
        self._blocks.append(Block(words, status, thing if listed else "", opening))


def _is_table_rule(line: str) -> bool:
    return "-" in line and "|" in line and _TABLE_RULE.fullmatch(line) is not None


def _own_status(words: str, *, is_item: bool) -> tuple[Status | None, str]:
    """What a block says of its own status, and its words without that."""
    if (head := _HEAD.fullmatch(words)) and (said := said_status(head.group(1))):
        return said, head.group(2)
    if is_item or _ONE_SENTENCE.fullmatch(words):
        if (tail := _TAIL.search(words.rstrip("."))) and (
            said := said_status(tail.group(1) or tail.group(2))
        ):
            return said, words[: tail.start()].strip()
        if (tail := _COMMA_TAIL.search(words.rstrip("."))) and said_status(tail.group(1)) is Status.PLANNED:
            return Status.PLANNED, words[: tail.start()].strip()
    return None, words


__all__ = ["Block", "Status", "is_plan_document", "read_document", "said_status", "without_markup"]
