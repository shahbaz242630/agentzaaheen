"""How people's corrections of agents' work group into a lesson, by code only (ADR-050 slice 2; no model).

A **fact** (:class:`WorkFact`) is one decision on one piece of an agent's work, by ids only:

- a draft (a proposal) a person **edited** (its edit names it: ``actions.replaces_action_id``), **rejected**
  with no replacement, or **approved** without an edit;
- one run's result (a chain's, or a single agent's scheduled one) the Board reviewer **sent back**
  (``needs_changes`` or ``do_not_use``) or a person set aside, or a person **accepted**. A run is one fact at
  most, however many rounds it took: one the Board sent back stays a correction whoever accepted it later
  (ADR-051 amendment 2). It may only *suggest* a lesson: a person makes it one.

Who it is for (``applies_to``) is ``role:<role id>`` (the agent whose run made the draft, or the agent of the
result's last task) or ``task:email_reply`` (a reply the chat wrote). A person's own reply is never a fact:
a person correcting their own words teaches no agent.

A **group** (:class:`WorkGroup`) is the corrections of one :class:`WorkKey`: the lesson kind, who it is for
and the target kind (drafts), the chain (chain results) or ``agent:<id>``
(:func:`agent_target`); ``hash`` is the SHA-256 of that key. It
**qualifies** with at least :data:`MIN_CORRECTIONS` corrections (each one decision) on at least
:data:`MIN_DAYS` UTC days, unless a newer approval without edit (drafts) or a newer acceptance (results)
contradicts it. :func:`draft_text` and :func:`chain_text` word a lesson from fixed templates and counts.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from uuid import UUID

DRAFT_EDITED = "draft.edited"
DRAFT_REJECTED = "draft.rejected"
CHAIN_REVIEW = "chain.review"
PERSON_TAUGHT = "person.taught"
WORK_KINDS = (DRAFT_EDITED, DRAFT_REJECTED, CHAIN_REVIEW)  # the kinds a group of corrections forms
EMAIL_REPLY = "task:email_reply"  # the chat, and anyone who writes email replies through it
ROLE_PREFIX = "role:"
AGENT_PREFIX = "agent:"  # a single agent's scheduled results; a chain's target is its bare id, so never equal
MIN_CORRECTIONS = 3
MIN_DAYS = 2
REVIEWER = "system:board_reviewer"  # who a result's verdict is from, when it (not a person) corrected it
# Our own words for a target kind (drafts); any other is its name with spaces.
TARGET_LABELS = {"email_thread": "email replies"}


class Outcome(StrEnum):
    """What happened to one piece of work."""

    EDITED = "edited"  # a person edited the draft before approving it
    REJECTED = "rejected"  # a person turned the draft down, with no replacement
    APPROVED = "approved"  # approved without an edit: contradicts the draft groups
    SENT_BACK = "sent_back"  # the reviewer sent a run's result back, or a person set it aside
    ACCEPTED = "accepted"  # a person accepted a run's result, never sent back: contradicts its group


_CORRECTION_KIND = {
    Outcome.EDITED: DRAFT_EDITED,
    Outcome.REJECTED: DRAFT_REJECTED,
    Outcome.SENT_BACK: CHAIN_REVIEW,
}


@dataclass(frozen=True)
class WorkKey:
    """The stated kind of correction a lesson is about."""

    kind: str
    applies_to: str
    target: str  # the target kind (drafts), the chain's id, or agent:<id> (a single agent's results)

    @property
    def hash(self) -> str:
        """The SHA-256 of the canonical key (hex): the lesson's ``group_hash``."""
        canonical = json.dumps([self.kind, self.applies_to, self.target], separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class WorkFact:
    """One decision on one action (``action_id``) or one run's result (``review_id``), by ids only."""

    action_id: UUID | None
    review_id: UUID | None
    applies_to: str
    target: str
    outcome: Outcome
    by: str
    at: datetime
    points: tuple[str, ...] = ()  # the reviewer's points (results): the reviewer's own words

    @property
    def correction(self) -> bool:
        """Whether this decision corrects the work (an edit, a rejection, a result sent back)."""
        return self.outcome in _CORRECTION_KIND

    @property
    def key(self) -> WorkKey | None:
        """The group a correction counts in (``None`` for an approval or an acceptance)."""
        kind = _CORRECTION_KIND.get(self.outcome)
        return None if kind is None else WorkKey(kind, self.applies_to, self.target)

    def contradicts(self, key: WorkKey) -> bool:
        """Whether this decision says the work of ``key`` was right as it was."""
        if key.applies_to != self.applies_to or key.target != self.target:
            return False
        if key.kind == CHAIN_REVIEW:
            return self.outcome is Outcome.ACCEPTED
        return self.outcome is Outcome.APPROVED


def _day(at: datetime) -> date:
    return at.astimezone(UTC).date()


@dataclass(frozen=True)
class WorkGroup:
    """The corrections of one key, and whether a newer approval or acceptance contradicts them."""

    key: WorkKey
    evidence: tuple[WorkFact, ...]  # oldest first
    contradicted: bool

    @property
    def corrections(self) -> int:
        """How many decisions corrected the work (each edit, rejection or set-aside is its own)."""
        return len(self.evidence)

    @property
    def days(self) -> int:
        """Different UTC days the corrections were made on."""
        return len({_day(f.at) for f in self.evidence})

    @property
    def qualifies(self) -> bool:
        """Enough corrections on enough days, and not contradicted."""
        return self.corrections >= MIN_CORRECTIONS and self.days >= MIN_DAYS and not self.contradicted

    def points(self) -> list[str]:
        """The reviewer's points among the evidence, the newest review's first (in their own order)."""
        return [p for fact in reversed(self.evidence) for p in fact.points]


def work_groups(facts: Iterable[WorkFact]) -> dict[str, WorkGroup]:
    """Every key that has corrections, by its hash."""
    found = list(facts)
    evidence: dict[str, list[WorkFact]] = {}
    keys: dict[str, WorkKey] = {}
    for fact in found:
        key = fact.key
        if key is not None:
            evidence.setdefault(key.hash, []).append(fact)
            keys[key.hash] = key
    out: dict[str, WorkGroup] = {}
    for hashed, corrections in evidence.items():
        key = keys[hashed]
        newest = max(f.at for f in corrections)
        out[hashed] = WorkGroup(
            key=key,
            evidence=tuple(sorted(corrections, key=lambda f: (f.at, str(f.action_id or f.review_id)))),
            contradicted=any(f.contradicts(key) and f.at > newest for f in found),
        )
    return out


def agent_target(agent_id: UUID) -> str:
    """The target of a single agent's scheduled results: ``agent:<id>``."""
    return f"{AGENT_PREFIX}{agent_id}"


def target_label(target: str) -> str:
    """Our own words for a draft's target kind: ``email_thread`` is "email replies"."""
    return TARGET_LABELS.get(target, target.replace("_", " "))


def draft_text(group: WorkGroup) -> str:
    """A draft lesson's sentence, from fixed templates and the counts (the person is expected to edit it)."""
    label = target_label(group.key.target)
    if group.key.kind == DRAFT_EDITED:
        return (
            f"People edited {group.corrections} of the drafts you wrote for {label} before approving them, "
            f"on {group.days} days. Look at their edits and say what to do differently."
        )
    return (
        f"People turned down {group.corrections} of the drafts you wrote for {label} without editing them, "
        f"on {group.days} days."
    )


def chain_text(group: WorkGroup, chain_name: str | None) -> str:
    """A result lesson's sentence when no reviewer point can be used (a fixed template).

    The chain's name is the owner's own words; it is left out when ``None``. A single agent's scheduled
    results name no chain: who the lesson is for already says which agent.
    """
    if group.key.target.startswith(AGENT_PREFIX):
        return (
            f"{group.corrections} results of this agent's own scheduled work were sent back or set aside, "
            f"on {group.days} days. Look at what was wrong and say what to do differently."
        )
    chain = f"the chain {chain_name}" if chain_name else "one of this project's chains"
    return (
        f"The Board reviewer sent back {group.corrections} results of {chain}, on {group.days} days. "
        "Look at what was sent back and say what to do differently."
    )


def role_of(applies_to: str) -> str | None:
    """The role id a ``role:<id>`` names, or ``None`` (``task:email_reply``)."""
    return applies_to.removeprefix(ROLE_PREFIX) if applies_to.startswith(ROLE_PREFIX) else None


def role_label(role_id: str) -> str:
    """Our own words for a role id: ``customer-support`` is "Customer support"."""
    return role_id.replace("-", " ").capitalize()


def applies_label(applies_to: str | None) -> str | None:
    """Who a lesson is for, in plain words (``None`` for an email lesson)."""
    if applies_to is None:
        return None
    if applies_to == EMAIL_REPLY:
        return "Email replies (chat)"
    role = role_of(applies_to)
    return role_label(role) if role else applies_to


def ranked(groups: Sequence[WorkGroup]) -> list[WorkGroup]:
    """The groups to propose, the most corrected first (then the most days, then the key: a stable order)."""
    return sorted(groups, key=lambda g: (-g.corrections, -g.days, g.key.hash))


__all__ = [
    "AGENT_PREFIX",
    "CHAIN_REVIEW",
    "DRAFT_EDITED",
    "DRAFT_REJECTED",
    "EMAIL_REPLY",
    "MIN_CORRECTIONS",
    "MIN_DAYS",
    "PERSON_TAUGHT",
    "REVIEWER",
    "ROLE_PREFIX",
    "WORK_KINDS",
    "Outcome",
    "WorkFact",
    "WorkGroup",
    "WorkKey",
    "agent_target",
    "applies_label",
    "chain_text",
    "draft_text",
    "ranked",
    "role_label",
    "role_of",
    "target_label",
    "work_groups",
]
