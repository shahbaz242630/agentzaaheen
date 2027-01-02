"""A finished result without what only its editor needs, before it becomes a file (F23).

A writer ties each outside claim to its link with a source number, lists its claims after the text, and code
adds its own notes: all three are for whoever checks the draft, none for the website's readers.
:func:`clean` takes out exactly those, and says what it took out. It runs **before** the file is built,
shown and signed, and gives the same answer for the same result every time: so the person reads, and their
passkey signs, the clean file itself, and nothing changes after that. The accepted result in Agent Zaaheen
stays as it was.

Nothing else is ever touched: no word of the text, no code example, no link's words, and no list of claims
that is not plainly one (:func:`~agentzaaheen.core.sdk.own_notes.split_claims`). A source number goes only
where it stands behind a claim. One that the sentence needs ("According to [1], ...", "Press [1]"), that
touches a word (``rows[0]``) or that is no source number of ours stays: a sentence broken by code is worse
than a number left in, and :attr:`CleanDraft.still_in` shows each to the person before they sign.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field

from agentzaaheen.core.sdk.own_notes import MARK, split_claims, split_notes

MARKS_OUT = "The source numbers in the text, such as [1]."
CLAIMS_OUT = "The writer's list of claims and sources after the text."
NOTES_OUT = "This app's own notes on the draft."
MAX_SOURCE = (
    10  # links one finding may cite (core.runner.tool_loop's MAX_SOURCES): a higher number is no source
)
MAX_GONE = 30  # numbers taken out that are named to the person, each with the words before it
MAX_SHOWN = 5  # of the source numbers still in the text
_AROUND = 28  # characters shown on each side of one
_ENOUGH = 2  # words before a marker in the middle of a sentence
_NEAR = 60  # characters read on each side of one
_RUN = rf"{MARK}(?:(?:\s?,?\s?|\s(?:and|or|&)\s){MARK})*"
# Code between backticks stays; so do a link's words ("[1](https://...").
_MARKS = re.compile(rf"(?P<code>``[^\n]{{1,200}}?``|`[^`\n]+`)|[ \t]?(?P<marks>\({_RUN}\)|{_RUN})(?!\()")
_APART = re.compile(r"\]\s?(?:,|\s(?:and|or|&)\s)")  # two numbers with a comma or a word between them
_FENCE = re.compile(r"\s*(`{3,}(?=[^`]*$)|~{3,})")  # "```npm install```" on one line is no fence
_CODE = 4  # spaces more than the text around it that make a line code
_POINT = re.compile(r"((?:[-*\u2022]|\d{1,2}[.)])\s{1,4})\S")
_OPENS = re.compile(r"\W*(?:\d{1,2}\W*)?")  # nothing yet but a list, heading or quote mark
_LAST_WORDS = re.compile(r"(?:(\w+)[*_]*\s+)?[*_]*(\w+)[*_]*\Z")
_ENDS = re.compile(r"[\w)\"'\u2019\u201d%.!?\u2026`*]\Z")  # what a claim may end with
# Words that need what follows them: after these the number is part of the sentence.
_NEEDS = frozenset(
    (  # noqa: SIM905
        "a about add after an and are as at because before between both but by check choose click compare "
        "cover covers dial enter follow for from give gives hit if in into is like of on open or per pick "
        "press range read return returns see select tap than that the though to type under use via visit "
        "was were when where whereas which while with without"
    ).split()
)
_ARTICLES = frozenset({"a", "an", "the"})
# These too, but only right after one of those, or first: "see section [3]", never "has its own section [3]".
_LABELS = frozenset(
    (  # noqa: SIM905
        "appendix button chapter column example figure footnote gate key line note number option page "
        "part point ref reference row section source sources step table"
    ).split()
)


@dataclass(frozen=True)
class CleanDraft:
    """The parts as they would be published, and what was left out of them, in plain words."""

    parts: tuple[tuple[str, str], ...] = field(repr=False)
    left_out: tuple[str, ...] = ()
    still_in: tuple[str, ...] = field(default=(), repr=False)  # each number still there, in its own words


def _goes(found: re.Match[str]) -> bool:
    """Whether a marker stands behind a claim, so that the sentence is whole without it."""
    line, start, end = found.string, found.start("marks"), found.end("marks")
    numbers = [int(n) for n in re.findall(r"\d+", found["marks"])]
    before, after = line[max(0, start - _NEAR) : start], line[end : end + _NEAR]  # enough, and never slow
    touches = before[-1:].isalnum() or before[-1:] in {"_", "*"} or after[:1].isalnum() or after[:1] == "_"
    # "It works [1], [2] says so": the last one may open the next sentence.
    opens_next = after.lstrip()[:1].isalpha() and _APART.search(found["marks"]) is not None
    if touches or opens_next or not all(1 <= n <= MAX_SOURCE for n in numbers):
        return False
    said = before.rstrip()
    opens = start <= _NEAR and _OPENS.fullmatch(said) is not None
    if opens or _ENDS.search(said) is None:  # the line's first words, or what follows : , ( |
        return False
    if said[-1] in ".!?\u2026":  # "It helps. [1]" backs a claim; "It helps. [1] says so" is a subject
        return not after.lstrip()[:1].islower()
    if after.lstrip()[:1].isalpha() and len(re.split(r"[.!?\u2026:;,]", said)[-1].split()) < _ENOUGH:
        return False  # "Then [2] adds": one word before it, so it may be the subject
    words = _LAST_WORDS.search(said)
    if words is None:
        return True
    last, one_before = words[2].lower(), (words[1] or "").lower()
    return last not in _NEEDS and not (
        last in _LABELS and (not one_before or one_before in _NEEDS - _ARTICLES)
    )


def _prose(text: str) -> Iterator[tuple[str, bool]]:
    """Each line, and whether it is the writer's prose: not in a code block of any kind.

    Four spaces more than the text around it make code; under a list, that text starts after the point's sign.
    """
    fence, column = "", 0  # where the text of the list stands; 0: in no list
    for line in text.split("\n"):
        mark = _FENCE.match(line)
        if fence:
            yield line, False
            if mark and mark[1].startswith(fence) and not line.strip().strip(fence[0]):
                fence = ""
            continue
        words = line.strip()
        indent = len((line[: len(line) - len(line.lstrip())]).expandtabs(4)) if words else 0
        code = indent >= column + _CODE
        if words and not code:
            point = _POINT.match(words)
            column = indent + len(point[1]) if point else column if indent >= column else 0
        fence = mark[1] if mark else ""
        yield line, not code and not mark


def _without_marks(text: str, gone: list[str]) -> str:
    """``text`` without the numbers behind its claims; each goes into ``gone`` with the words before it."""

    def kept(found: re.Match[str]) -> str:
        if not found["marks"] or not _goes(found):
            return found[0]
        before = found.string[max(0, found.start("marks") - _AROUND) : found.start("marks")].strip()
        gone.append(f'{found["marks"]} after "{before}"')
        return ""

    return "\n".join(_MARKS.sub(kept, line) if prose else line for line, prose in _prose(text))


def _still(text: str) -> Iterator[str]:
    """Each source number still in the prose of ``text``, with a few words on both sides."""
    for line, prose in _prose(text):
        for found in _MARKS.finditer(line) if prose else ():
            if found["marks"]:
                start, end = max(0, found.start("marks") - _AROUND), found.end("marks")
                yield line[start : min(end, start + 70 - _AROUND) + _AROUND].strip()[:70]


def clean(parts: Sequence[tuple[str, str]]) -> CleanDraft:
    """Each (title, text) without source numbers, the list of claims, and this app's notes."""
    made, out, still = [], set(), dict[str, None]()
    gone: list[str] = []
    for title, body in parts:
        noted, _ = split_notes(body)
        text, claims = split_claims(noted)
        bare, more = split_notes(text) if claims else (text, ())  # notes a model copied before its list
        plain = _without_marks(title, gone), _without_marks(bare, gone)
        out |= {NOTES_OUT} if more or noted != body else set()
        out |= {CLAIMS_OUT} if claims else set()
        still |= dict.fromkeys(words for one in plain for words in _still(one))
        made.append(plain)
    left = [w for w in (CLAIMS_OUT, NOTES_OUT) if w in out]
    if gone:
        others = f"; and {len(gone) - MAX_GONE} more" if len(gone) > MAX_GONE else ""
        left.insert(0, f"{MARKS_OUT} Each one: {'; '.join(gone[:MAX_GONE])}{others}.")
    return CleanDraft(tuple(made), tuple(left), tuple(still)[:MAX_SHOWN])


__all__ = ["CLAIMS_OUT", "MARKS_OUT", "NOTES_OUT", "CleanDraft", "clean"]
