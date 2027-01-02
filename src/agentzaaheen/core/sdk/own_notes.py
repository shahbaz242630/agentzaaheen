"""What in an answer is its text, what is its list of claims, and what are this app's own notes.

Code adds plain notes under an answer ("2 of 5 points name no source."). Read at the end of a draft they
looked like a stray part of it (seen live, 2 Jan 2027), so they stand under one fixed line,
:data:`NOTES_HEAD`, that says what they are. Everything that tells the three parts of an answer apart asks
here:

- :func:`with_notes` and :func:`split_notes`: the notes, put under an answer and taken off again. Only notes
  under the fixed line are taken off: a line in brackets without it may be the writer's own.
- :func:`split_claims`: the list a writer adds after its text ("Claims and sources:"), for whoever checks
  it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

# In brackets and last, as the reviewer's rules describe code's notes. It has no "not" and no word of change,
# so a finding still compares with an earlier one (core.runner.repeats takes it out all the same).
NOTES_HEAD = "(The text ends above. What follows are this app's own notes on it, for its editor:)"

MARK = r"\[\s*\d{1,2}(?:\s*,\s*\d{1,2})*\s*\]"  # a source number: [1], [1, 2]
_POINT = re.compile(r"\s*(?:[-*\u2022]|\d{1,2}[.)])\s+\S")
_TAG = re.compile(
    rf"{MARK}|[\[(](?:the )?(?:project(?:'s)? )?brief[\])]|project(?:'s)? brief\W*$", re.IGNORECASE
)
_HEADING = re.compile(
    r"(?:(?:a |the )?list of )?(?:the )?claims"
    r"(?P<sources>(?: and| &|,) (?:their |the )?sources?| and where (?:they|each) (?:came|comes) from)?"
    r"\s*:?\s*(?:\([^()]{1,120}\))?\s*:?",
    re.IGNORECASE,
)


def with_notes(text: str, notes: Sequence[str], most: int) -> str:
    """``text`` with each of ``notes`` in brackets under the fixed line; the text is cut, never a note."""
    if not notes:
        return text
    said = "\n\n" + "\n".join([NOTES_HEAD, *(f"({note})" for note in notes)])
    return text[: max(1, most - len(said))] + said


def split_notes(body: str) -> tuple[str, tuple[str, ...]]:
    """(the text, this app's notes without their brackets); no notes when they are not the last lines."""
    text, head, rest = body.rpartition(NOTES_HEAD)
    lines = [line.strip() for line in rest.splitlines() if line.strip()]
    if not head or not all(line.startswith("(") and line.endswith(")") for line in lines):
        return body, ()
    return text.rstrip(), tuple(line[1:-1] for line in lines)


def split_claims(text: str) -> tuple[str, str]:
    """(the text, the list of claims after it with its heading); "" for a text that ends with none.

    Only a heading that says "claims", with nothing but a list up to the end. A heading that names no sources
    ("Claims:", also a part of an article on insurance) counts only when each point has its source beside it.
    """
    lines = text.splitlines()
    for at in range(len(lines) - 1, 0, -1):
        found = _HEADING.fullmatch(lines[at].strip().strip("#*_ ").replace("**", ""))
        if found is None:
            continue
        points = [line for line in lines[at + 1 :] if line.strip()]
        draft = "\n".join(lines[:at]).rstrip()
        listed = bool(points) and all(_POINT.match(line) for line in points)
        if not draft.strip() or not listed:
            return text, ""
        if found["sources"] is None and not all(_TAG.search(line) for line in points):
            return text, ""
        return draft, "\n".join(lines[at:])
    return text, ""


__all__ = ["MARK", "NOTES_HEAD", "split_claims", "split_notes", "with_notes"]
