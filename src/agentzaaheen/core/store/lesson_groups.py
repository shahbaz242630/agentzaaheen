"""How marks group into a lesson, by code only (ADR-050 slice 1; no model, no email words).

A lesson forms from people's **Not important** marks on emails of one kind in one project:

- only ``not_important`` marks, only on emails sorted **L3** (never L4) where **no** ``severe.*`` rule fired
  (:func:`eligible`);
- the kind (:class:`GroupKey`) is the triage ``category``, the sorted ``rule_ids``, the sender's domain
  (lower-cased, after the ``@``) and the List-Id (``None`` allowed); ``hash`` is the SHA-256 of that key;
- the **threshold** (:attr:`Group.qualifies`): at least :data:`MIN_CLICKS` separate **clicks** (one click is
  one ``(marked_by, marked_at)`` pair: a group mark or a Mark all is one click, however many emails it
  touched) on at least :data:`MIN_DAYS` different UTC days, and no ``dealt_with`` mark of the same key
  newer than the newest Not important mark (a person handled one: the lesson is contradicted).

Sender domain and List-Id are attacker-controlled: they only group, they never decide on their own.
:func:`lesson_text` words a lesson from the category and the counts only (a fixed template), and
:func:`held_out` keeps about 1 email in 10 out of every suggestion, so the difference can be measured.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID

KIND = "email.not_important"
MIN_CLICKS = 3
MIN_DAYS = 2
HOLDOUT_EVERY = 10  # an email whose id hashes to 0 modulo this gets no suggestion (~10%)
NOT_IMPORTANT = "not_important"
DEALT_WITH = "dealt_with"
SEVERE_PREFIX = "severe."
SUGGESTED_CLASS = "L3"  # the only class a lesson may ever suggest on


@dataclass(frozen=True)
class GroupKey:
    """The stated kind of email a lesson is about."""

    category: str
    rule_ids: tuple[str, ...]  # sorted, each once
    sender_domain: str | None
    list_id: str | None

    @property
    def hash(self) -> str:
        """The SHA-256 of the canonical key (hex): the lesson's ``group_hash``."""
        canonical = json.dumps(
            [self.category, list(self.rule_ids), self.sender_domain, self.list_id],
            separators=(",", ":"),
            ensure_ascii=True,
        )
        return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def sender_domain(sender: str) -> str | None:
    """The sender's domain, lower-cased (after the last ``@``); ``None`` when there is none."""
    _, at, domain = sender.strip().rpartition("@")
    found = domain.strip().casefold()
    return found if at and found else None


def key_of(category: str, rule_ids: Iterable[str], sender: str, list_id: str | None) -> GroupKey:
    """The key of one email from its stored class and headers."""
    listed = list_id.strip().casefold() if list_id is not None else ""
    return GroupKey(
        category=category,
        rule_ids=tuple(sorted(set(rule_ids))),
        sender_domain=sender_domain(sender),
        list_id=listed or None,
    )


def severe(rule_ids: Iterable[str]) -> bool:
    """Whether any ``severe.*`` rule fired: then no lesson and no suggestion, ever."""
    return any(r.startswith(SEVERE_PREFIX) for r in rule_ids)


def may_suggest(mail_class: str, rule_ids: Iterable[str]) -> bool:
    """Whether a lesson may ever touch an email of this class and rules (L3, no severe rule)."""
    return mail_class == SUGGESTED_CLASS and not severe(rule_ids)


def held_out(message_id: UUID) -> bool:
    """Whether the email is in the holdout: ``sha256(message_id) % 10 == 0`` gets no suggestion."""
    digest = hashlib.sha256(str(message_id).encode("ascii")).digest()
    return int.from_bytes(digest, "big") % HOLDOUT_EVERY == 0


@dataclass(frozen=True)
class MarkFact:
    """One mark with the stored facts of its email: never its words."""

    message_id: UUID
    mail_class: str
    key: GroupKey
    mark: str
    marked_by: str
    marked_at: datetime

    @property
    def eligible(self) -> bool:
        """A Not important mark on an L3 email with no severe rule: it may count as evidence."""
        return self.mark == NOT_IMPORTANT and may_suggest(self.mail_class, self.key.rule_ids)


def _day(at: datetime) -> date:
    return at.astimezone(UTC).date()


@dataclass(frozen=True)
class Group:
    """The marks of one key: the evidence (eligible marks) and whether a newer Dealt with contradicts it."""

    key: GroupKey
    evidence: tuple[MarkFact, ...]
    contradicted: bool

    @property
    def clicks(self) -> int:
        """Separate clicks: one ``(marked_by, marked_at)`` pair each (a Mark all is one)."""
        return len({(f.marked_by, f.marked_at) for f in self.evidence})

    @property
    def days(self) -> int:
        """Different UTC days the clicks were made on."""
        return len({_day(f.marked_at) for f in self.evidence})

    @property
    def qualifies(self) -> bool:
        """Enough separate clicks on enough days, and not contradicted."""
        return self.clicks >= MIN_CLICKS and self.days >= MIN_DAYS and not self.contradicted


def groups_of(facts: Sequence[MarkFact]) -> dict[str, Group]:
    """Every key that has evidence, by its hash."""
    evidence: dict[str, list[MarkFact]] = {}
    keys: dict[str, GroupKey] = {}
    for fact in facts:
        if fact.eligible:
            evidence.setdefault(fact.key.hash, []).append(fact)
            keys[fact.key.hash] = fact.key
    handled: dict[str, datetime] = {}
    for fact in facts:
        if fact.mark == DEALT_WITH:
            newest = handled.get(fact.key.hash)
            handled[fact.key.hash] = fact.marked_at if newest is None else max(newest, fact.marked_at)
    out: dict[str, Group] = {}
    for hashed, found in evidence.items():
        newest_not_important = max(f.marked_at for f in found)
        dealt = handled.get(hashed)
        out[hashed] = Group(
            key=keys[hashed],
            evidence=tuple(sorted(found, key=lambda f: (f.marked_at, str(f.message_id)))),
            contradicted=dealt is not None and dealt > newest_not_important,
        )
    return out


def category_label(category: str) -> str:
    """Our own words for a triage category: ``how_to`` becomes "How to"."""
    return category.replace("_", " ").capitalize()


def lesson_text(group: Group) -> str:
    """The lesson's sentence, from the category label and the counts only (a fixed template)."""
    where = "the same sender domain and mailing list" if group.key.list_id else "the same sender domain"
    return (
        f"Emails sorted as {category_label(group.key.category)}, from {where}, were marked Not important "
        f"{group.clicks} times on {group.days} days."
    )


__all__ = [
    "DEALT_WITH",
    "HOLDOUT_EVERY",
    "KIND",
    "MIN_CLICKS",
    "MIN_DAYS",
    "NOT_IMPORTANT",
    "Group",
    "GroupKey",
    "MarkFact",
    "category_label",
    "groups_of",
    "held_out",
    "key_of",
    "lesson_text",
    "may_suggest",
    "sender_domain",
    "severe",
]
