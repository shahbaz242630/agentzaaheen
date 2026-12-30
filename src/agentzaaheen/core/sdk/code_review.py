"""What an agent may read of a project's code: one pull request, or one file (agent quality #3).

A code-hosting connector reads, only when an agent asks, either one pull
request (its title, description and changed files with their patches) or one
file's text at a branch, tag or commit. Every word of it is written by anyone
who can push or open a pull request, so it is **untrusted**: it reaches a model
only inside the untrusted fence, never as a fact or an instruction.

The caps are the same for every connector: a patch, a description and a file
are cut at a fixed length and the shape says so (``cut``), so a model is never
shown a cut text as if it were whole. Secret files (the SDK's list) are named
but their patches are never read.

A pull request also carries the results of its automatic checks (one entry per
workflow, by name and result only, never a log). ``checks`` is ``None`` when
they could not be read: unknown is said as unknown, never as passed.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentzaaheen.core.sdk.code import REPO_PATTERN
from agentzaaheen.core.sdk.repo_files import PlainPath

MAX_PR_NUMBER = 10_000_000
MAX_TITLE_CHARS = 300
MAX_BODY_CHARS = 4_000  # of a pull request's description
MAX_PATCH_CHARS = 6_000  # of one changed file's patch
MAX_PATCHES_CHARS = 24_000  # of every patch together (about 6k tokens)
MAX_PR_FILES = 50  # changed files listed; more are counted, not listed
MAX_OPEN_PULLS = 30  # open pull requests listed; whether there are more is said
MAX_CHECKS = 30  # workflows listed with their result; more are counted, not listed
MAX_CHECK_NAME = 100  # of a workflow's name
MAX_CODE_CHARS = 12_000  # of one file's text
MAX_REF_CHARS = 100
# A branch, tag or commit as git writes them here: no spaces, no "..", no leading "-" or "/".
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,99}")

FileChange = Literal["added", "removed", "modified", "renamed", "copied", "changed", "unchanged"]
PullState = Literal["open", "closed", "merged"]
# How a workflow's newest run ended. "no_verdict": it ended without judging the code (neutral, stale,
# or no machine was ever free to run it).
CheckResult = Literal["passed", "failed", "cancelled", "skipped", "no_verdict", "running"]


def is_plain_ref(ref: str) -> bool:
    """A branch, tag or commit name that is safe to send: plain characters, no ``..``, no ``//``."""
    return (
        _REF.fullmatch(ref) is not None
        and ".." not in ref
        and "//" not in ref
        and not ref.endswith(("/", ".", ".lock"))
    )


class _Shape(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ChangedFile(_Shape):
    """One file a pull request changes. ``patch`` is ``None`` when not shown (``why_no_patch`` says why)."""

    path: PlainPath
    change: FileChange
    additions: int = Field(ge=0)
    deletions: int = Field(ge=0)
    patch: str | None = Field(default=None, max_length=MAX_PATCH_CHARS)
    cut: bool = False
    why_no_patch: Literal["secret", "binary_or_large", "over_total"] | None = None

    @model_validator(mode="after")
    def _says_why(self) -> ChangedFile:
        if (self.patch is None) == (self.why_no_patch is None):
            raise ValueError("a file has a patch, or a reason it has none: never both, never neither")
        if self.cut and self.patch is None:
            raise ValueError("only a shown patch can be cut")
        return self


class WorkflowCheck(_Shape):
    """One workflow's newest run on a commit. ``name`` is untrusted text on one line."""

    name: str = Field(min_length=1, max_length=MAX_CHECK_NAME)
    result: CheckResult


class PullRequestChecks(_Shape):
    """The workflow runs of a pull request's newest commit, failed ones first."""

    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    listed: tuple[WorkflowCheck, ...] = Field(max_length=MAX_CHECKS)
    counts: dict[CheckResult, int]  # every workflow read, listed or not
    all_read: bool  # False: the commit has more runs than were read, so a workflow may be missing


class PullRequestRead(_Shape):
    """One pull request as an agent reads it. Title, description and patches are untrusted text."""

    repo: str = Field(pattern=REPO_PATTERN)
    number: int = Field(ge=1, le=MAX_PR_NUMBER)
    title: str = Field(max_length=MAX_TITLE_CHARS)
    body: str = Field(max_length=MAX_BODY_CHARS)
    body_cut: bool
    state: PullState
    base: str = Field(max_length=255)
    head: str = Field(max_length=255)
    changed_files: int = Field(ge=0)  # as GitHub counts them (may be more than are listed)
    files: tuple[ChangedFile, ...] = Field(max_length=MAX_PR_FILES)
    checks: PullRequestChecks | None  # None: they could not be read (never the same as passed)

    @model_validator(mode="after")
    def _within_caps(self) -> PullRequestRead:
        if sum(len(f.patch or "") for f in self.files) > MAX_PATCHES_CHARS:
            raise ValueError("the patches hold more text than an agent may read")
        return self


class OpenPull(_Shape):
    """One open pull request in the list. ``title`` is untrusted text on one line."""

    number: int = Field(ge=1, le=MAX_PR_NUMBER)
    title: str = Field(max_length=MAX_TITLE_CHARS)
    draft: bool
    updated: date


class OpenPulls(_Shape):
    """A repository's open pull requests, the last updated first; ``more``: some are not listed."""

    repo: str = Field(pattern=REPO_PATTERN)
    listed: tuple[OpenPull, ...] = Field(max_length=MAX_OPEN_PULLS)
    more: bool


class CodeFileRead(_Shape):
    """One file's text at a ref (``ref`` ``None``: the main branch). ``text`` is untrusted."""

    repo: str = Field(pattern=REPO_PATTERN)
    path: PlainPath
    ref: str | None = Field(default=None, max_length=MAX_REF_CHARS)
    text: str | None = Field(max_length=MAX_CODE_CHARS)  # None: not text (an image, a binary) or too big
    cut: bool = False

    @model_validator(mode="after")
    def _cut_only_text(self) -> CodeFileRead:
        if self.cut and self.text is None:
            raise ValueError("only a shown text can be cut")
        if self.ref is not None and not is_plain_ref(self.ref):
            raise ValueError("the ref is not a plain branch, tag or commit name")
        return self
