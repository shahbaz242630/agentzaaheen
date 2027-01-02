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

Each stays silent when it is not sure: a question on a good report costs a slow model minutes, and one that
names a wrong price does harm. Never for a text meant for readers (:func:`market`).

These read words only. Whether a page says it stays the agent's to find; "the page does not say" is an answer.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from agentzaaheen.core.runner.one_voice import for_readers
from agentzaaheen.core.runner.source_prices import MARKER, amounts_in, count_amounts, has_amount
from agentzaaheen.core.sdk.own_notes import split_notes

MAX_LINES = 2  # of its own lines quoted back
MAX_QUOTE = 140
_MARKET = re.compile(r"\b(?:competitors?|the market|rivals?)\b", re.IGNORECASE)
# Texts that go to readers under other names than those one_voice knows.
_PUBLIC = re.compile(
    r"\b(?:draft|write|create|compose|prepare|make)\b[^.?!\n]{0,80}"
    r"\b(?:updates?|copy|captions?|landing page|website|social|brochure|ads?)\b",
    re.IGNORECASE,
)
_LISTED = re.compile(r"\(([a-z]{4,20}(?:(?:, (?:and )?| and )[a-z]{4,20}){2,7})\)")
_LEFT_OUT = re.compile(
    r"\b(?:leave out|without|not|never|except|skip|ignore|no)\b[^.;:]{0,60}\Z", re.IGNORECASE
)
# The parts code knows other words for. Any other word in brackets may be anything ("short, plain, honest").
_LAUNCH = r"launch|releas|introduc|new\b|rolled out|add(?:s|ed)\b|announc|ship|unveil|debut|start(?:s|ed) "
_PRICE = r"pric|costs?\b|fees?\b|charg|free\b|subscri"
_COMPLAINT = (
    r"complain|critici|unhappy|negative|dislike|slow|crash|poor|problem|issue|frustrat|bugs?\b|worst|bad\b"
)
_TREND = r"trend|the market|industry|growing|demand|more and more|shift"
_PARTS = {
    "launches": _LAUNCH, "releases": _LAUNCH, "prices": _PRICE, "pricing": _PRICE,
    "complaints": _COMPLAINT, "trends": _TREND,
}  # fmt: skip
_BRIEF = re.compile(r"[\[(](?:from )?(?:the |our )?(?:project(?:'s)? )?brief[\])]", re.IGNORECASE)
_NO_MORE = re.compile(
    r"\b(?:no longer|not|old|used to|was|were|planned|plans? to|will|soon|from next|goal|target"
    r"|to (?:run|host|operate|build|make|keep))\b"
    r"|n['\u2019]t\b",
    re.IGNORECASE,
)
_OLDER = re.compile(r"\[\s*(?:your |my )?earlier[ _]findings?\s*\]", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_FIGURE = re.compile(r"\d{4}-\d\d-\d\d|\d+(?:[.,]\d+)*")
_NAME = re.compile(r"\b[A-Z][a-z]{3,}\b")
_ALIKE = 2  # figures and names that a note and a line share, one of them a figure
# "The page does not say": an answer to any note that asks for what is not there.
_NOT_SAID = re.compile(
    r"\b(?:not|never|cannot|no page|nothing|unknown)\b[^.\n]{0,40}\b(?:say|said|state|given?|show"
    r"|known?|check"
    r"|found|read|list|mention)|\bunknown\b|(?:does|do|did|was|is)n['\u2019]t\b",
    re.IGNORECASE,
)
# A note that is fine with its line, or asks for something beside it or for another source number.
_BESIDE = re.compile(
    r"\b(?:keep|is (?:right|correct|fine|good|accurate|clear|strong)|lacks why"
    r"|well[- ]sourced|beside|next to|add|source \d"
    r"|source numbers?|cites?)\b",
    re.IGNORECASE,
)
_UNSAFE = re.compile(r"https?://\S*|[\"<>`\u201c\u201d\x00-\x1f]")


def market(task: str) -> bool:
    """Whether ``task`` asks for a report on competitors or the market, not for a text for readers."""
    return _MARKET.search(task) is not None and not (for_readers(task) or _PUBLIC.search(task))


def untold(task: str, text: str) -> tuple[str, ...]:
    """The parts a market task names in brackets that ``text`` is silent on; none when it has none of them."""
    listed = _LISTED.search(task) if market(task) else None
    if listed is None or _LEFT_OUT.search(task[: listed.start()]):
        return ()
    parts = [part for part in re.split(r", and |, | and ", listed[1]) if part in _PARTS]
    said = text.lower()
    missing = [
        part
        for part in parts
        if not re.search(rf"\b(?:{_PARTS[part]})", said) and not (_PARTS[part] is _PRICE and has_amount(text))
    ]
    return tuple(missing) if len(missing) < len(parts) else ()


def own_price(task: str, text: str, brief: str, project: str = "") -> str:
    """The brief's sentence with the project's own price, when ``text`` gives others' and not that; or ""."""
    if not market(task) or not any(has_amount(x) and MARKER.search(x) for x in text.splitlines()):
        return ""
    who = rf"|{re.escape(project)} costs" if project else ""
    ours = re.compile(  # the amount comes at once: "Our price is half of theirs" tells another one
        rf"(?:(?:our |the |its )?(?:price|pricing)(?::| is){who})\s"
        r"(?:only |just )?(?:[a-z]{2,3}|[$€£¥₹])?\s?\d",
        re.IGNORECASE,
    )
    priced = [s.strip() for s in _SENTENCE.split(brief) if has_amount(s)]
    own = [s for s in priced if ours.match(s) and not _NO_MORE.search(s)]
    if (
        len(own) != 1
        or len(own[0]) > MAX_QUOTE
        or _BRIEF.search(text)
        or amounts_in(own[0]) & amounts_in(text)
    ):
        return ""  # several prices: which is meant is not for code to say
    return own[0].rstrip(".")


def mixed(text: str) -> tuple[str, ...]:
    """The lines that hold a price of the brief and one of a web page together."""
    return tuple(
        line.strip()
        for line in text.splitlines()
        if _BRIEF.search(line) and MARKER.search(line) and "|" not in line and count_amounts(line) > 1
    )


def _anchors(text: str) -> tuple[frozenset[str], frozenset[str]]:
    return frozenset(_FIGURE.findall(MARKER.sub("", text))), frozenset(_NAME.findall(text))


def _sentences(text: str) -> dict[str, str]:
    """Each sentence by its words in lower case, its source numbers too: another source is another answer."""
    return {" ".join(s.lower().split()).strip(" -*."): s.strip() for s in _SENTENCE.split(text) if s.strip()}


def unanswered(points: Sequence[str], before: str, text: str) -> tuple[str, ...]:
    """The lines a reviewer's note speaks of that stand in ``text`` as before, with nothing new on them."""
    old, now = _sentences(split_notes(before)[0]), _sentences(text)
    fresh = [s for plain, s in now.items() if plain not in old]
    if any(_NOT_SAID.search(s) for s in fresh):
        return ()
    new = [_anchors(s) for s in fresh]
    found: dict[str, None] = {}
    for point in points:
        figures, names = _anchors(point)
        if _BESIDE.search(point) or any(f & figures or n & names for f, n in new):
            continue
        meant = [
            (len(own[0] & figures), line) for plain, line in old.items()
            if plain in now and (own := _anchors(line))[0] & figures
            and len(own[0] & figures) + len(own[1] & names) >= _ALIKE
        ]  # fmt: skip
        if meant:
            found[max(meant)[1]] = None
    return tuple(found)


def _quoted(line: str) -> str:
    """A line of the answer as our question may repeat it: no quote mark that ends it, no link."""
    plain = " ".join(_UNSAFE.sub(" ", line).split())
    return f'"{plain[:MAX_QUOTE]}{"..." if len(plain) > MAX_QUOTE else ""}"'


def asks(  # noqa: PLR0913  # the answer, and what it was written for
    text: str, *, task: str, brief: str, project: str = "", points: Sequence[str] = (), before: str = ""
) -> list[str]:
    """What the run is told about its report, each in a sentence or two; nothing for any other task."""
    if not market(task):
        return []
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
            f"The task also names {named}, and your answer does not seem to speak of that. Add one line: "
            "what a page you opened says, with its source number, or that it was not checked in this run."
        )
    if price := own_price(task, text, brief, project):
        said.append(
            f"Add the project's own price on a line of its own, ending with (project brief): "
            f"{_quoted(price)}."
        )
    if lines := mixed(text):
        said.append(
            f"Prices from two places stand in one line: {_quoted(lines[0])}. Write one line for each place, "
            "each ending with its own: (project brief), or the source number."
        )
    if _OLDER.search(text):
        said.append(
            "[earlier_findings] is no source: take out what rests on it, or say only what changed since then."
        )
    return said


def notes(text: str) -> tuple[str, ...]:
    """The note on a finding that still gives an older one as its source."""
    if _OLDER.search(text) is None:
        return ()
    return ("What it ties to [earlier_findings] is an older finding of its own, not read now.",)


__all__ = ["asks", "market", "mixed", "notes", "own_price", "unanswered", "untold"]
