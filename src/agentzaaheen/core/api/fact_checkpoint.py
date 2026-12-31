"""Where the last check of a project's code got to, and the shape of a fact about its code (31 Dec 2026).

A :class:`Checkpoint` is kept with each fact sheet and never shown to an agent. Each part of the check
(commits, documents, services, planned items) has its own :class:`Mark`: a part that could not be read
stays where it was, so the next check that can read it covers that time too, and the other parts go on. A
part that was read moves on even when single files of it could not be: it says so, and they are not looked
at again. Besides the marks it holds what a later check may need when a commit is no longer in the repository:
the documents and pages then, with their contents' ids, and the services our rules found, with the files
that showed them.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from agentzaaheen.core.sdk.fact_sheet import Fact, FactState, Quote, Section
from agentzaaheen.core.sdk.repo_changes import RepoTip, kind_of
from agentzaaheen.core.sdk.repo_profile import HOSTS, PROVIDERS

SOURCE = "GitHub"
MAX_KEPT_FILES = 2_000  # paths kept in a checkpoint
MAX_KEPT_BYTES = 500_000  # of those paths together: well under what the database takes for a checkpoint
# Which services our rules can find: when that changes, "added" would be about us, not about the project.
RULES = hashlib.sha256(repr((PROVIDERS, sorted(HOSTS.items()))).encode()).hexdigest()[:16]
_ESSENTIAL = ("repo", "branch", "commits", "documents", "services", "planned")

HoldsCustomer = Callable[[str], bool]


class _Kept(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Mark(_Kept):
    """How far one part was checked: the commit, and when that was last seen to be the newest one."""

    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    checked_at: AwareDatetime


class Checkpoint(_Kept):
    """How far each part of the check got. ``None`` in a field: that was not kept."""

    repo: str
    branch: str
    commits: Mark
    documents: Mark
    services: Mark
    planned: Mark
    files: dict[str, str] | None = None  # the documents and pages at ``documents``, by their contents' ids
    wanted: tuple[str, ...] = ()  # the approved documents ``files`` was made with
    found: dict[str, tuple[str, ...]] | None = (
        None  # the services at ``services``, by the files that show them
    )
    capped: bool = False  # more files could tell of a service than were read
    # What was found then is in doubt until a read of every file that could tell.
    unsettled: bool = False
    rules: str = RULES

    @property
    def marks(self) -> dict[str, Mark]:
        """Each part's mark, by the part's name."""
        return {name: getattr(self, name) for name in ("commits", "documents", "services", "planned")}

    def is_at(self, commit: str) -> bool:
        """Whether every part was checked up to ``commit``."""
        return all(mark.commit == commit for mark in self.marks.values())


def read_checkpoint(kept: object) -> Checkpoint | None:
    """A kept checkpoint read back; ``None``: there is none, or not even its marks read any more.

    One that only half reads (kept by another version of this code) still says where to go on from.
    """
    try:
        return Checkpoint.model_validate(kept)
    except ValidationError:
        pass
    try:
        return Checkpoint.model_validate({name: kept[name] for name in _ESSENTIAL})  # type: ignore[index]  # any JSON
    except (ValidationError, KeyError, TypeError):
        return None


@dataclass(frozen=True)
class Changes:
    """The facts, and how far the check got (``None``: not even the newest commit could be read)."""

    facts: tuple[Fact, ...]
    checkpoint: Checkpoint | None


def change_fact(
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


def many(count: int, one: str, more: str | None = None) -> str:
    """``count`` of something, in words."""
    return f"{count} {one if count == 1 else more or one + 's'}"


def first_checkpoint(
    repo: str, tip: RepoTip, now: datetime, files: Mapping[str, str] | None, wanted: Sequence[str]
) -> Checkpoint:
    """Where counting starts: every part at ``tip``, with the documents and pages there, if they were read."""
    mark = Mark(commit=tip.commit, checked_at=now)
    return Checkpoint(
        repo=repo,
        branch=tip.branch,
        commits=mark,
        documents=mark,
        services=mark,
        planned=mark,
        files=few_enough(files),
        wanted=tuple(wanted),
    )


def few_enough(files: Mapping[str, str] | None) -> dict[str, str] | None:
    """``files`` to keep, or ``None`` when they are too many: never only a part of them."""
    if files is None or len(files) > MAX_KEPT_FILES or len("".join(files).encode()) > MAX_KEPT_BYTES:
        return None
    return dict(files)


def tracked(files: Mapping[str, str], wanted: Sequence[str]) -> dict[str, str]:
    """The product documents and pages among ``files``."""
    return {path: blob for path, blob in files.items() if kind_of(path, wanted) is not None}


__all__ = [
    "RULES",
    "SOURCE",
    "Changes",
    "Checkpoint",
    "HoldsCustomer",
    "Mark",
    "change_fact",
    "few_enough",
    "first_checkpoint",
    "many",
    "read_checkpoint",
    "tracked",
]
