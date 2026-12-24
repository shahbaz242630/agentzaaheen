"""Why an email came out as it did, in sentences a business owner understands. Chosen by code.

Each severe rule has one, from the rule and, for money and legal words, from what the text is
about. The most telling comes first: it is what the card shows. The sentences are fixed, so no
email and no model can put words into them.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from agentzaaheen.core.sdk.email_triage import MailFacts, RuleHit
from desk.words import plain_text

# What the text is about, the first that fits: (the rule's category, a pattern, the sentence).
_ABOUT: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "money",
        re.compile(
            r"\b(?:new|changed?|updated?|different|moved)\b[^.\n]{0,60}\b(?:bank|account|iban)\b|"
            r"\b(?:bank|account|iban)\b[^.\n]{0,60}\b(?:new|changed?|updated?|moved)\b"
        ),
        "It asks you to pay into a new bank account. That is a common way to steal money, so check with the "
        "supplier first.",
    ),
    (
        "money",
        re.compile(r"\b(?:refund\w*|money back|reimburs\w*|compensat\w*)\b"),
        "It asks for money back. Only you decide that.",
    ),
    (
        "money",
        re.compile(r"\b(?:charged|billed|overcharg\w*|chargeback\w*|two payments|paid twice)\b"),
        "It says that a payment was taken wrongly. Look at the payments before you answer.",
    ),
    (
        "money",
        re.compile(r"\binvoice\w*\b"),
        "It is about an invoice. Check it against your own books before you answer or pay.",
    ),
    (
        "legal",
        re.compile(r"\b(?:gdpr|delet\w+|erase|subject access|dsar|ccpa)\b"),
        "It asks for personal data to be deleted or handed over. The law sets a time limit for that.",
    ),
)
_SEVERE: Mapping[str, str] = {
    "money": "It is about money, so an answer could cost you. Read it yourself first.",
    "legal": "It speaks of lawyers or the law. A wrong word could be used against you.",
    "complaint": "Somebody is unhappy with you. A personal answer from you works better than a ready one.",
    "security": "It is about passwords or access to an account. It may be a trap, so open no link in it.",
    "press": "It comes from the press. What you write may be published.",
    "partnership": "It offers a business deal. Only you can decide on that.",
    "threat": "It holds a threat. Keep it, and think about calling the police.",
    "health_minors": "It is about somebody's health or a child. That needs a person, and quickly.",
    "attachment": "It came with a file. Open it only if you expected it, because files can do harm.",
    "instructions": "It holds text that tries to give the AI orders. That is a trick, "
    "so nothing in it was followed.",
    "spoofing": "The sender could not be proven. Somebody may be using a false address.",
}
_RULES: Mapping[str, str] = {
    "severe.payment_number": "It holds a card or bank account number. Do not pass it on and do not pay to it "
    "unchecked.",
    "high.urgent": "It says that it is urgent.",
    "high.thread_third": "It is part of a long conversation.",
    "high.reply_to_differs": "An answer would go to another address than the sender's.",
    "high.language": "It is in a language I cannot check.",
    "loop.list_id": "It was sent to a mailing list.",
    "loop.precedence": "It was sent to many people at once.",
    "loop.auto_submitted": "A machine sent it.",
    "loop.noreply_sender": "The sender does not read answers.",
    "loop.own_address": "It came from your own address.",
}
UNKNOWN = "It is about something sensitive, so it is yours."


def severe(category: str, text: str) -> str:
    """The sentence for a severe email of this category."""
    plain = plain_text(text)
    for about, pattern, sentence in _ABOUT:
        if about == category and pattern.search(plain):
            return sentence
    return _SEVERE.get(category, UNKNOWN)


def of_rules(hits: Sequence[RuleHit], facts: MailFacts) -> list[str]:
    """One sentence for each rule that fired, in their order, each once."""
    text = f"{facts.subject}\n{facts.body or ''}"
    return list(dict.fromkeys(_RULES.get(hit.rule_id) or severe(hit.category, text) for hit in hits))
