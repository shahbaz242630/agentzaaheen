"""What changed in a project's code since its agents were last told, as facts for its sheet (31 Dec 2026).

Code compares two commits of the main branch: how far the sheet went that the project's agents were last
**given** (:class:`~agentzaaheen.core.api.fact_checkpoint.Checkpoint`), and the newest. So a day on which a
part could not be read, or no scheduled agent worked, is in the next range. What *is* lost, and said each
time: single files that could not be read or were past a limit, and what a cut list only counts. What it
says, and what it never says:

- **"Nothing changed" has one ground only:** the newest commit was read just now and is the very one
  every part was checked at before. A read that failed, a first check or a history that is gone is "not
  known", with why.
- Each part (commits, files, services, planned items) is read on its own. One that fails is "not known"
  and stays where it was, so the next check looks at the same time again; the others go on.
- Merged is not the same as live for users, a removed file does not prove a removed feature, and a planned
  mark that is not seen does not prove that the item is live. The words say what was seen in the code; the
  scout judges what is planned and what is live. The view adds these cautions
  (:data:`~agentzaaheen.core.sdk.fact_view.CAUTIONS`).
- Every sentence that denies something says how much was looked at.

The comparison itself is :class:`~agentzaaheen.core.api.fact_comparison.Comparison`.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Sequence
from datetime import datetime

from agentzaaheen.core.api.fact_checkpoint import (
    RULES,
    SOURCE,
    Changes,
    Checkpoint,
    HoldsCustomer,
    Mark,
    change_fact,
    first_checkpoint,
    read_checkpoint,
    tracked,
)
from agentzaaheen.core.api.fact_comparison import Comparison
from agentzaaheen.core.api.facts import time_text
from agentzaaheen.core.sdk import SourceError, explain
from agentzaaheen.core.sdk.fact_sheet import Fact, FactState, QuoteKind, Section, SheetReason, quote_of
from agentzaaheen.core.sdk.repo_changes import ChangeSource, RepoTip

# Facts that say something **did** change: they stay true as of when they were read.
_SEEN = tuple(f"changes.{kind}." for kind in ("pull", "commit", "file", "service", "planned"))
KEPT = "changes.kept"  # says that this part is from an earlier look
_FIRST = {
    SheetReason.FIRST_CHECK: "this is the first check of its code",
    SheetReason.OTHER_REPO: "the project now reads another repository than at the last check",
    SheetReason.KEPT_UNREADABLE: "what was kept of the last check no longer reads",
}


def changes_unread(
    code: str, since: datetime | None, *, seen: Sequence[Fact] = (), why: str = ""
) -> tuple[Fact, ...]:
    """The code could not be read just now. ``seen``: what an earlier check found, of the same repository.

    An earlier "nothing changed" never survives this: only what was seen to change is kept, as old.
    ``why`` says it in our own words when ``code`` is not one of the error catalogue's.
    """
    when = "" if since is None else f" since {time_text(since)}"
    said = why or explain(code, vendor=SOURCE).what
    head = Fact(
        id="changes.main",
        section=Section.CHANGES,
        state=FactState.UNKNOWN,
        says=f"What changed in the code{when} is not known: it could not be read. {said}",
        source=SOURCE,
        reason=code,
        weight=0,
    )
    told = [f for f in seen if f.state in {FactState.KNOWN, FactState.STALE} and f.id.startswith(_SEEN)]
    return (head, *(f.model_copy(update={"state": FactState.STALE, "reason": code}) for f in told))


def no_code(why: str) -> tuple[Fact, ...]:
    """The project has no code to look at: said, and never "nothing changed"."""
    says = f"What changed in the code is not known: {why}."
    return (Fact(id="changes.main", section=Section.CHANGES, state=FactState.NOT_SET_UP, says=says,
                 source=SOURCE, weight=0),)  # fmt: skip


def knows_less(new: Sequence[Fact], old: Sequence[Fact]) -> bool:
    """Whether the facts about the code only lost something: more is not known, and nothing new is said."""

    def lost(facts: Sequence[Fact]) -> int:
        return sum(fact.state in {FactState.UNKNOWN, FactState.STALE} for fact in facts)

    def said(facts: Sequence[Fact]) -> set[tuple[str, str]]:
        return {(fact.id, fact.says) for fact in facts if fact.state is FactState.KNOWN}

    return lost(new) > lost(old) and said(new) <= said(old)


def kept_from(facts: Sequence[Fact], code: str, read_at: datetime) -> tuple[Fact, ...]:
    """What was read of the code at ``read_at``, kept because it could not be read as well now (``code``)."""
    says = (
        f"What changed after {time_text(read_at)} is not known: the code could not be read as well again. "
        f"{explain(code, vendor=SOURCE).what} What is said here of the code was read then."
    )
    note = Fact(id=KEPT, section=Section.CHANGES, state=FactState.UNKNOWN, says=says, source=SOURCE,
                reason=code, weight=0)  # fmt: skip
    return (*(fact for fact in facts if fact.id != KEPT), note)


def seen_again(facts: Sequence[Fact], reached: Checkpoint, now: datetime) -> Changes:
    """The newest commit is still the one the last sheet went up to: the same facts, read again now."""
    same = [
        f.model_copy(update={"read_at": now}) for f in facts if f.section is Section.CHANGES and f.id != KEPT
    ]
    return Changes(tuple(same), _still(reached, now))


async def what_changed(  # noqa: PLR0913  # where to look, from where, when, and what may be kept
    source: ChangeSource,
    repo: str,
    base: Checkpoint | None,
    tip: RepoTip,
    *,
    now: datetime,
    holds_customer: HoldsCustomer,
    wanted: Sequence[str] | None = (),
    first: SheetReason = SheetReason.FIRST_CHECK,
    within_s: float | None = None,
) -> Changes:
    """What reached ``repo``'s main branch between ``base`` and ``tip``, read just now.

    ``wanted``: the documents a person approved (``None``: they could not be read). ``first``: why there
    is no ``base``. ``within_s``: the time each part may take; one that takes longer is not known.
    Never raises ``SourceError``: a part that could not be read is a fact that says so.
    """
    if base is not None and base.repo.lower() != repo.lower():
        base, first = None, SheetReason.OTHER_REPO
    if base is None:
        says = (
            f"What changed before {time_text(now)} is not known: {_FIRST[first]}. "
            f"Counting starts at commit {tip.commit[:7]}."
        )
        fact = change_fact("main", says, now, weight=0, reason=first)
        return Changes((fact,), await _started(source, repo, tip, now, wanted, within_s))
    facts: list[Fact] = []
    if tip.branch != base.branch:
        quote = quote_of(QuoteKind.DETAIL, tip.branch, holds_customer)
        facts.append(change_fact("branch", "Another branch is the main branch now.", now, quote, weight=0))
    if base.is_at(tip.commit):
        since = time_text(min(mark.checked_at for mark in base.marks.values()))
        says = (
            f"Nothing changed on the main branch since {since}: its newest commit is still {tip.commit[:7]}."
        )
        kept = _still(base, now).model_copy(update={"branch": tip.branch})
        return Changes((change_fact("main", says, now, weight=0), *facts), kept)
    changes = await Comparison(source, base, tip, now, holds_customer, wanted, within_s).run()
    return Changes((*changes.facts, *facts), changes.checkpoint)


async def _started(  # noqa: PLR0913, PLR0917  # where to look, when, and for how long
    source: ChangeSource,
    repo: str,
    tip: RepoTip,
    now: datetime,
    wanted: Sequence[str] | None,
    within_s: float | None,
) -> Checkpoint:
    """Where counting starts, with what later checks compare with, as far as it can be read now.

    What cannot is read when it is first compared.
    """
    files = found = None
    with contextlib.suppress(SourceError, TimeoutError):
        async with asyncio.timeout(within_s):
            files = await source.files(tip.commit)
            found = await source.services(tip.commit)
    kept = None if files is None or wanted is None else await asyncio.to_thread(tracked, files, wanted)
    start = first_checkpoint(repo, tip, now, kept, wanted or ())
    if found is None:
        return start
    return start.model_copy(
        update={"found": dict(found.found), "capped": found.capped, "unsettled": bool(found.unread)}
    )


def _still(kept: Checkpoint, now: datetime) -> Checkpoint:
    """``kept``, seen just now to be at the newest commit still."""
    marks = {name: Mark(commit=mark.commit, checked_at=now) for name, mark in kept.marks.items()}
    return kept.model_copy(update=marks)


__all__ = [
    "KEPT",
    "RULES",
    "Changes",
    "Checkpoint",
    "changes_unread",
    "kept_from",
    "knows_less",
    "no_code",
    "read_checkpoint",
    "seen_again",
    "what_changed",
]
