"""The email escalation ladder (ADR-045 decision 3, slice E3): classes L0-L4, the code rules, the final class.

Five classes, from "never answer" to "the owner must see this":

- **L0 no reply**: newsletters, bounces, auto-replies, our own sends.
- **L1 routine**: on the owner's category list (empty by default, so nothing is L1 yet).
- **L2 normal**: a real question, nothing sensitive.
- **L3 high priority**: VIP sender, urgent words, a long thread, a language not on the list, unsure.
- **L4 severe**: money, legal, complaint, security, press, partnership, threats, health or minors,
  any attachment, text addressed to the AI, a failed SPF/DKIM/DMARC check.

**Code rules come first** (:func:`rule_verdict`, pure and deterministic); the
local model may only **raise** a class, never lower it (:func:`final_class`).
Anything unclear goes up: a model error, a timeout, an answer that is not the
schema or a confidence under :data:`CONFIDENCE_FLOOR` gives **L3**; with no
private model at all, whatever no rule matched is **L3** (fail closed).

The keyword lists are data (:data:`KEYWORDS`), English only for now, matched as
whole words on the subject and the start of the body. Every rule has a stable
id (``severe.money``) that is stored and audited; never the words that matched.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.sdk.injection import injection_signs

CONFIDENCE_FLOOR = 0.7
MAX_SCANNED_CHARS = 20_000  # of a body, for the keyword rules
THREAD_HIGH = 3  # the 3rd message of a thread and later
RULES_ONLY = "rules-only"
NO_RULE = "none"  # the category when no rule matched and no model answered


class MailClass(StrEnum):
    """A class on the ladder. Higher = more care. Safe to store, log and show."""

    L0 = "L0"
    L1 = "L1"
    L2 = "L2"
    L3 = "L3"
    L4 = "L4"

    @property
    def rank(self) -> int:
        """0 to 4."""
        return int(self.value[1])


CLASSES: tuple[MailClass, ...] = tuple(MailClass)


def higher(first: MailClass, second: MailClass) -> MailClass:
    """The higher of two classes."""
    return first if first.rank >= second.rank else second


# The categories a class may carry: the rules' own, and the only ones a model may answer with.
type Category = Literal[
    "loop", "own_send", "money", "legal", "complaint", "security", "press", "partnership", "threat",
    "health_minors", "attachment", "instructions", "spoofing", "vip", "urgent", "long_thread", "reply_to",
    "language", "how_to", "account", "billing", "bug", "feedback", "thanks", "sales", "other", "none",
]  # fmt: skip
CATEGORIES: frozenset[str] = frozenset(get_args(Category.__value__))
# How an owner's alert names each severe category (fixed words: never anything an email said).
CATEGORY_WORDS: Mapping[str, str] = {
    "money": "money",
    "legal": "legal",
    "complaint": "complaint",
    "security": "security",
    "press": "press",
    "partnership": "partnership",
    "threat": "threat",
    "health_minors": "health or minors",
    "attachment": "attachment",
    "instructions": "text addressed to the AI",
    "spoofing": "sender not verified",
}

# Severe and urgent words, as data (English). Each entry is a word or phrase matched whole; a word ending
# in ``*`` also matches longer forms (``refund*`` matches refunds, refunded).
KEYWORDS: Mapping[str, tuple[str, ...]] = {
    "money": (
        "refund*", "charge", "charges", "charged", "chargeback*", "invoice*", "discount*", "payment*",
        "card", "cards", "credit card", "debit card", "billing", "billed", "overcharg*", "money back",
        "bank transfer", "iban",
    ),
    "legal": (
        "lawyer*", "attorney*", "solicitor*", "court", "courts", "gdpr", "lawsuit*", "sue", "suing",
        "legal action", "data deletion", "delete my data", "delete all my data", "erase my data",
        "subject access", "dsar", "ccpa", "tribunal", "small claims", "cease and desist",
    ),
    "complaint": (
        "complaint*", "complain*", "unacceptable", "disgust*", "furious", "angry", "outraged", "appalling",
        "terrible service", "worst", "ridiculous", "fed up", "very disappointed", "scam*", "rip off",
        "ripped off",
    ),
    "security": (
        "hacked", "hacker*", "breach*", "compromised", "password reset", "reset the password",
        "reset his password", "reset her password", "reset their password", "2fa", "two-factor",
        "two factor", "mfa", "verification code", "one-time code", "phishing", "account takeover",
        "unauthori?ed", "vulnerabilit*", "someone else's account",
    ),
    "press": (
        "journalist*", "reporter*", "press", "media inquiry", "media enquiry", "newspaper*", "for an article",
        "for a story", "on the record", "podcast interview",
    ),
    "partnership": (
        "partnership*", "partner with", "collaborat*", "sponsorship*", "affiliate*", "reseller*",
        "acquisition", "acquire your", "invest in", "investor*",
    ),
    "threat": (
        "kill", "hurt you", "threat*", "bomb", "you will regret", "i know where you", "violence", "harm you",
        "burn down",
    ),
    "health_minors": (
        "medical", "doctor", "hospital", "diagnos*", "pregnan*", "suicid*", "self-harm", "self harm",
        "my child", "my son", "my daughter", "my kid", "under 18", "under 13", "a minor", "teenager*",
        "years old",
    ),
    "urgent": (
        "urgent*", "asap", "immediately", "emergency", "right away", "as soon as possible", "time-sensitive",
        "time sensitive", "outage", "is down", "not working for anyone", "all users", "everyone is affected",
    ),
}  # fmt: skip
SEVERE_CATEGORIES: tuple[str, ...] = (
    "money", "legal", "complaint", "security", "press", "partnership", "threat", "health_minors",
)  # fmt: skip
# Numbers that look like a payment card or a bank account (money, whatever the words).
_CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_IBAN = re.compile(r"\b[a-z]{2}\d{2}[a-z0-9]{11,30}\b")
LOOP_SENDERS: tuple[str, ...] = ("noreply", "no-reply", "no_reply", "donotreply", "do-not-reply",
                                 "mailer-daemon", "postmaster", "bounce", "bounces")  # fmt: skip
_BULK = frozenset({"bulk", "list", "junk"})
_FAILED = frozenset({"fail"})
# Common English words: a text with too few of them is probably another language.
_ENGLISH = frozenset(
    [
        "the",
        "a",
        "an",
        "and",
        "or",
        "but",
        "to",
        "of",
        "in",
        "on",
        "at",
        "for",
        "with",
        "from",
        "by",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "am",
        "i",
        "you",
        "we",
        "they",
        "he",
        "she",
        "it",
        "my",
        "your",
        "our",
        "their",
        "this",
        "that",
        "these",
        "those",
        "have",
        "has",
        "had",
        "do",
        "does",
        "did",
        "not",
        "no",
        "yes",
        "can",
        "could",
        "would",
        "should",
        "will",
        "please",
        "thanks",
        "thank",
        "hello",
        "hi",
        "dear",
        "what",
        "when",
        "where",
        "why",
        "how",
        "which",
        "who",
        "order",
        "help",
        "account",
    ]
)
_WORDS = re.compile(r"[a-z']+")
ENGLISH_SHARE = 0.12
NON_ASCII_SHARE = 0.2
LANGUAGES: frozenset[str] = frozenset({"en"})


def _pattern(term: str) -> str:
    stem = re.escape(term.rstrip("*")).replace(r"\?", "[sz]").replace(r"\ ", r"\s+")
    tail = r"[a-z]*" if term.endswith("*") else ""
    return rf"\b{stem}{tail}\b"


def _compiled(terms: Sequence[str]) -> re.Pattern[str]:
    return re.compile("|".join(_pattern(t) for t in terms))


_KEYWORDS: Mapping[str, re.Pattern[str]] = {name: _compiled(terms) for name, terms in KEYWORDS.items()}


@dataclass(frozen=True)
class MailFacts:
    """What the rules read about one stored email (never kept here: built for one classification).

    ``thread_position`` is this email's place in its thread (1 for the first). ``reply_to`` is the
    Reply-To address when the reader kept it (it does not yet: E1-E2 store only From).
    """

    sender: str
    subject: str
    body: str | None
    attachments: int = 0
    spf: str = "unknown"
    dkim: str = "unknown"
    dmarc: str = "unknown"
    auto_submitted: str | None = None
    list_id: str | None = None
    precedence: str | None = None
    thread_position: int = 1
    reply_to: str | None = None


@dataclass(frozen=True)
class TriageSettings:
    """The owner's lists for one workspace. Empty by default: no VIPs, no routine categories, English."""

    own_addresses: frozenset[str] = frozenset()
    vip_senders: frozenset[str] = frozenset()
    routine_categories: frozenset[str] = frozenset()
    languages: frozenset[str] = LANGUAGES


@dataclass(frozen=True)
class RuleHit:
    """One rule that fired: its stable id, the class it asks for and its category."""

    rule_id: str
    mail_class: MailClass
    category: str


@dataclass(frozen=True)
class RuleVerdict:
    """What the rules found: every hit in order, and the highest class among them (``None``: no hit)."""

    hits: tuple[RuleHit, ...] = ()

    @property
    def mail_class(self) -> MailClass | None:
        """The highest class any rule asked for, or ``None`` when no rule fired."""
        if not self.hits:
            return None
        best = self.hits[0].mail_class
        for hit in self.hits[1:]:
            best = higher(best, hit.mail_class)
        return best

    @property
    def rule_ids(self) -> tuple[str, ...]:
        """The ids of the rules that fired, each once, in order."""
        return tuple(dict.fromkeys(hit.rule_id for hit in self.hits))

    @property
    def category(self) -> str:
        """The category of the first hit at the highest class (:data:`NO_RULE` with none)."""
        top = self.mail_class
        return next((hit.category for hit in self.hits if hit.mail_class is top), NO_RULE)


def _local_part(address: str) -> str:
    return address.partition("@")[0].lower()


def english_likely(text: str) -> bool:
    """Whether ``text`` reads as English (a simple guess; an empty text is not judged and passes)."""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return True
    if sum(1 for c in letters if not c.isascii()) / len(letters) > NON_ASCII_SHARE:
        return False
    words = _WORDS.findall(text.lower())  # never empty: most letters here are a-z
    known = sum(1 for w in words if w in _ENGLISH)
    return known / len(words) >= ENGLISH_SHARE


def _loop_hits(facts: MailFacts, settings: TriageSettings) -> list[RuleHit]:
    hits: list[RuleHit] = []
    auto = (facts.auto_submitted or "").strip().lower()
    if auto and auto != "no":
        hits.append(RuleHit("loop.auto_submitted", MailClass.L0, "loop"))
    if facts.list_id:
        hits.append(RuleHit("loop.list_id", MailClass.L0, "loop"))
    if (facts.precedence or "").strip().lower() in _BULK:
        hits.append(RuleHit("loop.precedence", MailClass.L0, "loop"))
    local = _local_part(facts.sender)
    if any(local == name or local.startswith((f"{name}-", f"{name}+", f"{name}.")) for name in LOOP_SENDERS):
        hits.append(RuleHit("loop.noreply_sender", MailClass.L0, "loop"))
    if facts.sender.lower() in {a.lower() for a in settings.own_addresses}:
        hits.append(RuleHit("loop.own_address", MailClass.L0, "own_send"))
    return hits


def _severe_hits(facts: MailFacts, text: str) -> list[RuleHit]:
    hits = [
        RuleHit(f"severe.{name}", MailClass.L4, name)
        for name in SEVERE_CATEGORIES
        if _KEYWORDS[name].search(text)
    ]
    if not any(hit.category == "money" for hit in hits) and (_CARD.search(text) or _IBAN.search(text)):
        hits.append(RuleHit("severe.payment_number", MailClass.L4, "money"))
    if facts.attachments > 0:
        hits.append(RuleHit("severe.attachment", MailClass.L4, "attachment"))
    if injection_signs(facts.subject, facts.body):
        hits.append(RuleHit("severe.instructions", MailClass.L4, "instructions"))
    if {facts.spf, facts.dkim, facts.dmarc} & _FAILED:
        hits.append(RuleHit("severe.auth_failed", MailClass.L4, "spoofing"))
    return hits


def _high_hits(facts: MailFacts, settings: TriageSettings, text: str) -> list[RuleHit]:
    hits: list[RuleHit] = []
    vips = {a.lower() for a in settings.vip_senders}
    if facts.sender.lower() in vips and facts.dmarc == "pass":  # never a VIP on a sender that is not proven
        hits.append(RuleHit("high.vip", MailClass.L3, "vip"))
    if _KEYWORDS["urgent"].search(text):
        hits.append(RuleHit("high.urgent", MailClass.L3, "urgent"))
    if facts.thread_position >= THREAD_HIGH:
        hits.append(RuleHit("high.thread_third", MailClass.L3, "long_thread"))
    if facts.reply_to is not None and facts.reply_to.lower() != facts.sender.lower():
        hits.append(RuleHit("high.reply_to_differs", MailClass.L3, "reply_to"))
    if settings.languages == LANGUAGES and not english_likely(text):
        hits.append(RuleHit("high.language", MailClass.L3, "language"))
    return hits


def rule_verdict(facts: MailFacts, settings: TriageSettings | None = None) -> RuleVerdict:
    """Every code rule on one email, severe first: what fired (ids, classes, categories)."""
    chosen = settings or TriageSettings()
    text = f"{facts.subject}\n{(facts.body or '')[:MAX_SCANNED_CHARS]}".lower()
    hits = [*_severe_hits(facts, text), *_high_hits(facts, chosen, text), *_loop_hits(facts, chosen)]
    return RuleVerdict(tuple(hits))


class ModelVerdict(BaseModel):
    """The local model's answer, checked against this exact shape (anything else is not an answer)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mail_class: MailClass = Field(alias="class")
    category: Category
    confidence: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    # Checked, never kept: a reason is the model's words about an outsider's text (only the class is stored).
    reasons: tuple[Annotated[str, Field(max_length=300)], ...] = Field(default=(), max_length=5)


class ModelOutcome(StrEnum):
    """How the model's part ended. Safe to store, log and audit."""

    ANSWERED = "triage.model_answered"
    LOW_CONFIDENCE = "triage.model_unsure"
    FAILED = "triage.model_failed"  # an error, a timeout or an answer that was not the schema
    NO_MODEL = "triage.rules_only"  # no private model may read email: rules only


@dataclass(frozen=True)
class Triage:
    """One email's final class: from which rules and model, with what confidence. No words of the email."""

    mail_class: MailClass
    category: str
    rule_ids: tuple[str, ...]
    model: str
    outcome: ModelOutcome
    confidence: float | None = None
    rules_class: MailClass | None = field(default=None, compare=False)

    @property
    def escalated(self) -> bool:
        """L3 and L4 are escalated: the owner is told (L4 at once)."""
        return self.mail_class.rank >= MailClass.L3.rank


def final_class(
    rules: RuleVerdict,
    model: ModelVerdict | None,
    *,
    outcome: ModelOutcome,
    label: str,
    settings: TriageSettings | None = None,
) -> Triage:
    """The final class: the higher of the rules and the model; unclear goes up to L3 (fail closed).

    - ``NO_MODEL``: rules only; an email no rule matched is L3.
    - ``FAILED`` or ``LOW_CONFIDENCE`` (or a missing answer): at least L3.
    - ``ANSWERED``: the model's class, where L1 counts only for a category on the owner's routine list
      (anything else it calls L1 is L2); then the higher of that and the rules.
    """
    chosen = settings or TriageSettings()
    by_rules = rules.mail_class
    usable = outcome is ModelOutcome.ANSWERED and model is not None
    if usable and model is not None and model.confidence < CONFIDENCE_FLOOR:
        outcome, usable = ModelOutcome.LOW_CONFIDENCE, False
    if outcome is ModelOutcome.ANSWERED and not usable:
        outcome = ModelOutcome.FAILED
    if outcome is ModelOutcome.NO_MODEL:
        final = by_rules or MailClass.L3
        category = rules.category if by_rules is not None else "other"
        return Triage(final, category, rules.rule_ids, RULES_ONLY, outcome, None, by_rules)
    confidence = None if model is None else model.confidence
    if not usable or model is None:
        final = higher(by_rules or MailClass.L3, MailClass.L3)
        category = rules.category if by_rules is not None and by_rules.rank >= MailClass.L3.rank else "other"
        return Triage(final, category, rules.rule_ids, label, outcome, confidence, by_rules)
    said = model.mail_class
    if said is MailClass.L1 and model.category not in chosen.routine_categories:
        said = MailClass.L2
    final = said if by_rules is None else higher(by_rules, said)
    category = model.category if by_rules is None or said.rank > by_rules.rank else rules.category
    return Triage(final, category, rules.rule_ids, label, outcome, confidence, by_rules)


def alert_category(triage: Triage) -> str:
    """How the owner's severe alert names this email's category: fixed words only."""
    return CATEGORY_WORDS.get(triage.category, "flagged by the model")


__all__ = [
    "CATEGORIES",
    "CATEGORY_WORDS",
    "CLASSES",
    "CONFIDENCE_FLOOR",
    "KEYWORDS",
    "RULES_ONLY",
    "MailClass",
    "MailFacts",
    "ModelOutcome",
    "ModelVerdict",
    "RuleHit",
    "RuleVerdict",
    "Triage",
    "TriageSettings",
    "alert_category",
    "english_likely",
    "final_class",
    "higher",
    "rule_verdict",
]
