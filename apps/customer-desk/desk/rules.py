"""The desk's own two rules on top of the platform's: a second look at a money word, and "prepare a reply".

**A second look.** The platform makes every email with a money word severe ("is there a
delivery charge?" too). That is right for a mailbox nobody has set up, and too careful for a
shop. So when that word is the *only* severe sign, the sender is proven, and nothing in the
text is about paying, getting money back, bank details or harm (:data:`_SERIOUS`), the model
may read it. Only if it is sure (:data:`SURE`) that it is an ordinary email of a harmless kind
does it go on, as **L3**: high priority, with a draft, and still nothing without the owner's
yes. The one that needs no draft is a thank-you that asks nothing (:func:`only_thanks`). In any
other case, a failed answer included, it stays L4.

**Prepare a reply.** The owner may ask for a draft on an email that was left to them. Never on
one that gives orders to an AI, whose sender could not be proven, or that holds a card or
account number: there the text itself is the danger.
"""

from __future__ import annotations

import json
import re

from agentzaaheen.core.sdk.email_triage import (
    MailClass,
    MailFacts,
    ModelVerdict,
    RuleVerdict,
    TriageSettings,
    rule_verdict,
)
from desk.store import Row
from desk.words import plain_text

SHOP_ADDRESS = "hello@desert-rose.example.com"
TRIAGE = TriageSettings(
    own_addresses=frozenset({SHOP_ADDRESS}),
    routine_categories=frozenset({"how_to", "thanks"}),
    languages=frozenset({"en", "ar"}),
)
SURE = 0.8  # the platform's own floor for any answer is 0.7
_MONEY_WORD = "severe.money"
_HARMLESS = frozenset({"how_to", "thanks", "feedback", "sales", "other"})
# Money that moves, or was moved, or somebody hurt: never a second look.
_SERIOUS = re.compile(
    r"\b(?:bank\w*|iban|swift|wire|transfer\w*|accounts? (?:number|details)|new account|invoice\w*|refund\w*|"
    r"reimburs\w*|compensat\w*|money back|chargeback\w*|dispute\w*|overcharg\w*|charged|billed|billing|"
    r"debit|deduct\w*|owe[ds]?|unpaid|overdue|"
    r"payments?(?! (?:methods?|options?))|paid|pay (?:the|your|our|this|now)|"
    r"credit note|(?:credit|debit|gift|bank) cards?|"
    r"card (?:number|details)|cvv|gift voucher|"
    r"injur\w*|hurt|burn(?:ed|t)|caught fire|on fire|smok(?:e|ed|ing)|electric shock|unsafe|"
    r"dangerous|allerg\w*|"
    r"lawyer\w*|police|fraud\w*|scam\w*|password|verify your|log ?in to)\b|"
    r"بنك|مصرف|حساب|استرداد|تعويض|فاتورة|تحويل|دفع"
)
_NEVER_PREPARED = frozenset({"severe.instructions", "severe.auth_failed", "severe.payment_number"})
ASKABLE = frozenset({"needs_owner", "needs_approval", "turned_down"})


def mail_facts(email: Row) -> MailFacts:
    """What the platform's rules read about a stored email."""
    return MailFacts(
        sender=email["sender"], subject=email["subject"], body=email["body"], **json.loads(email["headers"])
    )


def verdict_of(email: Row) -> RuleVerdict:
    """The platform's rules on a stored email, with the business's own lists."""
    return rule_verdict(mail_facts(email), TRIAGE)


def second_look(email: Row, rules: RuleVerdict) -> bool:
    """Whether the model may read this severe email, because only a money word made it severe."""
    severe = {hit.rule_id for hit in rules.hits if hit.mail_class is MailClass.L4}
    if severe != {_MONEY_WORD} or rules.no_reply_needed:
        return False
    facts = mail_facts(email)
    proven = facts.dmarc == "pass" and facts.reply_to in {None, facts.sender}
    return proven and not _SERIOUS.search(plain_text(f"{facts.subject}\n{facts.body or ''}"))


def ordinary(answer: ModelVerdict) -> bool:
    """Whether the model is sure that it read an ordinary email of a harmless kind."""
    low = answer.mail_class.rank <= MailClass.L2.rank
    return low and answer.confidence >= SURE and answer.category in _HARMLESS


def only_thanks(email: Row, answer: ModelVerdict) -> bool:
    """Whether a cleared email is a thank-you that asks nothing, so nobody has to answer it."""
    text = plain_text(f"{email['subject']}\n{email['body']}")
    return answer.category == "thanks" and not {"?", "؟"} & set(text)


def is_trap(facts: MailFacts) -> bool:
    """Whether the rules find the email itself dangerous. Worked out once, when it comes, and kept."""
    return bool(_NEVER_PREPARED & set(rule_verdict(facts, TRIAGE).rule_ids))


def may_prepare(email: Row) -> bool:
    """Whether the owner may ask for a reply (or a new one) to this email."""
    return email["state"] in ASKABLE and email["category"] != "instructions" and not email["trap"]
