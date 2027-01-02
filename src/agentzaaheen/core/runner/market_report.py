"""What a report on competitors leaves open, seen in the trials of 2 Jan 2027.

The Research agent's facts were right and its reports still came back, three rounds long. Code knows enough to
ask for what was missing, in the one question on wording that a run gets (``tool_loop``, ``WORDS``):

- **A part of the task left out** (:func:`untold`): the task names launches, prices, complaints and trends,
  the answer tells of prices only and does not say so.
- **No own price** (:func:`own_price`): competitors' prices with the project's own, which its brief gives,
  nowhere beside them.
- **Two places in one line** (:func:`mixed`): a number of the brief and one of a web page. Which place belongs
  to which number can not be told, and the reviewer took such a line for one without a source.
- **An older finding as a source** (``[earlier_findings]``): no source, only the agent's own words of before.
- **A note not answered** (:func:`unanswered`): the reviewer asked about a line that came back word for word.

These read words only. Whether a page says it stays the agent's to find; "the page does not say" is an answer.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from agentzaaheen.core.runner.source_prices import MARKER, has_amount
from agentzaaheen.core.sdk.own_notes import split_notes

MAX_LINES = 2  # of its own lines quoted back
MAX_QUOTE = 140
_MARKET = re.compile(r"\b(?:competitors?|the market|rivals?)\b", re.IGNORECASE)
_LISTED = re.compile(r"\(([a-z]{4,20}(?:, (?:and )?[a-z]{4,20}){2,7})\)")
# Other words for what a task names. A part with none here is known by its own first letters.
_ALSO = {
    "launches": r"launch|releas|introduc|new feature|rolled out|added|announc",
    "prices": r"pric|cost|plan",
    "complaints": r"complain|critici|unhappy|negative|dislike|slow",
    "trends": r"trend|the market|industry|growing|demand",
}
_STEM = 5
_OWN_PRICE = re.compile(
    r"\b(?:prices?|pricing|priced|costs?|subscription|an? month|an? year|per month)\b", re.I
)
_BRIEF = re.compile(r"[\[(](?:from )?(?:the )?(?:project(?:'s)? )?brief[\])]", re.IGNORECASE)
_OLDER = re.compile(r"\[\s*(?:your |my )?earlier[ _]findings?\s*\]", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_FIGURE = re.compile(r"\d{4}-\d\d-\d\d|\d+(?:[.,]\d+)*")
_NAME = re.compile(r"\b[A-Z][a-z]{3,}\b")
_ALIKE = 2  # figures and names that a note and a line share, one of them a figure


def _plain(text: str) -> str:
    return " ".join(MARKER.sub("", text).lower().split()).strip(" -*.")


def untold(task: str, text: str) -> tuple[str, ...]:
    """The parts a market task names in brackets that ``text`` is silent on; none when it has none of them."""
    listed = _LISTED.search(task) if _MARKET.search(task) else None
    if listed is None:
        return ()
    parts = [part.removeprefix("and ") for part in listed[1].split(", ")]
    said = text.lower()
    missing = [p for p in parts if not re.search(rf"\b(?:{_ALSO.get(p, re.escape(p[:_STEM]))})", said)]
    return tuple(missing) if len(missing) < len(parts) else ()


def own_price(task: str, text: str, brief: str) -> str:
    """The brief's sentence with the project's own price, when ``text`` gives others' and not that; or ""."""
    if not _MARKET.search(task) or not any(has_amount(x) and MARKER.search(x) for x in text.splitlines()):
        return ""
    priced = [s.strip() for s in _SENTENCE.split(brief) if has_amount(s) and _OWN_PRICE.search(s)]
    if len(priced) != 1 or len(priced[0]) > MAX_QUOTE or _BRIEF.search(text):
        return ""  # several prices: which is meant is not for code to say
    return priced[0].rstrip(".")


def mixed(text: str) -> tuple[str, ...]:
    """The lines that hold numbers of the brief and of a web page together."""
    return tuple(
        line.strip()
        for line in text.splitlines()
        if _BRIEF.search(line) and MARKER.search(line) and len(_FIGURE.findall(MARKER.sub("", line))) > 1
    )


def _anchors(text: str) -> tuple[frozenset[str], frozenset[str]]:
    return frozenset(_FIGURE.findall(MARKER.sub("", text))), frozenset(_NAME.findall(text))


def unanswered(points: Sequence[str], before: str, text: str) -> tuple[str, ...]:
    """The lines a reviewer's note speaks of that stand in ``text`` as before, with nothing new on them."""
    old = {_plain(s): s.strip() for s in _SENTENCE.split(split_notes(before)[0]) if _plain(s)}
    now = {_plain(s): s for s in _SENTENCE.split(text) if _plain(s)}
    fresh = [_anchors(s) for plain, s in now.items() if plain not in old]
    found: dict[str, None] = {}
    for point in points:
        figures, names = _anchors(point)
        meant = [
            line for plain, line in old.items()
            if plain in now and (own := _anchors(line))[0] & figures
            and len(own[0] & figures) + len(own[1] & names) >= _ALIKE
        ]  # fmt: skip
        if meant and not any(f & figures or n & names for f, n in fresh):
            best = max(meant, key=lambda line: len(_anchors(line)[0] & figures))
            found[best] = None
    return tuple(found)


def _quoted(line: str) -> str:
    return f'"{line[:MAX_QUOTE]}{"..." if len(line) > MAX_QUOTE else ""}"'


def asks(  # the answer, and what it was written for
    text: str, *, task: str, brief: str, points: Sequence[str] = (), before: str = ""
) -> list[str]:
    """What the run is told about its report, each in a sentence or two."""
    said = []
    if same := unanswered(points, before, text):
        said.append(
            f"A reviewer's note is not answered: {' and '.join(map(_quoted, same[:MAX_LINES]))} came back as "
            "it was. Change it as the note says. When no page you opened says it, write so: "
            '"The page does not say ...".'
        )
    if parts := untold(task, text):
        named = " and ".join(filter(None, (", ".join(parts[:-1]), parts[-1])))
        said.append(
            f"The task also names {named}, and your answer says nothing about that. Add one line: what a "
            "page you opened says, with its source number, or that it was not checked in this run."
        )
    if price := own_price(task, text, brief):
        said.append(
            f'Add the project\'s own price on a line of its own, ending with (project brief): "{price}". Say '
            "what differs between the plans, like yearly or monthly payment."
        )
    if lines := mixed(text) if _MARKET.search(task) else ():  # a draft for readers names no places
        said.append(
            f"Numbers from two places stand in one line: {_quoted(lines[0])}. Write one line for each place, "
            "each ending with its own: (project brief), or the source number."
        )
    if _OLDER.search(text):
        said.append(
            "[earlier_findings] is no source: take out what rests on it, or say only what changed since then."
        )
    return said


def notes(text: str) -> tuple[str, ...]:
    """The note on a finding that still gives an older one as its source."""
    return ("What it ties to [earlier_findings] is an older finding of its own, not read now.",) * bool(
        _OLDER.search(text)
    )


__all__ = ["asks", "mixed", "notes", "own_price", "unanswered", "untold"]
