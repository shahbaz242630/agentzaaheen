"""The daily round of one workspace's lessons from corrected work (ADR-050 slice 2): code only, no model.

:func:`work_round` groups the workspace's corrections (:mod:`~agentzaaheen.core.store.work_groups`) and:

- keeps each work lesson's evidence up to date (a set-aside one's is left as it was);
- sends an **active** one whose corrections fell below the threshold back to candidate
  (``lesson.back_to_candidate``), and asks to retire one contradicted too often or unused for 90 days
  (``lesson.retire_suggested``, once; a person's own lesson too);
- counts, once per lesson and run, whether a run that was given lessons helped (its drafts approved without
  an edit, its result accepted by a person) or contradicted them (edited, turned down, set aside):
  ``lesson.helped`` / ``lesson.contradicted``;
- writes new **candidates** in the room the weekly cap leaves (counted with the email lessons), the most
  corrected first: a draft group worded by a fixed template (``trusted``); a group of results sent back
  (a chain's, or a single agent's scheduled ones) by the newest reviewer point that passes the text filter,
  word for word (``untrusted``), or else a fixed template, naming the chain if it is one (``trusted``).
  A group that has a lesson (a set-aside one too) is never proposed again.

Every change is audited in the same transaction (``entry`` words it, as the system actor).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import uuid4

from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.lesson_round import NEW_PER_WEEK, WEEK, Entry, worn_out
from agentzaaheen.core.store.lesson_work import LessonWork
from agentzaaheen.core.store.lessons import Lessons
from agentzaaheen.core.store.work_groups import (
    CHAIN_REVIEW,
    PERSON_TAUGHT,
    WORK_KINDS,
    WorkGroup,
    chain_text,
    draft_text,
    ranked,
    work_groups,
)

# Why a sentence may not be kept (a short code), or ``None``: the slice 1 filter with the customer-name check.
TextCheck = Callable[[str], Awaitable[str | None]]


@dataclass(frozen=True)
class WorkRoundDone:
    """What one round did with the lessons from corrected work in one workspace."""

    proposed: int = 0
    back_to_candidate: int = 0
    retire_suggested: int = 0
    helped: int = 0
    contradicted: int = 0


async def work_round(  # noqa: PLR0913, PLR0917  # the rows, the ledger, when, the words, and the text check
    rows: Lessons,
    work: LessonWork,
    ledger: Ledger,
    now: datetime,
    entry: Entry,
    check: TextCheck,
) -> WorkRoundDone:
    """One workspace's round for the lessons from corrected work."""
    groups = work_groups(await work.facts())
    lessons = [x for x in await rows.listed() if x.kind in WORK_KINDS or x.kind == PERSON_TAUGHT]
    back = retire = 0
    for lesson in lessons:
        group = groups.get(lesson.group_hash) if lesson.kind in WORK_KINDS else None
        if group is not None and lesson.status != "set_aside":
            await work.add_evidence(lesson.id, group.evidence)
        if lesson.status != "active":
            continue
        if lesson.kind in WORK_KINDS and (group is None or not group.qualifies):
            audit = ledger.chained(entry("lesson.back_to_candidate", lesson.id))
            back += await rows.back_to_candidate(lesson.id, at=now, audit=audit)
        elif worn_out(lesson, now):
            audit = ledger.chained(entry("lesson.retire_suggested", lesson.id))
            retire += await rows.suggest_retiring(lesson.id, at=now, audit=audit)
    helped, contradicted = await _count(work, ledger, now, entry)
    known = {x.group_hash for x in lessons}
    room = NEW_PER_WEEK - await rows.proposed_since(now - WEEK)
    fresh = ranked([g for hashed, g in groups.items() if g.qualifies and hashed not in known])
    proposed = 0
    if fresh and room > 0:
        names = await work.chain_names()
        for group in fresh[:room]:
            proposed += await _propose(work, ledger, group, names, now, entry, check)
    return WorkRoundDone(proposed, back, retire, helped, contradicted)


async def _count(work: LessonWork, ledger: Ledger, now: datetime, entry: Entry) -> tuple[int, int]:
    """Count each finished run's effect on the lessons it was given, once."""
    helped = contradicted = 0
    for run in await work.uncounted():
        effect = run.effect
        if effect is None:
            continue
        audit = ledger.chained(entry(f"lesson.{effect}", run.lesson_id))
        if await work.count(run.lesson_id, run.run_id, effect, at=now, audit=audit):
            helped += effect == "helped"
            contradicted += effect == "contradicted"
    return helped, contradicted


_MAX_TEXT = 300  # a lesson's own limit (``lessons.MAX_TEXT``; a test holds the two together)


def _fitting(point: str) -> str:
    """A point in a lesson's length: cut after a whole word, and marked so."""
    if len(point) <= _MAX_TEXT:
        return point
    return f"{point[: _MAX_TEXT - 1].rpartition(' ')[0] or point[: _MAX_TEXT - 1]}…"


async def wording(
    group: WorkGroup, names: dict[str, str], check: TextCheck
) -> tuple[str, Literal["trusted", "untrusted"]]:
    """A candidate's sentence and whose words it holds."""
    if group.key.kind != CHAIN_REVIEW:
        return draft_text(group), "trusted"
    for point in group.points():
        cleaned = _fitting(" ".join(point.split()))
        if await check(cleaned) is None:
            return cleaned, "untrusted"  # the reviewer's words: the owner decides, with a passkey
    name = names.get(group.key.target)
    named = chain_text(group, name)
    if name is None or await check(named) is None:
        return named, "trusted"
    return chain_text(group, None), "trusted"  # the chain's name did not pass: our own words only


async def _propose(  # noqa: PLR0913, PLR0917  # where, the ledger, the group, the names, when, words, check
    work: LessonWork,
    ledger: Ledger,
    group: WorkGroup,
    names: dict[str, str],
    now: datetime,
    entry: Entry,
    check: TextCheck,
) -> int:
    lesson_id = uuid4()
    text, trust = await wording(group, names, check)
    words = entry("lesson.proposed", lesson_id, clicks=group.corrections, days=group.days)
    made = await work.propose(lesson_id, group, text, trust=trust, at=now, audit=ledger.chained(words))
    return int(made)


__all__ = ["TextCheck", "WorkRoundDone", "wording", "work_round"]
