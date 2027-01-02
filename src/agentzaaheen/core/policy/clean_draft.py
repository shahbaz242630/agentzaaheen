"""A finished result without what only its editor needs, before it becomes a file (F23).

A writer ties each outside claim to its link with a source number, lists its claims after the text, and code
adds its own notes: all three are for whoever checks the draft, none for the website's readers.
:func:`clean` takes out exactly those, and says what it took out. It runs **before** the file is built,
shown and signed, and gives the same answer for the same result every time: so the person reads, and their
passkey signs, the clean file itself, and nothing changes after that. The accepted result in Agent Zaaheen
stays as it was.

Nothing else is ever touched: no word of the text, no code example, no link's words, and no list of claims
that is not plainly one (:func:`~agentzaaheen.core.sdk.own_notes.split_claims`).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from agentzaaheen.core.sdk.own_notes import MARK, split_claims, split_notes

MARKS_OUT = "The source numbers in the text, such as [1]."
CLAIMS_OUT = "The writer's list of claims and sources after the text."
NOTES_OUT = "This app's own notes on the draft."
_RUN = rf"{MARK}(?:\s?,?\s?{MARK})*"
# Code between backticks stays; so do a link's words ("[1](https://...") and a definition ("[1]: ..").
_MARKS = re.compile(rf"(`[^`\n]*`)|[ \t]?(?:\({_RUN}\)|{_RUN}(?!\())")
_DEFINED = re.compile(rf"\s*{MARK}:")
_FENCE = re.compile(r"\s*(?:```|~~~)")


@dataclass(frozen=True)
class CleanDraft:
    """The parts as they would be published, and what was left out of them, in plain words."""

    parts: tuple[tuple[str, str], ...] = field(repr=False)
    left_out: tuple[str, ...] = ()


def _without_marks(text: str) -> str:
    lines, code = [], False
    for line in text.split("\n"):
        fence = _FENCE.match(line) is not None
        code ^= fence
        keep = code or fence or _DEFINED.match(line)
        lines.append(line if keep else _MARKS.sub(lambda m: m[1] or "", line))
    return "\n".join(lines)


def clean(parts: Sequence[tuple[str, str]]) -> CleanDraft:
    """Each (title, text) without source numbers, the list of claims, and this app's notes."""
    made, out = [], set()
    for title, body in parts:
        text, notes = split_notes(body)
        text, claims = split_claims(text)
        plain = _without_marks(title), _without_marks(text)
        out |= {NOTES_OUT} if notes else set()
        out |= {CLAIMS_OUT} if claims else set()
        out |= {MARKS_OUT} if plain != (title, text) else set()
        made.append(plain)
    return CleanDraft(tuple(made), tuple(w for w in (MARKS_OUT, CLAIMS_OUT, NOTES_OUT) if w in out))


__all__ = ["CLAIMS_OUT", "MARKS_OUT", "NOTES_OUT", "CleanDraft", "clean"]
