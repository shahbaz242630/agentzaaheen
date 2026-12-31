"""Which things a project's own documents certainly list as planned.

The counterpart of :mod:`~agentzaaheen.core.sdk.site_status` for a README or a
product document. Only list items count, and only when the document leaves no
doubt:

- an item under a heading that says nothing but "not there yet" ("Roadmap",
  "Coming soon", "Planned features");
- an item that ends in such words itself ("Shared lists (coming soon)").

An item that is ticked off, or that the same document also lists as an ordinary
item, is not planned: to call a working feature planned is the worse mistake.
The words are untrusted text.
"""

from __future__ import annotations

import re

from agentzaaheen.core.sdk.site_status import is_planned

MAX_NAME_WORDS = 8
_HEADING = re.compile(r"\s{0,3}(#{1,6})\s+(\S.*)")
_ITEM = re.compile(r"\s*(?:[-*+]|\d{1,3}[.)])\s+(\[[ xX]\]\s+)?(\S.*)")
_PLANS = re.compile(
    r"(?:the |our |product |public )?road ?map|(?:what (?:is|s) )?(?:planned|upcoming)(?: features?| work)?"
    r"|future(?: features?| plans?| work)?|planned for later|not (?:yet )?(?:built|there|done)(?: yet)?"
)
_DONE = re.compile(r"\u2705|\u2714|\b(?:done|shipped|released|launched|available now)\b", re.IGNORECASE)
_ENDS = re.compile(r"[:;(\u2013\u2014]| - |\.(?:\s|$)")
_MARKS = str.maketrans("", "", "*_`#")


def planned_heading(words: str) -> bool:
    """Whether a heading says that what stands under it is not there yet, and nothing else."""
    plain = " ".join(re.sub(r"[^\w ]+", " ", words.translate(_MARKS).lower()).split())
    return is_planned(plain) or _PLANS.fullmatch(plain) is not None


def doc_planned(text: str) -> list[tuple[str, str]]:
    """The planned items: each one's name and its whole line, in reading order."""
    planned: list[tuple[str, str]] = []
    others: set[str] = set()
    level = 0  # of the "Roadmap" heading we are under; 0: none
    for line in text.splitlines():
        if heading := _HEADING.match(line):
            depth = len(heading.group(1))
            if not level or depth <= level:
                level = depth if planned_heading(heading.group(2)) else 0
            continue
        item = _ITEM.match(line)
        if item is None:
            continue
        words = item.group(2).translate(_MARKS).strip()
        name = _ENDS.split(words, maxsplit=1)[0].strip()
        if not name or len(name.split()) > MAX_NAME_WORDS:
            continue
        done = (item.group(1) or "").strip().lower() == "[x]" or _DONE.search(words)
        if not done and (level or _ends_planned(words)):
            planned.append((name, words))
        else:
            others.add(name.casefold())
    return [(name, line) for name, line in planned if name.casefold() not in others]


def _ends_planned(words: str) -> bool:
    """Whether the item's last part says it: "(coming soon)", ": planned", "- on the roadmap"."""
    last = re.split(r"[:(\u2013\u2014]| - ", words)[-1].strip(" ).")
    return last != words and planned_heading(last)


__all__ = ["doc_planned", "planned_heading"]
