"""Whether a finding only says again what the same agent said lately (seen live, 24 Dec 2026).

An agent on a daily schedule wrote nearly the same finding on every run. It was
asked not to, in words; now code looks before the save. This only reads words
and numbers, no model, and when in doubt a finding is new: a repeat kept is a
small nuisance, news thrown away is not.

A finding repeats an earlier one when all of these hold:

- Both are P3 (nothing somebody must act on), of the same kind, and at most
  :data:`WITHIN` apart: a thing that stays true is said again once a week.
- Most of its words are in the earlier one, and it is the **newest** earlier one
  that much alike: a number that went up and came back is news.
- Every figure in it is in the earlier one, in the same order. Every date is
  too, or only moved on with the calendar (today's date, the start of the last
  7 or 30 days). A count of days may have grown by the days in between.
- It has no new link, no new name, and no new word that turns a sentence round
  ("failed", "up", "none"), and it says "not" when the earlier one did.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Protocol

from agentzaaheen.core.policy.data_sources import RunRecord
from agentzaaheen.core.sdk import Evidence, FindingKind, Severity
from agentzaaheen.core.sdk.day_cover import without_cover_notes
from agentzaaheen.core.sdk.own_notes import NOTES_HEAD
from agentzaaheen.core.store import AgentRun

WITHIN = timedelta(days=7)
ALIKE = 0.7  # of a finding's words that the earlier one has too
LOOK_BACKS = (0, 6, 29)  # days before the run: today, and the first of the last 7 and of the last 30 days

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = rf"({'|'.join(_MONTHS)})[a-z]*\.?"
_DATE = re.compile(
    r"\b\d{4}-(?P<m1>\d{2})-(?P<d1>\d{2})\b"
    rf"|\b(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<m2>{_MONTH})(?:,?\s+\d{{4}})?\b"
    rf"|\b(?P<m3>{_MONTH})\s+(?P<d3>\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+\d{{4}}\b)?",
    re.IGNORECASE,
)
_MARKER = re.compile(r"\[\s*\d{1,3}(?:\s*,\s*\d{1,3})*\s*\]")  # a source number: links are compared instead
_LIST_MARK = re.compile(r"^\s*\d{1,2}[.)]\s+", re.MULTILINE)
_FIGURE = re.compile(r"\d+(?:[.,]\d+)*(?P<days>[- ]days?\b)?", re.IGNORECASE)
_WORD = re.compile(r"[^\W\d_]{4,}")
_NAME = re.compile(r"(?<=[^\W_] )[^\W\d_a-z][^\W\d_]+")  # a capital inside a sentence
_NOT = re.compile(r"\b(?:no|not|none|never|nothing|without|cannot)\b|n't\b", re.IGNORECASE)
_TURNS = frozenset(
    [
        "up",
        "down",
        "higher",
        "lower",
        "more",
        "less",
        "fewer",
        "rose",
        "rise",
        "rises",
        "rising",
        "risen",
        "fell",
        "fall",
        "falls",
        "falling",
        "fallen",
        "grew",
        "grow",
        "growing",
        "growth",
        "grown",
        "drop",
        "drops",
        "dropped",
        "dropping",
        "gain",
        "gained",
        "loss",
        "lost",
        "increase",
        "increased",
        "increasing",
        "decrease",
        "decreased",
        "decreasing",
        "decline",
        "declined",
        "declining",
        "doubled",
        "tripled",
        "halved",
        "jump",
        "jumped",
        "flat",
        "steady",
        "stable",
        "first",
        "new",
        "again",
        "back",
        "still",
        "open",
        "opened",
        "closed",
        "merged",
        "late",
        "overdue",
        "missing",
        "fail",
        "fails",
        "failed",
        "failing",
        "failure",
        "broke",
        "broken",
        "error",
        "errors",
        "pass",
        "passed",
        "passing",
        "green",
        "red",
        "works",
        "working",
        "fixed",
        "resolved",
        "stopped",
        "started",
        "healthy",
        "unhealthy",
        "ok",
        "slow",
        "slower",
        "fast",
        "faster",
        "full",
        "empty",
        "better",
        "worse",
        "unknown",
        "active",
        "inactive",
        "connected",
        "disconnected",
        "paused",
        "resumed",
        "enabled",
        "disabled",
        "expired",
        "blocked",
        "zero",
        "one",
        "two",
        "three",
        "four",
        "five",
        "six",
        "seven",
        "eight",
        "nine",
        "ten",
        "eleven",
        "twelve",
    ]
)
_ANY_WORD = re.compile(r"[^\W\d_]+")


class Said(Protocol):
    """A finding, saved or about to be."""

    @property
    def kind(self) -> FindingKind: ...
    @property
    def severity(self) -> Severity: ...
    @property
    def title(self) -> str: ...
    @property
    def body(self) -> str: ...
    @property
    def evidence(self) -> tuple[Evidence, ...]: ...


@dataclass(frozen=True)
class _Read:
    """What a finding says, taken apart."""

    words: frozenset[str]
    turns: frozenset[str]
    names: frozenset[str]
    says_not: bool
    figures: tuple[tuple[str, bool], ...]  # each figure in order, and whether it counts days
    dates: frozenset[tuple[int, int]]  # month and day: a year is often left out
    links: frozenset[str]
    down: frozenset[str]  # the tools whose source had an outage in its run
    day: date  # its run's


def _date(found: re.Match[str]) -> tuple[int, int]:
    month = found["m1"] or found["m2"] or found["m3"]
    day = found["d1"] or found["d2"] or found["d3"]
    return (int(month) if month.isdigit() else _MONTHS.index(month[:3].lower()) + 1), int(day)


def _figure(text: str) -> str:
    try:
        return f"{Decimal(text.replace(',', '')).normalize():f}"
    except InvalidOperation:  # 1.2.3, a version: as written
        return text


def _read(said: Said, at: datetime) -> _Read:
    text = without_cover_notes(f"{said.title}.\n{said.body}").replace(NOTES_HEAD, "")
    text = _LIST_MARK.sub("", _MARKER.sub("", text))
    dates = frozenset(_date(m) for m in _DATE.finditer(text))
    text = _DATE.sub(" ", text)
    words = frozenset(w.casefold() for w in _ANY_WORD.findall(text))
    return _Read(
        words=frozenset(w.casefold() for w in _WORD.findall(text)),
        turns=words & _TURNS,
        names=frozenset(n.casefold() for n in _NAME.findall(text)),
        says_not=_NOT.search(text) is not None,
        figures=tuple(
            (_figure(m[0][: m.start("days") - m.start()] if m["days"] else m[0]), m["days"] is not None)
            for m in _FIGURE.finditer(text)
        ),
        dates=dates,
        links=frozenset(e.url for e in said.evidence if e.url is not None),
        down=frozenset(RunRecord.of(e.metric_id for e in said.evidence).down),
        day=at.date(),
    )


def _alike(new: _Read, old: _Read) -> bool:
    return bool(new.words) and len(new.words & old.words) >= ALIKE * len(new.words)


def _figures_known(new: _Read, old: _Read) -> bool:
    """Whether the new figures stand in the old ones, in the same order."""
    passed = (new.day - old.day).days
    left = iter(old.figures)

    def same(mine: tuple[str, bool], theirs: tuple[str, bool]) -> bool:
        if mine == theirs:
            return True
        days = mine[1] and theirs[1] and mine[0].isdigit() and theirs[0].isdigit()
        return days and int(mine[0]) == int(theirs[0]) + passed

    return all(any(same(mine, theirs) for theirs in left) for mine in new.figures)


def _dates_known(new: _Read, old: _Read) -> bool:
    """Whether each new date is in the old finding, or is one of its dates moved on with the calendar."""
    moved = set()
    for back in (timedelta(days=n) for n in LOOK_BACKS):
        then, now = old.day - back, new.day - back
        if (then.month, then.day) in old.dates:
            moved.add((now.month, now.day))
    return new.dates <= old.dates | moved


def _nothing_new(new: _Read, old: _Read) -> bool:
    known = {w.casefold() for w in old.words} | old.names
    return (
        new.down <= old.down  # a tool whose source is down today is news, whatever the words
        and new.links <= old.links
        and new.turns <= old.turns
        and new.names <= known
        and new.says_not == old.says_not
        and _figures_known(new, old)
        and _dates_known(new, old)
    )


def repeats(new: Said, at: datetime, earlier: Iterable[AgentRun]) -> bool:
    """Whether ``new`` (its run started ``at``) only repeats a finding of the agent's ``earlier`` runs."""
    if new.severity is not Severity.P3:
        return False
    mine = _read(new, at)
    for run in sorted(earlier, key=lambda r: r.started_at, reverse=True):
        if not timedelta(0) <= at - run.started_at <= WITHIN:
            continue
        same = [
            _read(f, run.started_at) for f in run.findings if f.kind is new.kind and f.severity is Severity.P3
        ]
        alike = [old for old in same if _alike(mine, old)]
        if alike:  # the newest run that said something like it decides
            return any(_nothing_new(mine, old) for old in alike)
    return False


def only_new[T: Said](found: Sequence[T], at: datetime, earlier: Sequence[AgentRun]) -> list[T]:
    """``found`` without what the agent's ``earlier`` runs already said."""
    return [f for f in found if not repeats(f, at, earlier)]


__all__ = ["WITHIN", "only_new", "repeats"]
