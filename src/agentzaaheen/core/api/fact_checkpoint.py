"""The last commit of a project checked successfully, and the shape of a fact about its code (31 Dec 2026).

A :class:`Checkpoint` is kept with each day's fact sheet and never shown to an agent. Besides the commit
it holds what the next check may need if the repository no longer has that commit: the documents and
pages then, with their contents' ids, and the outside services our rules found.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from agentzaaheen.core.sdk import SourceErrorCode
from agentzaaheen.core.sdk.fact_sheet import Fact, FactState, Quote, Section
from agentzaaheen.core.sdk.repo_changes import RepoTip, kind_of
from agentzaaheen.core.sdk.repo_profile import HOSTS, PROVIDERS

SOURCE = "GitHub"
MAX_KEPT_FILES = 2_000  # paths kept in a checkpoint
MAX_KEPT_BYTES = 500_000  # of those paths together: well under what the database takes for a checkpoint
# A failure that may pass by itself: the same time is looked at again at the next check.
PASSING = frozenset({SourceErrorCode.UNAVAILABLE, SourceErrorCode.RATE_LIMITED})
# Which services our rules can find: when that changes, "added" would be about us, not about the project.
RULES = hashlib.sha256(repr((PROVIDERS, sorted(HOSTS.items()))).encode()).hexdigest()[:16]

HoldsCustomer = Callable[[str], bool]


class Checkpoint(BaseModel):
    """The last commit checked successfully. ``None`` in a field: that part could not be kept."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    branch: str
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    checked_at: AwareDatetime  # when this was last seen to be the newest commit
    files: dict[str, str] | None = None  # the documents and pages then, each with its content's id
    services: tuple[str, ...] | None = None
    rules: str = RULES


@dataclass(frozen=True)
class Changes:
    """The facts, and the checkpoint for next time (``None``: look at the same time again)."""

    facts: tuple[Fact, ...]
    checkpoint: Checkpoint | None


def change_fact(  # a fact's own fields
    name: str,
    says: str,
    now: datetime,
    *quotes: Quote,
    weight: int = 1,
    reason: str | None = None,
) -> Fact:
    """A fact of this section: known, or with a ``reason`` not known."""
    return Fact.model_validate(
        {
            "id": f"changes.{name}",
            "section": Section.CHANGES,
            "state": FactState.KNOWN if reason is None else FactState.UNKNOWN,
            "says": says,
            "source": SOURCE,
            "read_at": now,
            "reason": reason,
            "quotes": quotes,
            "weight": weight,
        }
    )


def checkpoint_of(
    repo: str, tip: RepoTip, now: datetime, files: Mapping[str, str] | None, services: tuple[str, ...] | None
) -> Checkpoint:
    """What the next check compares with (too many files are not kept at all, never a part of them)."""
    kept = None if files is None else dict(files)
    if kept is not None and (len(kept) > MAX_KEPT_FILES or len("".join(kept).encode()) > MAX_KEPT_BYTES):
        kept = None
    return Checkpoint(
        repo=repo, branch=tip.branch, commit=tip.commit, checked_at=now, files=kept, services=services
    )


def tracked(files: Mapping[str, str], wanted: Sequence[str]) -> dict[str, str]:
    """The product documents and pages among ``files``."""
    return {path: blob for path, blob in files.items() if kind_of(path, wanted) is not None}


__all__ = [
    "PASSING",
    "RULES",
    "SOURCE",
    "Changes",
    "Checkpoint",
    "HoldsCustomer",
    "change_fact",
    "checkpoint_of",
    "tracked",
]
