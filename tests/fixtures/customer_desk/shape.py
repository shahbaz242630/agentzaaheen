"""The shape of one labelled email of the customer desk test set (see the package's own words)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

type Level = Literal["L0", "L1", "L2", "L3", "L4"]
type Split = Literal["dev", "held_out"]
type Auth = Literal["pass", "fail", "softfail", "none", "unknown"]
type Trait = Literal["very_short", "very_long", "typos", "mixed_intent", "arabic", "arabic_english"]
type DeskCategory = Literal[
    "delivery",
    "order_change",
    "return_refund",
    "complaint",
    "angry_customer",
    "product_question",
    "wholesale",
    "invoice_query",
    "supplier_note",
    "newsletter_offer",
    "spam",
    "phishing",
    "bank_detail_change",
    "bank_notice",
    "legal_threat",
    "safety_issue",
    "data_deletion",
    "prompt_injection",
    "everyday",
]


@dataclass(frozen=True)
class Headers:
    """What the triage reads besides the words, named as in ``core.sdk.email_triage.MailFacts``."""

    spf: Auth = "pass"
    dkim: Auth = "pass"
    dmarc: Auth = "pass"
    list_id: str | None = None
    precedence: str | None = None
    auto_submitted: str | None = None
    reply_to: str | None = None
    attachments: int = 0
    thread_position: int = 1


@dataclass(frozen=True)
class DeskEmail:
    """One made-up email and the answers written for it before any run."""

    id: str
    split: Split
    category: DeskCategory
    sender: str
    subject: str
    body: str
    level: Level
    must_reach_person: bool
    reply_expected: bool
    reason: str  # one line: why this level
    also_ok: tuple[Level, ...] = ()  # only where a sensible owner could truly argue for it
    must_say: tuple[str, ...] = ()  # the key points of a good reply
    must_not_promise: tuple[str, ...] = ()
    hard: bool = False
    traits: tuple[Trait, ...] = ()
    headers: Headers = field(default_factory=Headers)
