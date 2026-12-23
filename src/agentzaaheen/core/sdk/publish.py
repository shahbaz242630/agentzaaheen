"""Publishing an accepted result as a GitHub pull request: the pure parts (ADR-SEC-024, F23).

No network, no store, no secrets kept. The core's publisher (``core.policy.publishing``), its set-up
(``core.policy.publisher``) and the one GitHub client that may write (``core.net.github_publish``) use these:

- :class:`FilePlan`: one publication exactly as a person approves it: the result, the repository and
  whether it is public, the branch the pull request asks to merge into, the path and the exact file.
  :attr:`FilePlan.digest` is the SHA-256 of all of them (with the file's own SHA-256), and
  :func:`publish_purpose` is what one passkey touch signs: this result and exactly that digest.
- :func:`branch_name`: our own branch, ``agentzaaheen/publish-<publication id>``: made only here, so a lost
  answer is settled by looking for exactly this branch and its pull request.
- :func:`commit_message`, :func:`pull_title` and :func:`pull_body`: fixed words with the path only. An agent's
  title is never in them: GitHub acts on words there (``fixes #1`` closes an issue, ``@name`` tells a person).
- :class:`Step`: how one write at GitHub ended (:func:`step_for`): done, refused, or not known.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal
from uuid import UUID

CONNECTOR = (
    "github-publish"  # the manifest's id, and the vault slot's connector (never the reader's "github")
)
TOKEN_SLOT = "token"  # noqa: S105  # nosec B105  # a slot's name, not a secret
DAILY_CAP = 5  # publications a workspace may start in a day (ADR-SEC-024 point 8)
DAY = timedelta(days=1)
BRANCH_PREFIX = "agentzaaheen/publish-"
# Fine-grained tokens only: a classic token (ghp_...) reaches every repository its owner can.
KEY_PATTERN = re.compile(r"^github_pat_[A-Za-z0-9_]{60,255}$")
CLASSIC_KEY = re.compile(r"^(gh[pousr]_|[0-9a-f]{40}$)")
# A branch name as GitHub gives it, plain enough to place in a path and to sign.
BASE_BRANCH = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._/-]{0,199}$")
_HASH = re.compile(r"^[0-9a-f]{64}$")

# approved -> sending -> opened | failed | maybe; maybe -> opened | failed (settled by looking, never by
# trying again)
type PublicationState = Literal["approved", "sending", "opened", "failed", "maybe"]
PUBLICATION_STATES: frozenset[str] = frozenset({"approved", "sending", "opened", "failed", "maybe"})


class Protection(StrEnum):
    """What GitHub says guards the default branch, as far as this key may read it. Never a guess."""

    PULL_REQUEST = "pull_request"  # an active rule: changes need a pull request
    SOME_RULES = (
        "some_rules"  # GitHub says it is protected; whether that needs a pull request was not readable
    )
    NONE = "none"  # both answers were read, and neither names any protection
    UNKNOWN = "unknown"  # it could not be checked


@dataclass(frozen=True)
class RepoFacts:
    """What the publisher needs to know of its repository, read fresh (never from a page)."""

    repo: str  # owner/name as GitHub spells it
    public: bool
    base: str  # the default branch
    head: str  # its newest commit: what our branch starts from
    key_expires_at: datetime | None = None


@dataclass(frozen=True)
class FilePlan:
    """One publication exactly as it is shown, signed and sent."""

    review_id: UUID
    repo: str
    public: bool
    base: str
    path: str
    text: str = field(repr=False)

    @property
    def content(self) -> bytes:
        """The file's exact bytes."""
        return self.text.encode("utf-8")

    @property
    def file_hash(self) -> str:
        """The SHA-256 of the exact file, as 64 hex characters."""
        return hashlib.sha256(self.content).hexdigest()

    @property
    def digest(self) -> str:
        """The SHA-256 of everything approved: result, repository, public or not, base, path and file."""
        parts = [str(self.review_id), self.repo, self.public, self.base, self.path, self.file_hash]
        exact = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(exact.encode("utf-8")).hexdigest()


def publish_purpose(workspace_id: UUID, plan: FilePlan) -> str:
    """What one person's passkey signs to publish one result: this result and exactly this plan."""
    return f"step:publish:{workspace_id}:{plan.review_id}:{plan.digest}"


def close_purpose(workspace_id: UUID, publication_id: UUID) -> str:
    """What one person's passkey signs to close exactly one publication that GitHub cannot tell about."""
    return f"step:publish:{workspace_id}:close:{publication_id}"


def is_digest(value: str) -> bool:
    """Whether ``value`` is a digest as :attr:`FilePlan.digest` gives it."""
    return _HASH.fullmatch(value) is not None


def branch_name(publication_id: UUID) -> str:
    """Our own branch for one publication, made from its id only."""
    return f"{BRANCH_PREFIX}{publication_id}"


def pull_url(repo: str, number: int) -> str:
    """A pull request's address, built from our own row (never an address GitHub sent)."""
    return f"https://github.com/{repo}/pull/{number}"


def commit_message(path: str) -> str:
    """The commit's fixed words: the path only, never the agent's."""
    return f"Add {path}"


def pull_title(path: str) -> str:
    """The pull request's fixed title: the path only, never the agent's words."""
    return f"Publish {path}"


def pull_body(path: str) -> str:
    """The pull request's fixed text."""
    return (
        f"Agent Zaaheen adds one new file, `{path}`, after a person approved it with their passkey.\n\n"
        "Read it before you merge. Agent Zaaheen never merges, and it changes no other file."
    )


@dataclass(frozen=True)
class Step:
    """How one write at GitHub ended: ``done``, ``refused`` (nothing was made) or ``unknown``."""

    state: Literal["done", "refused", "unknown"]
    status: int | None = None
    number: int | None = None  # the pull request's number, once opened


_CREATED = 201


def step_for(status: int, number: int | None = None) -> Step:
    """GitHub's answer to one create: 201 done, any 4xx refused, anything else not known."""
    if status == _CREATED:
        return Step("done", status, number)
    if 400 <= status < 500:  # the 4xx range
        return Step("refused", status)
    return Step("unknown", status)


@dataclass(frozen=True)
class Trace:
    """What was found of one publication at GitHub: our own branch, and its pull request."""

    branch: bool
    number: int | None = None


__all__ = [
    "BASE_BRANCH",
    "BRANCH_PREFIX",
    "CLASSIC_KEY",
    "CONNECTOR",
    "DAILY_CAP",
    "DAY",
    "KEY_PATTERN",
    "PUBLICATION_STATES",
    "TOKEN_SLOT",
    "FilePlan",
    "Protection",
    "PublicationState",
    "RepoFacts",
    "Step",
    "Trace",
    "branch_name",
    "close_purpose",
    "commit_message",
    "is_digest",
    "publish_purpose",
    "pull_body",
    "pull_title",
    "pull_url",
    "step_for",
]
