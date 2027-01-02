"""How many points of an answer make a claim and name no source, counted fairly (2 Jan 2027).

The count is a note for whoever reads the answer. It called a draft's own advice ("Name a trusted contact.")
and claims sourced a few lines further on "points with no source", so the reviewer sent good drafts back. A
point is left out of the count when it

- has its source number, or says that it is from the project's brief;
- stands in a list whose opening line has the source number ("The guide gives three steps [1]:");
- tells the reader to do something and states no figure or finding: there is nothing to prove;
- is said again in a line that has its source number, with the same figures (a list of claims after the
  text).

When in doubt a point is counted. These read words only: whether a source backs a point is not known here.
"""

from __future__ import annotations

import re

from agentzaaheen.core.runner.source_prices import MARKER

_POINT = re.compile(r"^\s*(?:[-*\u2022]|\d{1,2}[.)])\s+(?=\S)")  # a bullet or numbered line
_FROM_BRIEF = re.compile(  # "[Project Brief]", ": project brief"
    r"[\[(](?:the )?(?:project(?:'s)? )?brief[\])]|: (?:the )?project(?:'s)? brief\W*$", re.IGNORECASE
)
# Words that open advice. Those that may be a thing ("List prices rose") need a word like "all" or "your".
_ADVICE = re.compile(
    r"(?:(?:always|never|do not|don['\u2019]t|please|then|first,?)\s+)?(?:"
    r"(?:keep|make sure|designate|choose|write|tell|ask|decide|add|avoid|create|consider|remember|encrypt"
    r"|gather|appoint|involve|agree|ensure|centrali[sz]e|organi[sz]e|put|pick)\b"
    r"|use\s+(?!(?:is|was|of|has|cases?|grew|fell)\b)"
    r"|(?:list|name|review|check|plan|store|share|test|set|update|save)\s+"
    r"(?:up\s+)?(?:a|an|the|all|every|each|your|any|one|it|them|this|these|regularly|often)\b"
    r"|(?:list|name|review|check|plan|store|share|update|save)\s+regularly\b"
    r")",
    re.IGNORECASE,
)
_STATES = re.compile(
    r"\d|\b(?:because|studies|study|research|experts?|survey|proven|percent|most|many)\b", re.IGNORECASE
)
_WORD = re.compile(r"[^\W\d_]{5,}")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_NOT = re.compile(r"\b(?:no|not|none|never|nothing|without|cannot)\b|n['\u2019]t\b", re.IGNORECASE)
_STEM = 6  # letters compared, so "encrypted" is "encryption"
_SAME = 0.6  # of a point's words that the line with the source has too
_ENOUGH = 3  # words, or a short point is the same as anything
MAX_BACKED = 40  # lines with a source compared with, the last ones: a list of claims stands at the end


def _stems(text: str) -> frozenset[str]:
    return frozenset(word[:_STEM] for word in _WORD.findall(text.lower()))


def _said(text: str) -> tuple[frozenset[str], frozenset[str], bool]:
    plain = MARKER.sub("", _POINT.sub("", text))
    return _stems(plain), frozenset(_NUMBER.findall(plain)), _NOT.search(plain) is not None


def _advice(line: str) -> bool:
    plain = _POINT.sub("", line).lstrip("*_ ")
    return _ADVICE.match(plain) is not None and _STATES.search(plain) is None


def unsourced(body: str) -> tuple[int, int]:
    """(points that make a claim and name no source, all points) in an answer's text."""
    lines = [line for line in body.splitlines() if line.strip()]
    backed = {_said(line) for line in [line for line in lines if MARKER.search(line)][-MAX_BACKED:]}
    bare = points = 0
    under = False  # the list's opening line has a source number
    for line in lines:
        marked = MARKER.search(line) is not None
        if not _POINT.match(line):
            under = marked and line.rstrip("*_ ").endswith(":")
            continue
        points += 1
        if marked or under or _FROM_BRIEF.search(line) or _advice(line):
            continue
        words, numbers, denies = _said(line)
        bare += not any(
            len(words) >= _ENOUGH
            and len(words & theirs) >= _SAME * len(words)
            and numbers <= figures
            and denies is no
            for theirs, figures, no in backed
        )
    return bare, points


__all__ = ["unsourced"]
