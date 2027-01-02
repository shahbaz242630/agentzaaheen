"""What a research answer says of its own sources: "verified", "another source", a price with no day.

Seen on live nights: a list headed "Verified" over pages nobody had opened, "one source says ... another
says" with no site named, and prices without the day they were read. Code knows which pages the run opened and
which site each source number points at, so the run is asked once to put the first two right (:func:`asks`).
The day needs no model: code adds it (:func:`day_note`).

- **Verified means opened.** A line labelled "verified" or "confirmed", or under a heading that says so,
  cites a page the run opened. One rated strong may instead cite two different sites: the rule the agent is
  told (``tool_loop._CHECKING``).
- **A source is named.** "One source", "another site" beside a source number, in a line that names none of
  the sites it cites.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from datetime import date
from urllib.parse import urlsplit

from agentzaaheen.core.runner.source_prices import MARKER, has_amount, marker_numbers

MAX_SITES = 4  # named when asked
_BESIDE = 3  # words on each side of "(verified)" that may say whose it is: "212 reviews (verified)"
_MARKS = r"[\s*_#>\-\u2022]{0,12}"
_RATED = r"(?P<word>verified|confirmed|strong)"
_KIND = (
    r"(?:\s(?:claims?|facts?|findings?|information|news|evidence|sources?"
    r"|(?<!strong\s)(?:prices?|pricing|plans?|figures?|numbers?)))?"
)
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s|:[\s*_]{0,6}$|^\s{0,3}\*\*[^*\n]{1,80}\*\*\s{0,3}$")
_LABEL = re.compile(  # the rating itself is the label: "Verified: ...", never "Verified badge: ..."
    rf"^{_MARKS}{_RATED}{_KIND}[*_]{{0,2}}(?::|\s[\u2013\u2014-]\s)"
    r"|\((?P<word2>verified|confirmed|strong)\)"
    r"|\b(?P<word3>verified|confirmed)\s(?:by|against|with)\s"
    r"(?:both|two|three|several|multiple|independent|different|\d)\s(?:\w{1,20}\s)?(?:sources|sites|pages)\b",
    re.IGNORECASE,
)
_IN_HEADING = re.compile(rf"^{_MARKS}{_RATED}{_KIND}[\s*_:]{{0,12}}$", re.IGNORECASE)
# What a site itself verifies: its reviews, its users.
_THEIRS = re.compile(
    r"\b(?:reviews?|reviewers?|ratings?|users?|accounts?|buyers?|purchases?|customers?|badges?|profiles?"
    r"|members?|sellers?|emails?)\b",
    re.IGNORECASE,
)
_DENIED = re.compile(
    r"\b(?:not|never|cannot|no|nothing|none|un(?:confirmed|verified|checked|opened)|without|weak|yet|to be)\b"
    r"|n['\u2019]t\b",
    re.IGNORECASE,
)
_SOME = (
    r"(?<!no )\b(?:one|another|a second|a third|(?:the|an) other|some|several|multiple|various|other"
    r"|(?:two|three)(?: different)?)\s"
)
_SAY = r"says?|said|reports?|claims?|states?|mentions?|writes?|warns?|agrees?|confirms?|suggests?"
_NAMELESS = re.compile(  # it has to say something: a plan may cover "one website" or "several articles"
    rf"{_SOME}(?:(?:sources?|outlets?|articles?|review sites?)(?:,[^,\n]{{1,40}},)?\s"
    r"(?:lists?|shows?|notes?|puts?|gives?|"
    rf"{_SAY})|(?:sites?|websites?|blogs?|pages?)\s(?:{_SAY}))\b"
    r"|\baccording to (?:one|another|some|several|other) (?:sources?|sites?|websites?|articles?|outlets?)\b",
    re.IGNORECASE,
)
_HOST = re.compile(r"[a-z0-9.-]{1,60}")
_PLAIN = re.compile(r"[^a-z0-9]")
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def site(url: str) -> str:
    """The site of a link, as a reader knows it: ``www.`` left out."""
    return (urlsplit(url).hostname or "").removeprefix("www.")


def _cited(line: str, sources: Sequence[str]) -> list[str]:
    numbers = [n for found in MARKER.finditer(line) for n in marker_numbers(found)]
    return [sources[n - 1] for n in numbers if 1 <= n <= len(sources)]


def unopened_label(body: str, sources: Sequence[str], is_open: Callable[[str], bool]) -> str:
    """The label ("verified") that some line of ``body`` wears over pages the run never opened; or ""."""
    under = ""
    for line in body.splitlines():
        if not line.strip():
            continue
        behind = _cited(line, sources)
        if not behind and _HEADING.search(line):
            found = _IN_HEADING.search(line)
            under = found["word"].lower() if found and not _DENIED.search(line) else ""
            continue
        own = _LABEL.search(line)
        if own and not own["word"]:
            beside = (*line[: own.start()].split()[-_BESIDE:], *line[own.end() :].split()[:_BESIDE])
            own = None if _THEIRS.search(" ".join(beside)) else own
        word = (own["word"] or own["word2"] or own["word3"]).lower() if own else under
        if not word or not behind or _DENIED.search(line) or any(is_open(link) for link in behind):
            continue
        if word != "strong" or len({site(link) for link in behind}) < 2:
            return word
    return ""


def unnamed_sites(body: str, sources: Sequence[str]) -> tuple[str, ...]:
    """The sites behind "one source" and "another site", in lines that name none of them."""
    found: dict[str, None] = {}
    for line in body.splitlines():
        if not _NAMELESS.search(line):
            continue
        sites = [site(link) for link in _cited(line, sources)]
        said = _PLAIN.sub("", line.casefold())
        if not any(_PLAIN.sub("", part) in said for one in sites for part in _names(one)):
            found.update(dict.fromkeys(one for one in sites if _HOST.fullmatch(one)))
    return tuple(found)


def _names(host: str) -> list[str]:
    """What a line may call a site by: the longest part of its address before the ending."""
    parts = host.split(".")[:-1]
    return [max(parts, key=len)] if parts else []


def asks(findings: Sequence[tuple[str, Sequence[str]]], is_open: Callable[[str], bool]) -> list[str]:
    """What the run is told of its sources; ``findings``: each one's body and its links."""
    said = []
    if word := next(filter(None, (unopened_label(b, links, is_open) for b, links in findings)), ""):
        said.append(
            f'You call something "{word}" that rests only on a page you did not open. Call it unconfirmed, '
            "and say that only a search excerpt shows it."
        )
    sites = tuple(dict.fromkeys(one for b, links in findings for one in unnamed_sites(b, links)))
    if sites:
        said.append(
            'Name each site in the text instead of "one source" or "another": '
            f"{', '.join(sites[:MAX_SITES])}."
        )
    return said


def label_note(body: str, sources: Sequence[str], is_open: Callable[[str], bool]) -> tuple[str, ...]:
    """The note on a finding that still calls unopened pages verified ("strong" has its own note)."""
    word = unopened_label(body, sources, is_open)
    if word in {"", "strong"}:
        return ()
    return (f'What it calls "{word}" on a page it did not open is not {word}.',)


def day_note(body: str, sources: Sequence[str], is_open: Callable[[str], bool], day: date) -> tuple[str, ...]:
    """The day its prices were read, when it gives prices from opened pages and does not say that day."""
    priced = [_cited(line, sources) for line in body.splitlines() if has_amount(line)]
    if not any(is_open(link) for behind in priced for link in behind) or _says_day(body, day):
        return ()
    return (f"The pages it opened for these prices were read on {day.isoformat()} (UTC).",)


def _says_day(body: str, day: date) -> bool:
    month = rf"{_MONTHS[day.month - 1]}[a-z]{{0,6}}"
    written = rf"\b0?{day.day}(?:st|nd|rd|th)?\s(?:of\s)?{month}\b|\b{month}\s0?{day.day}(?:st|nd|rd|th)?\b"
    return day.isoformat() in body or re.search(written, body, re.IGNORECASE) is not None


__all__ = ["asks", "day_note", "label_note", "site", "unnamed_sites", "unopened_label"]
