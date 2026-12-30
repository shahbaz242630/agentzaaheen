"""The customer-data check before any cloud call (ADR-023, ADR-033): refuse, never trim.

A prompt for a cloud model is built from parts, each tagged with its data
class. Four nets, in order, and any one refuses the whole call:

1. **The tag.** One part tagged customer data refuses it. Records that hold
   customer references (subscriptions, payments, refunds) are tagged customer
   data the moment they become a part (:func:`part_from`), whatever the
   caller thinks; a finding keeps its own tag.
2. **Our own customers' names** (the Chairman's point, 25 Oct 2026: a name
   cannot be found by pattern). Agent Zaaheen never keeps the names: only a keyed
   fingerprint of each (see ``agentzaaheen.core.vault.NamePrinter``), and the
   prompt's words are fingerprinted the same way to compare. Names are matched
   as whole words, ignoring accents. A full name matches in any case. A one-word name
   ("Grace", "Mark") matches only when written like a name, with a capital
   (or in a script with no capitals, such as Arabic), so "a 7-day grace
   period" is not refused; "Grace periods..." at the start of a sentence
   still is, on the safe side. A well-known service's name (:data:`SERVICE_NAMES`) is no customer's
   one-word name. Without a name list, no cloud call may go.
3. **The second net:** things that look like a customer's details (an email,
   a phone number, a card number, a payment provider's customer or
   subscription ID), so a part tagged wrongly is still caught.
4. **Size:** a prompt too long to check is refused unread.

A name we have never stored can still get through; that person is not one
of our customers. The answer names only the kind of thing found, never the text.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from agentzaaheen.core.sdk import DataClass, Finding, Payment, Refund, Subscription

MAX_CHECKED_CHARS = 2_000_000  # far above any prompt we send; anything longer is refused unread
MIN_NAME_CHARS = 3  # shorter "names" ("Al", "Jo") would refuse ordinary words
MAX_NAME_WORDS = 6
# Services a business builds on, never a customer's one-word name. Their people write to us too, so "Supabase"
# had become a customer's name (30 Dec 2026) and every result naming the database was kept from the Board.
# Only names that are no person's (so not "Claude"), in lower case; a full name is still matched.
SERVICE_NAMES = frozenset({
    "airtable", "amazon", "anthropic", "apple", "asana", "atlassian", "aws", "azure", "bitbucket",
    "bitwarden", "brevo", "calendly", "canva", "clickhouse", "clickup", "cloudflare", "cloudinary",
    "contentful", "datadog", "digitalocean", "discord", "docker", "dropbox", "elevenlabs", "expo",
    "facebook", "fastly", "figma", "firebase", "framer", "gemini", "github", "gitlab", "gmail",
    "godaddy", "google", "grafana", "groq", "healthchecks", "heroku", "hetzner", "hotmail", "hubspot",
    "hubstaff", "huggingface", "instagram", "intercom", "jira", "kubernetes", "linkedin", "mailchimp",
    "mailgun", "meta", "microsoft", "mistral", "mixpanel", "mongodb", "namecheap", "neon", "netlify",
    "notion", "npm", "nvidia", "okta", "openai", "openrouter", "outlook", "ovh", "ovhcloud", "paddle",
    "paypal", "perplexity", "pinecone", "postgres", "posthog", "postman", "postmark", "pypi",
    "quickbooks", "railway", "redis", "replicate", "resend", "revenuecat", "salesforce", "sendgrid",
    "sentry", "shopify", "slack", "snowflake", "stripe", "supabase", "tavily", "telegram", "tiktok",
    "trello", "twilio", "twitter", "typeform", "upstash", "uptimerobot", "vercel", "webflow", "whatsapp",
    "wordpress", "xero", "youtube", "zapier", "zendesk", "zoho", "zoom",
})  # fmt: skip


class Found(StrEnum):
    """Why a prompt was refused. Safe to log: a kind, never the matched text."""

    TAGGED = "tagged_customer_data"
    NO_NAME_LIST = "no_name_list"
    KNOWN_NAME = "known_customer_name"  # a full name, two words or more
    KNOWN_SINGLE_NAME = "known_customer_single_name"  # a one-word name, written with a capital
    EMAIL = "email"
    PHONE = "phone"
    CARD = "card"
    CUSTOMER_ID = "customer_id"
    TOO_LONG = "too_long"


@dataclass(frozen=True)
class PromptPart:
    """One piece of a prompt and how sensitive it is."""

    text: str
    data_class: DataClass


def part_from(record: Subscription | Payment | Refund | Finding) -> PromptPart:
    """A record as a prompt part, tagged at the source: customer references make it customer data."""
    if isinstance(record, Finding):
        return PromptPart(f"{record.title}\n{record.body}", record.data_class)
    return PromptPart(record.model_dump_json(), DataClass.CUSTOMER_PII)


Printer = Callable[[str], bytes]  # plain text to its fingerprint (the vault's ``NamePrinter``)


class PrintKind(StrEnum):
    """What a stored fingerprint is of."""

    FULL = "full"  # a whole name of two words or more
    FIRST = "first"  # the first word of a whole name: only a hint to look further
    SINGLE = "single"  # a one-word name


@dataclass(frozen=True)
class NamePrint:
    """One stored fingerprint and what it is of."""

    kind: PrintKind
    print: bytes


def names_a_service(name: str) -> bool:
    """Whether ``name`` is just one well-known service's name (:data:`SERVICE_NAMES`), so no customer's."""
    words = _words(name)
    return len(words) == 1 and words[0] in SERVICE_NAMES


def prints_of(names: Iterable[str], printer: Printer) -> set[NamePrint]:
    """The fingerprints that stand for ``names``; the names themselves are not kept."""
    out: set[NamePrint] = set()
    for name in names:
        words = _words(name)
        if not words or len(words) > MAX_NAME_WORDS or len("".join(words)) < MIN_NAME_CHARS:
            continue
        if len(words) == 1:
            out.add(NamePrint(PrintKind.SINGLE, printer(words[0])))
        else:
            out.add(NamePrint(PrintKind.FULL, printer(" ".join(words))))
            out.add(NamePrint(PrintKind.FIRST, printer(words[0])))
    return out


class KnownNames:
    """Our own customers' names, as fingerprints only (case and accents ignored before printing)."""

    def __init__(self, prints: Iterable[NamePrint], printer: Printer) -> None:
        kept = set(prints)
        self._full = frozenset(p.print for p in kept if p.kind is PrintKind.FULL)
        self._first = frozenset(p.print for p in kept if p.kind is PrintKind.FIRST)
        self._single = frozenset(p.print for p in kept if p.kind is PrintKind.SINGLE)
        self._printer = printer

    @classmethod
    def of(cls, names: Iterable[str], printer: Printer) -> KnownNames:
        """The list for ``names`` (for tests and for making prints from a fresh read)."""
        return cls(prints_of(names, printer), printer)

    @classmethod
    def empty(cls) -> KnownNames:
        """A real answer that we hold no customers' names (not the same as no list at all)."""
        return cls((), lambda _text: b"")  # never asked: an empty list matches nothing

    def __len__(self) -> int:
        return len(self._full) + len(self._single)

    def without_own(self, name: str) -> KnownNames:
        """The list less one person's own name, for a reply to that person (ADR-045, Chairman 9 Dec 2026).

        Leaves out the print of ``name`` whole and the one-word print of each of its words, so a reply may
        greet them by their full name or any word of it (their first name alone). First-word hints stay:
        another customer who shares a word with them ("Sarah Jones" for "Sarah Example") is still found
        when written in full. ``name`` must come from code (the stored email), never from a model.
        """
        words = _words(name)[:MAX_NAME_WORDS]
        if not words:
            return self
        full = self._printer(" ".join(words)) if len(words) > 1 else None
        singles = {self._printer(word) for word in words}
        kept = [NamePrint(PrintKind.FULL, p) for p in self._full if p != full]
        kept += [NamePrint(PrintKind.FIRST, p) for p in self._first]
        kept += [NamePrint(PrintKind.SINGLE, p) for p in self._single if p not in singles]
        return KnownNames(kept, self._printer)

    def match_in(self, text: str) -> Found | None:
        """Which kind of our customers' names ``text`` holds, if any."""
        if not self._full and not self._single:
            return None
        tokens = _tokens(text)
        words = [word for word, _ in tokens]
        seen: dict[str, bytes] = {}  # each distinct word is printed once
        for i, (word, written_as_name) in enumerate(tokens):
            printed = seen.get(word)
            if printed is None:
                printed = seen[word] = self._printer(word)
            if printed in self._first and any(
                self._printer(" ".join(words[i : i + n])) in self._full
                for n in range(2, min(MAX_NAME_WORDS, len(words) - i) + 1)
            ):
                return Found.KNOWN_NAME
            if written_as_name and word not in SERVICE_NAMES and printed in self._single:
                return Found.KNOWN_SINGLE_NAME
        return None

    def found_in(self, text: str) -> bool:
        """True if ``text`` holds any of the names."""
        return self.match_in(text) is not None


def customer_data_in(parts: Sequence[PromptPart], names: KnownNames | None) -> Found | None:
    """What makes these parts unfit for a cloud model, or ``None`` if they may go."""
    if any(part.data_class is DataClass.CUSTOMER_PII for part in parts):
        return Found.TAGGED
    if sum(len(part.text) for part in parts) > MAX_CHECKED_CHARS:
        return Found.TOO_LONG
    if names is None:
        return Found.NO_NAME_LIST
    for part in parts:
        named = names.match_in(part.text)
        if named is not None:
            return named
    for part in parts:
        found = customer_details_in(part.text)
        if found is not None:
            return found
    return None


def customer_details_in(text: str) -> Found | None:
    """The second net alone: an email, customer ID, card or phone number in ``text`` (the leak check too)."""
    return _second_net(text)


# Bounded patterns, so a hostile 2 MB part cannot make the check slow.
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,8}\.[A-Za-z]{2,24}")
_PHONE = re.compile(r"(?<![\w+])(?:\+\d[\d ().-]{7,18}\d|0\d{2}[ -]?\d{3}[ -]?\d{4})(?!\w)")
_CARD = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)")
_CUSTOMER_ID = re.compile(
    # Paddle customer, subscription, payment, address and business IDs
    r"\b(?:ctm|sub|txn|add|biz)_[a-z0-9]{20,40}\b"
    r"|\bcus_[A-Za-z0-9]{8,32}\b"  # Stripe customer
    r"|\$RCAnonymousID:[0-9a-f]{16,40}"  # RevenueCat anonymous user
)
_LETTERS = re.compile(r"[^\W\d_]+")  # runs of letters in any script (Latin, Arabic, ...)


def _plain(text: str) -> str:
    """``text`` with accents removed ("Zoë" becomes "Zoe"), keeping its case."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def _words(text: str) -> tuple[str, ...]:
    """Lower-case words with accents removed, so "Zoë O'Brien" and "zoe o brien" match."""
    return tuple(_LETTERS.findall(_plain(text).casefold()))


def _tokens(text: str) -> list[tuple[str, bool]]:
    """Each word lower-cased, and whether it was written like a name (a capital, or a script without case)."""
    return [
        (word.casefold(), word[0].isupper() or word[0].lower() == word[0].upper())
        for word in _LETTERS.findall(_plain(text))
    ]


def _second_net(text: str) -> Found | None:
    if _EMAIL.search(text):
        return Found.EMAIL
    if _CUSTOMER_ID.search(text):
        return Found.CUSTOMER_ID
    if any(_luhn(match.group()) for match in _CARD.finditer(text)):
        return Found.CARD
    if _PHONE.search(text):
        return Found.PHONE
    return None


def _luhn(number: str) -> bool:
    """True for a digit run that passes the card-number checksum (most random numbers do not)."""
    digits = [int(c) for c in number if c.isdigit()]
    total = 0
    for i, digit in enumerate(reversed(digits)):
        doubled = digit * 2 if i % 2 else digit
        total += doubled - 9 if doubled > 9 else doubled  # the checksum's own rule
    return total % 10 == 0
