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
Two exceptions, by code, so that mail nobody needs to answer never "needs a
person" (V1-REVIEW item 6, 11 Dec 2026: nearly every email was L3 or L4):

- **List mail** (a List-Id or a bulk/list/junk Precedence: :data:`LIST_RULES`),
  newsletters and marketing, is **L0** whatever its words say and whatever the model said.
- **Automated mail** (an Auto-Submitted header or a no-reply sender, without list
  headers: :data:`AUTOMATED_RULES`) is **L0** unless a severe (L4) rule fired: a
  payment dispute, a failed payment or a security alert from a payment provider or
  a bank comes from a no-reply sender and stays severe, with its alert.

Neither applies to mail whose **sender check failed** (``severe.auth_failed``: SPF, DKIM
or DMARC said "fail"): list headers are the sender's own words, so a trick email dressed
as a newsletter stays severe and reaches a person (30 Dec 2026). Only a "fail" counts: no
result ("none", "unknown"), a "softfail" or an error proves nothing either way, and many
ordinary newsletters have one, so they stay L0. So does **proven list mail** (below): with a
DMARC pass one aligned check proved the sender, and an SPF or DKIM "fail" beside it is what
honest forwarding looks like. This is for list mail only: automated mail and a person's mail
with any "fail" stay severe.

Nor do they apply to mail from a proven VIP, nor when text addressed to the AI was
found (``severe.instructions``): that keeps the class it would have had, except on
**proven list mail** (list headers and a DMARC pass, :attr:`RuleVerdict.sender_proven`): a project
notification such as GitHub's about our own pull requests talks about prompts and
tools by nature, no reply ever goes to it, and its sign stays in its rule ids (CEO,
15 Dec 2026: 58 of one day's 69 severe emails were such notifications). A list header
on mail whose sender is not proven still keeps the sign's class. A **mailing
list on one of our own domains** (a List-Id ending in the domain of the connected
mailbox, as a Google Group such as ``team@`` adds to a customer's email) is not list
mail at all: its list headers are ignored and it is read like any person's email
(Chairman, 12 Dec 2026).
Anything unclear goes up: a model error, a timeout, an answer that is not the
schema or a confidence under :data:`CONFIDENCE_FLOOR` gives **L3**; with no
private model at all, whatever no rule matched is **L3** (fail closed).

The keyword lists are data (:data:`KEYWORDS`), English only for now, matched as
whole words on the subject and the start of the body, with web links taken out
first (:func:`scanned_text`): a tracking link is not words a person wrote, and a
body that is mostly links used to read as "another language". Every rule has a stable
id (``severe.money``) that is stored and audited; never the words that matched.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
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
# A loop name may start the sender's name (noreply-alerts@, bounces+123@) or end it after a separator
# (azure-noreply@, billing_noreply@, team.noreply@: V1-REVIEW item 11, 12 Dec 2026).
_LOOP_JOINS: tuple[str, ...] = ("-", "+", ".", "_")


def luhn_ok(digits: str) -> bool:
    """Whether a run of digits passes the card checksum (Luhn): every real card number does."""
    total = 0
    for place, char in enumerate(reversed(digits)):
        value = int(char) * (2 if place % 2 else 1)
        total += value - 9 if value > 9 else value  # the Luhn rule: 2 digits added
    return total % 10 == 0


def iban_ok(candidate: str) -> bool:
    """Whether a candidate passes the IBAN checksum (ISO 13616, mod 97): every real IBAN does."""
    moved = (candidate[4:] + candidate[:4]).upper()
    return int("".join(str(int(char, 36)) for char in moved)) % 97 == 1  # the IBAN rule


def payment_number_in(text: str) -> bool:
    """A payment card number or an IBAN in ``text``, its checksum right (an alert's long ids are not)."""
    cards = (re.sub(r"[ -]", "", found.group()) for found in _CARD.finditer(text))
    return any(map(luhn_ok, cards)) or any(iban_ok(found.group()) for found in _IBAN.finditer(text))


_BULK = frozenset({"bulk", "list", "junk"})
# The loop rules that mean list mail (newsletters, marketing): L0 whatever its words say (but see
# :data:`_KEEPS_CLASS`).
LIST_RULES: frozenset[str] = frozenset({"loop.list_id", "loop.precedence"})
# The loop rules that mean automated mail: L0 unless a severe rule fired.
AUTOMATED_RULES: frozenset[str] = frozenset({"loop.auto_submitted", "loop.noreply_sender"})
# The loop rules that mean no person outside our team wrote it, so its sender's name is no customer's
# (:func:`from_a_person`): list mail, automated mail, and our own address.
NOT_A_PERSON_RULES: frozenset[str] = LIST_RULES | AUTOMATED_RULES | {"loop.own_address"}
# Public mail services: strangers share these domains, so a sender there is never "on our own domain".
PUBLIC_MAIL_DOMAINS: frozenset[str] = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "yahoo.com",
    "ymail.com", "icloud.com", "me.com", "mac.com", "aol.com", "proton.me", "protonmail.com", "pm.me",
    "gmx.com", "gmx.net", "mail.com", "zoho.com", "yandex.com", "fastmail.com", "hey.com",
})  # fmt: skip
# Never made L0 by the two rules above: a proven VIP, a failed sender check, and text addressed to the
# AI. The last two do not hold back list mail whose sender is proven (:attr:`RuleVerdict.sender_proven`).
_PROVEN_LIST_MAY: frozenset[str] = frozenset({"severe.auth_failed", "severe.instructions"})
_KEEPS_CLASS: frozenset[str] = frozenset({"high.vip"}) | _PROVEN_LIST_MAY
# The list's own id in a List-Id header: ``"Team" <team.example.com>`` gives ``team.example.com``.
_LIST_HOST = re.compile(r"<([^<>\s]+)>")
# A web link (http, https or www), and what is left of one in "<...>" as plain-text bodies write them.
_LINK = re.compile(r"<?\b(?:https?://|www\.)[^\s<>]*>?")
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
    Reply-To's first address (``None``: none, or none readable); ``reply_to_flag`` says when it named
    several addresses or one that could not be read (``core.sdk.email.reply_to_of``).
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
    reply_to_flag: str | None = None


@dataclass(frozen=True)
class TriageSettings:
    """The owner's lists for one workspace. Empty by default: no VIPs, no routine categories, English.

    ``own_addresses`` come from the connected mailbox; the three lists from the workspace's email
    settings (:func:`clean_lists` makes them, :func:`lists_problem` checks them).
    """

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
    # The sender's domain is proven (DMARC pass). Not stored: a verdict rebuilt without it is unproven.
    sender_proven: bool = False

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
    def list_mail(self) -> bool:
        """List mail (:data:`LIST_RULES`): newsletters and marketing."""
        return bool(set(self.rule_ids) & LIST_RULES)

    @property
    def automated(self) -> bool:
        """Automated mail (:data:`AUTOMATED_RULES`) that is not list mail: notifications, receipts, alerts."""
        return bool(set(self.rule_ids) & AUTOMATED_RULES) and not self.list_mail

    @property
    def no_reply_needed(self) -> bool:
        """L0 whatever the model says: list mail, or automated mail with no severe rule fired.

        Never for a proven VIP; nor when a sender check failed or text addressed to the AI was found,
        unless it is list mail whose sender is proven (:attr:`sender_proven`).
        """
        keeps = set(self.rule_ids) & _KEEPS_CLASS
        if self.list_mail and self.sender_proven:
            keeps -= _PROVEN_LIST_MAY
        if keeps:
            return False
        return self.list_mail or (self.automated and self.mail_class is not MailClass.L4)

    @property
    def category(self) -> str:
        """The category of the first hit at the highest class (:data:`NO_RULE` with none)."""
        top = self.mail_class
        return next((hit.category for hit in self.hits if hit.mail_class is top), NO_RULE)


def scanned_text(subject: str, body: str | None) -> str:
    """What the word rules read: the subject and the start of the body, lowercased, web links taken out."""
    text = f"{subject}\n{(body or '')[:MAX_SCANNED_CHARS]}".lower()
    return _LINK.sub(" ", text)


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


def _own_list(list_id: str, own_addresses: frozenset[str]) -> bool:
    """Whether the List-Id names a list on the domain of one of our own addresses (a group of ours)."""
    found = _LIST_HOST.search(list_id)
    host = (found.group(1) if found else list_id).strip().lower().rstrip(".")
    domains = {a.partition("@")[2].strip().lower() for a in own_addresses if "@" in a}
    return any(d and (host == d or host.endswith(f".{d}")) for d in domains)


def _loop_hits(facts: MailFacts, settings: TriageSettings) -> list[RuleHit]:
    hits: list[RuleHit] = []
    auto = (facts.auto_submitted or "").strip().lower()
    if auto and auto != "no":
        hits.append(RuleHit("loop.auto_submitted", MailClass.L0, "loop"))
    # A group of ours (a customer writing to team@) is a person's email: its list headers are ignored.
    ours = bool(facts.list_id) and _own_list(facts.list_id or "", settings.own_addresses)
    if facts.list_id and not ours:
        hits.append(RuleHit("loop.list_id", MailClass.L0, "loop"))
    if (facts.precedence or "").strip().lower() in _BULK and not ours:
        hits.append(RuleHit("loop.precedence", MailClass.L0, "loop"))
    local = _local_part(facts.sender)
    if any(
        local == name
        or local.startswith(tuple(f"{name}{join}" for join in _LOOP_JOINS))
        or local.endswith(tuple(f"{join}{name}" for join in _LOOP_JOINS))
        for name in LOOP_SENDERS
    ):
        hits.append(RuleHit("loop.noreply_sender", MailClass.L0, "loop"))
    if facts.sender.lower() in {a.lower() for a in settings.own_addresses}:
        hits.append(RuleHit("loop.own_address", MailClass.L0, "own_send"))
    return hits


def _domain(address: str) -> str:
    return address.rpartition("@")[2].strip().lower().rstrip(".")


def from_a_person(
    facts: MailFacts, own_addresses: frozenset[str], *, ours: frozenset[str] = frozenset()
) -> bool:
    """Whether a person outside our own team wrote this email: only their names are customers' names.

    The customer-name check learns the name each sender gave (14 Dec 2026: it had learned "GitHub",
    "Google" and the owner's own name, so every cloud chat about our own tech stack was refused). Not a
    person's: what the loop rules call list mail or automated mail, or our own address
    (:data:`NOT_A_PERSON_RULES`); nor a sender on the connected mailbox's own domain (a colleague),
    unless that domain is a public mail service strangers share (:data:`PUBLIC_MAIL_DOMAINS`) or the
    email came through a group of ours (a customer writing to team@ may arrive "via" our domain). Nor a
    sender at ``ours``: every mailbox the tenant connected, in any workspace (the owner writing from his
    personal mailbox to another workspace's team@ is not a customer).
    """
    settings = TriageSettings(own_addresses=own_addresses)
    if {hit.rule_id for hit in _loop_hits(facts, settings)} & NOT_A_PERSON_RULES:
        return False
    if facts.sender.strip().lower() in {address.strip().lower() for address in ours}:
        return False
    if facts.list_id and _own_list(facts.list_id, own_addresses):
        return True
    domains = {_domain(a) for a in own_addresses if "@" in a} - PUBLIC_MAIL_DOMAINS
    return _domain(facts.sender) not in domains


def _severe_hits(facts: MailFacts, text: str) -> list[RuleHit]:
    hits = [
        RuleHit(f"severe.{name}", MailClass.L4, name)
        for name in SEVERE_CATEGORIES
        if _KEYWORDS[name].search(text)
    ]
    if not any(hit.category == "money" for hit in hits) and payment_number_in(text):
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
    differs = facts.reply_to is not None and facts.reply_to.lower() != facts.sender.lower()
    if differs or facts.reply_to_flag is not None:  # several addresses, or one unreadable, differ too
        hits.append(RuleHit("high.reply_to_differs", MailClass.L3, "reply_to"))
    if _language_off_list(settings.languages, text):
        hits.append(RuleHit("high.language", MailClass.L3, "language"))
    return hits


def _language_off_list(languages: frozenset[str], text: str) -> bool:
    """Whether ``text`` is in a language not on the list (the check can only tell English from not).

    English only: anything that does not read as English. A list without English: anything that
    does. English and others: no guess is made (the text may be in one of the others).
    """
    if languages == LANGUAGES:
        return not english_likely(text)
    if "en" not in languages:
        return english_likely(text)
    return False


def rule_verdict(facts: MailFacts, settings: TriageSettings | None = None) -> RuleVerdict:
    """Every code rule on one email, severe first: what fired (ids, classes, categories)."""
    chosen = settings or TriageSettings()
    text = scanned_text(facts.subject, facts.body)
    hits = [*_severe_hits(facts, text), *_high_hits(facts, chosen, text), *_loop_hits(facts, chosen)]
    return RuleVerdict(tuple(hits), sender_proven=facts.dmarc.strip().lower() == "pass")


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

    Then list mail, and automated mail no severe rule fired on (:attr:`RuleVerdict.no_reply_needed`),
    is L0 whatever came out: nobody needs to answer it, and it never reaches the owner as "needs you".
    """
    triage = _ladder(rules, model, outcome=outcome, label=label, settings=settings)
    if rules.no_reply_needed and triage.mail_class is not MailClass.L0:
        return replace(triage, mail_class=MailClass.L0, category="loop")
    return triage


def _ladder(
    rules: RuleVerdict,
    model: ModelVerdict | None,
    *,
    outcome: ModelOutcome,
    label: str,
    settings: TriageSettings | None,
) -> Triage:
    """The higher of the rules and the model; unclear goes up to L3 (before the L0 exceptions)."""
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


def never_lower(before: MailClass, category: str, rule_ids: tuple[str, ...], fresh: Triage) -> Triage:
    """Another look's class (re-triage, 0056): the fresh one if it is higher, else the class it had.

    The model can only raise a class, so a second look never lowers one: when the fresh class is not
    higher, the email keeps its class, category and rules, with the fresh look's model, outcome and
    confidence (the model has now read it).
    """
    if fresh.mail_class.rank > before.rank:
        return fresh
    return replace(fresh, mail_class=before, category=category, rule_ids=rule_ids)


def alert_category(triage: Triage) -> str:
    """How the owner's severe alert names this email's category: fixed words only."""
    return CATEGORY_WORDS.get(triage.category, "flagged by the model")


# ---- The owner's lists (a workspace's email settings): what may be chosen, how a change moves the ladder.
# The categories the model may answer that an owner may call routine (L1): never a severe or a rule's own one.
ROUTINE_CHOICES: tuple[str, ...] = (
    "how_to",
    "account",
    "billing",
    "bug",
    "feedback",
    "thanks",
    "sales",
    "other",
)
MAX_VIPS = 200
MAX_VIP_CHARS = 320
MAX_LANGUAGES = 20
_VIP = re.compile(r"^[^@\s<>,]{1,64}@[^@\s<>,]{1,255}$")
_LANGUAGE = re.compile(r"^[a-z]{2}$", re.ASCII)  # an ISO 639-1 code


class ListsProblem(StrEnum):
    """Why a workspace's lists cannot be kept. Safe to log, audit and show."""

    BAD_ADDRESS = "email_settings.bad_address"
    TOO_MANY_VIPS = "email_settings.too_many_vips"
    BAD_CATEGORY = "email_settings.bad_category"
    BAD_LANGUAGE = "email_settings.bad_language"
    NO_LANGUAGE = "email_settings.no_language"
    TOO_MANY_LANGUAGES = "email_settings.too_many_languages"


def clean_lists(vips: Iterable[str], routine: Iterable[str], languages: Iterable[str]) -> TriageSettings:
    """The three lists as kept: trimmed, addresses and codes lowercased, blanks and repeats dropped."""
    return TriageSettings(
        vip_senders=frozenset(v.strip().lower() for v in vips if v.strip()),
        routine_categories=frozenset(c.strip() for c in routine if c.strip()),
        languages=frozenset(code.strip().lower() for code in languages if code.strip()),
    )


def _vip_ok(address: str) -> bool:
    return len(address) <= MAX_VIP_CHARS and address.isprintable() and _VIP.fullmatch(address) is not None


def lists_problem(lists: TriageSettings) -> ListsProblem | None:  # noqa: PLR0911  # one return per rule
    """The first rule the lists break, or ``None``.

    At most 200 plain addresses, known routine categories only, 1 to 20 two-letter language codes.
    """
    if len(lists.vip_senders) > MAX_VIPS:
        return ListsProblem.TOO_MANY_VIPS
    if not all(_vip_ok(address) for address in lists.vip_senders):
        return ListsProblem.BAD_ADDRESS
    if not lists.routine_categories <= set(ROUTINE_CHOICES):
        return ListsProblem.BAD_CATEGORY
    if not lists.languages:
        return ListsProblem.NO_LANGUAGE
    if len(lists.languages) > MAX_LANGUAGES:
        return ListsProblem.TOO_MANY_LANGUAGES
    if not all(_LANGUAGE.fullmatch(code) for code in lists.languages):
        return ListsProblem.BAD_LANGUAGE
    return None


@dataclass(frozen=True)
class ListsChange:
    """What a change of the lists does: counts for addresses (never which), names for the rest."""

    vips_added: int = 0
    vips_removed: int = 0
    routine_added: tuple[str, ...] = ()
    routine_removed: tuple[str, ...] = ()
    languages_added: tuple[str, ...] = ()
    languages_removed: tuple[str, ...] = ()

    @property
    def empty(self) -> bool:
        """Nothing changes."""
        return self == ListsChange()

    @property
    def lowers(self) -> bool:
        """Whether some email could now get less care (a riskier change: it needs a passkey).

        A VIP taken off (their mail is no longer L3), a routine category added (the model may call it
        L1) or a language added (the language rule judges less). Adding a VIP, removing a routine
        category or removing a language only ever raises a class.
        """
        return self.vips_removed > 0 or bool(self.routine_added) or bool(self.languages_added)


def lists_change(before: TriageSettings, after: TriageSettings) -> ListsChange:
    """How ``after`` differs from ``before``."""
    return ListsChange(
        vips_added=len(after.vip_senders - before.vip_senders),
        vips_removed=len(before.vip_senders - after.vip_senders),
        routine_added=tuple(sorted(after.routine_categories - before.routine_categories)),
        routine_removed=tuple(sorted(before.routine_categories - after.routine_categories)),
        languages_added=tuple(sorted(after.languages - before.languages)),
        languages_removed=tuple(sorted(before.languages - after.languages)),
    )


def lists_print(lists: TriageSettings) -> str:
    """The SHA-256 (hex) of the three lists in one fixed form: what a passkey signs and the audit keeps."""
    shape = {
        "languages": sorted(lists.languages),
        "routine": sorted(lists.routine_categories),
        "vip": sorted(lists.vip_senders),
    }
    text = json.dumps(shape, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


__all__ = [
    "AUTOMATED_RULES",
    "CATEGORIES",
    "CATEGORY_WORDS",
    "CLASSES",
    "CONFIDENCE_FLOOR",
    "KEYWORDS",
    "LIST_RULES",
    "MAX_LANGUAGES",
    "MAX_VIPS",
    "NOT_A_PERSON_RULES",
    "PUBLIC_MAIL_DOMAINS",
    "ROUTINE_CHOICES",
    "RULES_ONLY",
    "ListsChange",
    "ListsProblem",
    "MailClass",
    "MailFacts",
    "ModelOutcome",
    "ModelVerdict",
    "RuleHit",
    "RuleVerdict",
    "Triage",
    "TriageSettings",
    "alert_category",
    "clean_lists",
    "english_likely",
    "final_class",
    "from_a_person",
    "higher",
    "iban_ok",
    "lists_change",
    "lists_print",
    "lists_problem",
    "luhn_ok",
    "never_lower",
    "payment_number_in",
    "rule_verdict",
    "scanned_text",
]
