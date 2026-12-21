"""The daily round of one workspace's lessons (ADR-050 slice 1): code only, no model, nothing switched on.

:func:`daily_round` groups the workspace's marks by code (:mod:`~agentzaaheen.core.store.lesson_groups`) and:

- keeps each lesson's evidence up to date (a set-aside one's is left as it was);
- sends an **active** lesson whose evidence fell below the threshold back to candidate
  (``lesson.back_to_candidate``), and asks to retire one contradicted :data:`RETIRE_CONTRADICTED` times or
  unused for :data:`UNUSED_FOR` (``lesson.retire_suggested``, once);
- writes at most :data:`NEW_PER_WEEK` new **candidates** a week, the most clicked first, each worded by a
  fixed template (``lesson.proposed``). A group that has a lesson (a set-aside one too) is never proposed
  again.

Every change is audited in the same transaction (``entry`` words it, as the system actor :data:`SYSTEM`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Protocol
from uuid import UUID, uuid4

from agentzaaheen.core.policy.audit import AuditDraft
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.store.lesson_groups import KIND, Group, groups_of, lesson_text
from agentzaaheen.core.store.lessons import Lesson, Lessons

NEW_PER_WEEK = 3
WEEK = timedelta(days=7)
UNUSED_FOR = timedelta(days=90)
RETIRE_CONTRADICTED = 2
SYSTEM: Final = "system:lessons"


@dataclass(frozen=True)
class RoundDone:
    """What one daily round did in one workspace."""

    proposed: int = 0
    back_to_candidate: int = 0
    retire_suggested: int = 0


class Entry(Protocol):
    """Words one audit entry of the round: its action, the lesson, and counts."""

    def __call__(self, action: str, lesson_id: UUID, /, **details: int) -> AuditDraft:
        """The entry, as the system actor."""
        ...


def worn_out(lesson: Lesson, now: datetime) -> bool:
    """Contradicted too often, or not used for :data:`UNUSED_FOR` (since it was accepted, if never used)."""
    last = lesson.last_used_at or lesson.decided_at or lesson.proposed_at
    return lesson.contradicted >= RETIRE_CONTRADICTED or last < now - UNUSED_FOR


async def daily_round(rows: Lessons, ledger: Ledger, now: datetime, entry: Entry) -> RoundDone:
    """One workspace's round: evidence kept up to date, re-checks, then new candidates."""
    groups = groups_of(await rows.facts())
    lessons = [x for x in await rows.listed() if x.kind == KIND]  # the email lessons (slice 1's)
    back = retire = 0
    for lesson in lessons:
        group = groups.get(lesson.group_hash)
        if group is not None and lesson.status != "set_aside":
            await rows.add_evidence(lesson.id, (f.message_id for f in group.evidence))
        if lesson.status != "active":
            continue
        if group is None or not group.qualifies:
            audit = ledger.chained(entry("lesson.back_to_candidate", lesson.id))
            back += await rows.back_to_candidate(lesson.id, at=now, audit=audit)
        elif worn_out(lesson, now):
            audit = ledger.chained(entry("lesson.retire_suggested", lesson.id))
            retire += await rows.suggest_retiring(lesson.id, at=now, audit=audit)
    proposed = await _propose(rows, ledger, groups, {x.group_hash for x in lessons}, now, entry)
    return RoundDone(proposed, back, retire)


async def _propose(  # noqa: PLR0913, PLR0917  # the rows, the ledger, the groups, the known ones, when, words
    rows: Lessons,
    ledger: Ledger,
    groups: dict[str, Group],
    known: set[str],
    now: datetime,
    entry: Entry,
) -> int:
    room = NEW_PER_WEEK - await rows.proposed_since(now - WEEK)
    fresh = sorted(
        (g for hashed, g in groups.items() if g.qualifies and hashed not in known),
        key=lambda g: (-g.clicks, -g.days, g.key.hash),
    )
    proposed = 0
    for group in fresh[: max(room, 0)]:
        lesson_id = uuid4()
        words = entry(
            "lesson.proposed", lesson_id, clicks=group.clicks, days=group.days, count=len(group.evidence)
        )
        proposed += await rows.propose(
            lesson_id, group, lesson_text(group), at=now, audit=ledger.chained(words)
        )
    return proposed


__all__ = [
    "NEW_PER_WEEK",
    "RETIRE_CONTRADICTED",
    "SYSTEM",
    "UNUSED_FOR",
    "Entry",
    "RoundDone",
    "daily_round",
    "worn_out",
]
