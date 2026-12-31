"""What changed in a project's code since the last check, as facts for its sheet (31 Dec 2026).

Code compares two commits of the main branch: the last one that was **checked successfully**
(:class:`Checkpoint`) and the newest. So a day on which nothing could be read is not lost: the next
good check looks back over it. What it says, and what it is careful never to say:

- **"Nothing changed" has one ground only:** the newest commit was read just now and is the very one
  checked before. A read that failed, a first check or a history that is gone is "not known", with why.
- Each part (commits, files, services, planned items) is read on its own. One that fails is "not
  known"; the others still count. After a failure that may pass (GitHub down, or its limit reached)
  no new checkpoint is made, so the next check covers the same time again.
- Merged is not the same as live for users, and a removed file does not prove a removed feature. The
  words say what was seen in the code; the view adds that caution
  (:data:`~agentzaaheen.core.sdk.fact_view.CAUTIONS`).
- A renamed file is one fact, not a removed and an added one. A rewritten history is said.

The comparison itself is :class:`~agentzaaheen.core.api.fact_comparison.Comparison`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from pydantic import ValidationError

from agentzaaheen.core.api.fact_checkpoint import (
    PASSING,
    RULES,
    SOURCE,
    Changes,
    Checkpoint,
    HoldsCustomer,
    change_fact,
    checkpoint_of,
    tracked,
)
from agentzaaheen.core.api.fact_comparison import Comparison
from agentzaaheen.core.api.facts import time_text
from agentzaaheen.core.sdk import SourceError, explain
from agentzaaheen.core.sdk.fact_sheet import Fact, FactState, Section, SheetReason
from agentzaaheen.core.sdk.repo_changes import ChangeSource, RepoTip

# Facts that say something **did** change: they stay true as of when they were read.
_SEEN = tuple(f"changes.{kind}." for kind in ("pull", "commit", "file", "service", "planned"))


def read_checkpoint(kept: object) -> Checkpoint | None:
    """A kept checkpoint read back, or ``None`` if it no longer reads as one (then this is a first check)."""
    try:
        return Checkpoint.model_validate(kept)
    except ValidationError:
        return None


def changes_unread(
    code: str, since: datetime | None, *, seen: Sequence[Fact] = (), why: str = ""
) -> tuple[Fact, ...]:
    """The code could not be read just now. ``seen``: what an earlier check of the same day found.

    A day's earlier "nothing changed" never survives this: only what was seen to change is kept, as old.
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


def seen_again(facts: Sequence[Fact], today: Checkpoint, now: datetime) -> Changes:
    """The newest commit is still the one looked at earlier today: the same facts, read again now."""
    same = [f.model_copy(update={"read_at": now}) for f in facts if f.section is Section.CHANGES]
    return Changes(tuple(same), today.model_copy(update={"checked_at": now}))


async def what_changed(  # noqa: PLR0913  # where to look, from where, when, and what may be kept
    source: ChangeSource,
    repo: str,
    base: Checkpoint | None,
    tip: RepoTip,
    *,
    now: datetime,
    holds_customer: HoldsCustomer,
    wanted: Sequence[str] = (),
) -> Changes:
    """What reached ``repo``'s main branch between ``base`` and ``tip``, read just now.

    ``wanted``: the documents a person approved. Never raises ``SourceError``: a part that could not be
    read is a fact that says so.
    """
    if base is not None and base.repo.lower() == repo.lower():
        if base.commit == tip.commit:
            return _nothing(base, tip, now)
        return await Comparison(source, base, tip, now, holds_customer, wanted).run()
    other = base is not None
    return await _first(source, repo, tip, now, wanted, other=other)


def _nothing(base: Checkpoint, tip: RepoTip, now: datetime) -> Changes:
    since = time_text(base.checked_at)
    says = f"Nothing changed on the main branch since {since}: its newest commit is still {tip.commit[:7]}."
    kept = base.model_copy(update={"checked_at": now, "branch": tip.branch})
    return Changes((change_fact("main", says, now, weight=0),), kept)


async def _first(  # noqa: PLR0913  # as what_changed
    source: ChangeSource, repo: str, tip: RepoTip, now: datetime, wanted: Sequence[str], *, other: bool
) -> Changes:
    """Nothing to compare with: say so, and keep what the next check compares with."""
    why = (
        "the project now reads another repository than at the last check"
        if other
        else "this is the first check of its code"
    )
    says = f"What changed before {time_text(now)} is not known: {why}. Counting starts at {tip.commit[:7]}."
    reason = SheetReason.OTHER_REPO if other else SheetReason.FIRST_CHECK
    facts = (change_fact("main", says, now, weight=0, reason=reason),)
    try:
        files = await source.files(tip.commit)
        found = await source.services(tip, now)
    except SourceError as exc:
        if exc.code in PASSING:
            return Changes(facts, None)
        files, found = None, ()
    kept = tracked(files, wanted) if files is not None else None
    services = None if files is None else tuple(p.id for p in found)
    return Changes(facts, checkpoint_of(repo, tip, now, kept, services))


__all__ = [
    "RULES",
    "Changes",
    "Checkpoint",
    "changes_unread",
    "no_code",
    "read_checkpoint",
    "seen_again",
    "what_changed",
]
