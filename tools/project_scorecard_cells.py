"""What the project scorecard may say of a role: one cell per project, and one verdict over all of them.

A cell says "pass" only when every tested job passed, and it always shows what it rests on: how many jobs were
tested, how many nobody judged, which services the project has not connected. "Passes everywhere" needs every
project named to have tested the role and passed it, and carries the same warnings.

**Its own watch runs** are runs that no task asked for, like Monitoring's check every 5 minutes. Nobody
judges them, so they are only counted: never tested, never a pass.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from tools.project_scorecard_count import NO_CODE, PASSES, TESTED, Job, Result

SMALL_SAMPLE = 5  # fewer tested jobs than this is said to be a small sample


class Cell(StrEnum):
    """What one project shows about one role."""

    PASS = "pass"  # noqa: S105  # nosec B105  # a verdict, not a password
    FAIL = "fail"
    NOT_TESTED = "not tested"
    CANNOT_RUN = "cannot run here"


@dataclass
class Side:
    """The jobs begun one way: by the agent's own schedule or chain, or by a person."""

    results: Counter[Result] = field(default_factory=Counter)
    finished: int = 0
    codes: dict[Result, Counter[str]] = field(default_factory=dict)  # why, for each way that is no pass

    def add(self, job: Job) -> None:
        """Count one job."""
        self.results[job.result] += 1
        self.finished += job.finished is True
        if job.result not in PASSES | {Result.BOARD_WROTE, Result.GOING}:
            self.codes.setdefault(job.result, Counter())[job.code or NO_CODE] += 1

    @property
    def jobs(self) -> int:
        """How many there were."""
        return sum(self.results.values())

    @property
    def failed(self) -> int:
        """How many the agent failed: not those refused before they began or cut off by a restart."""
        return self.results[Result.FAILED]


@dataclass
class RoleCard:
    """One role in one project: every job of the window, counted."""

    here: bool = False  # the project has this agent
    switched_on: bool = False
    missing: tuple[str, ...] = ()  # services its job card reads that this project has not connected
    lacks_all: bool = False  # it has no other source of facts either
    by_itself: Side = field(default_factory=Side)
    by_person: Side = field(default_factory=Side)
    tools: Counter[str] = field(default_factory=Counter)  # in how many jobs each tool answered
    verdicts: Counter[tuple[int, str]] = field(default_factory=Counter)
    retries: int = 0  # chain steps tried again within one round
    passed_on_retry: int = 0
    board_cost_micro: int = 0
    watch_runs: Counter[str] = field(default_factory=Counter)  # runs no task asked for, by outcome

    def add(self, job: Job) -> None:
        """Count one job."""
        (self.by_person if job.by_person else self.by_itself).add(job)
        self.tools.update(job.tools)
        self.verdicts.update(job.verdicts)
        self.retries += job.retries
        self.passed_on_retry += job.retries > 0 and job.result in PASSES
        self.board_cost_micro += job.board_cost_micro

    def count(self, results: Collection[Result]) -> int:
        """How many jobs came out one of these ways, whoever began them."""
        return sum(side.results[r] for side in (self.by_itself, self.by_person) for r in results)

    @property
    def tested(self) -> int:
        """The jobs that showed something about the agent."""
        return self.count(TESTED)

    @property
    def passed(self) -> int:
        """The jobs that passed."""
        return self.count(PASSES)

    @property
    def not_judged(self) -> int:
        """The jobs that finished and nobody judged."""
        return self.count({Result.NOT_JUDGED})

    @property
    def cell(self) -> Cell:
        """Pass only when every tested job passed; no tested job is never a pass."""
        if self.tested:
            return Cell.PASS if self.passed == self.tested else Cell.FAIL
        never_ran = self.here and self.lacks_all and not self.by_itself.finished + self.by_person.finished
        return Cell.CANNOT_RUN if self.count({Result.CANNOT_RUN}) or never_ran else Cell.NOT_TESTED


def _unconnected(card: RoleCard) -> list[str]:
    return [f"{', '.join(card.missing)} not connected"] if card.missing else []


def _small(card: RoleCard) -> list[str]:
    return ["small sample"] if 0 < card.tested < SMALL_SAMPLE else []


def _noted(words: str, notes: Collection[str], join: str) -> str:
    return f"{words} ({join.join(notes)})" if notes else words


def _untested_words(card: RoleCard) -> str:
    if not card.here:
        return "no such agent"
    jobs, watched = card.by_itself.jobs + card.by_person.jobs, card.watch_runs.total()
    counted = [f"{jobs} job{'' if jobs == 1 else 's'}"] if jobs else []
    counted += [f"{watched} watch run{'' if watched == 1 else 's'}"] if watched else []
    if counted:
        return f"{' and '.join(counted)}, none judged"
    return "no jobs" if card.switched_on else "switched off"


def cell_words(card: RoleCard) -> str:
    """The cell as shown: its verdict, always with the counts it rests on."""
    if card.cell is Cell.CANNOT_RUN:
        return _noted(card.cell.value, _unconnected(card) or ["a service not connected"], "; ")
    if not card.tested:
        return _noted(card.cell.value, [_untested_words(card), *_unconnected(card)], "; ")
    words = f"{card.cell.value} {card.passed}/{card.tested}"
    for number, said in (
        (card.count({Result.BOARD_WROTE}), "by the Board"),
        (card.passed_on_retry, "on a retry"),
        (card.count({Result.CANNOT_RUN}), "could not run"),
        (card.count({Result.INTERRUPTED}), "cut off by a restart"),
        (card.not_judged, "not judged"),
    ):
        words += f", {number} {said}" if number else ""
    return _noted(words, [*_small(card), *_unconnected(card)], "; ")


def _warnings(card: RoleCard) -> list[str]:
    """What a verdict over several projects must not hide about this one."""
    more = card.tested and card.not_judged > card.tested
    unjudged = [f"{card.not_judged} not judged, {card.tested} tested"] if more else []
    return [*_small(card), *unjudged, *_unconnected(card)]


def verdict_of(cards: Mapping[str, RoleCard]) -> str:
    """One role's verdict over the projects named; "passes everywhere" only if each tested it and passed."""
    if all(card.cell is Cell.PASS for card in cards.values()):
        words = "passes everywhere" if len(cards) > 1 else "passes in the one project named"
        notes = [f"{slug}: {', '.join(said)}" for slug, card in cards.items() if (said := _warnings(card))]
        return _noted(words, notes, "; ")
    parts = []
    for cell, how in (
        (Cell.FAIL, "fails"),
        (Cell.PASS, "passes only"),
        (Cell.NOT_TESTED, "not tested"),
        (Cell.CANNOT_RUN, "cannot run"),
    ):
        where = [_noted(slug, _warnings(card), ", ") for slug, card in cards.items() if card.cell is cell]
        parts += [f"{how} in {', '.join(where)}"] if where else []
    return "; ".join(parts)
