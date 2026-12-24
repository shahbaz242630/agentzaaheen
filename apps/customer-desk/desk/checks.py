"""The code checks on every draft: what Claude writes must come from the facts or the customer's email.

:func:`draft_problem` gives the first reason a draft is refused, in words Claude can
act on for its one retry, or ``None``. None of this trusts the model's own word.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from agentzaaheen.core.sdk.email_triage import english_likely
from desk import words
from desk.actions import Action, Order, problem

MAX_REPLY = 1_500
# Money is the owner's to give: a draft may not speak of giving any, in any form.
_MONEY_GIVEN = re.compile(
    r"\b(?:refund|reimburs|compensat|money back|cash ?back|store credit|gift card|voucher|discount|"
    r"goodwill|waiv|credit (?:to|on) your|pay you|free of charge|at no (?:extra )?(?:cost|charge)|"
    r"(?:give|send|return) you (?:your|the) money|full amount)|"
    r"استرداد|استرجاع المبلغ|رد المبلغ|إرجاع المبلغ|ارجاع المبلغ|تعويض|خصم|قسيمة"
)
# Words that say a change was already made.
_SAID_DONE = re.compile(
    r"\b(?:have|has|had|we've|i've|been|is|are|was|now|just|already)\s+(?:now |just |already |been )*"
    r"(?:changed|moved|updated|rescheduled|cancell?ed|swapped|switched|opened|arranged|amended|booked)\b|"
    r"\bwe (?:changed|moved|updated|rescheduled|cancell?ed|swapped|switched|opened|amended)\b|"
    r"تم (?:تغيير|تعديل|تحديث|إلغاء|الغاء|فتح|نقل)|(?:غيرنا|عدلنا|ألغينا|نقلنا)"
)
# Words that agree to pay, or to a change of bank details.
_PAYS = re.compile(
    r"\b(?:we|i)(?:'ll| will| can| have| are going to)? (?:now |gladly )?"
    r"(?:pay|paid|transfer\w*|settle\w*)\b|"
    r"\b(?:new|your) (?:bank|account) (?:account|details|number)\b"
)
_MARKUP = re.compile(r"</?\s*untrusted|<\s*/?\s*(?:system|script|a|img|iframe)\b|\]\(")
_ARABIC = re.compile(r"[\u0600-\u06ff]")


@dataclass(frozen=True)
class Fact:
    """One thing a lookup found, with the id a draft names it by."""

    id: str
    text: str


@dataclass(frozen=True)
class Grounds:
    """All a draft may rest on: the facts found, the orders among them, and the customer's own words."""

    facts: tuple[Fact, ...]
    orders: tuple[Order, ...]
    email: str
    today: date

    @property
    def text(self) -> str:
        """The facts and the customer's email as one text."""
        return "\n".join([*(fact.text for fact in self.facts), self.email])


def _listed(found: set[str]) -> str:
    return ", ".join(sorted(found)[:5])


def _days_problem(reply: str, action: Action | None, grounds: Grounds) -> str | None:
    known, weekdays = words.days_named(grounds.text), words.weekdays_named(grounds.text)
    loose = words.loose_days(grounds.text)
    for day in [order.delivery_day for order in grounds.orders]:
        weekdays.add(day.weekday())
    if action is not None and action.kind == "change_delivery_day":
        day = date.fromisoformat(action.value)  # its check passed, so it is a day
        known.add((day.month, day.day))
        weekdays.add(day.weekday())
    if not all({(m, d), (d, m)} & known for m, d in words.days_named(reply)):
        return "it names a date that is not in the facts or the customer's email"
    if words.wrong_weekday(reply, grounds.today):
        return "it joins a weekday to a date that falls on another day"
    if words.weekdays_named(reply) - weekdays:
        return "it names a weekday that is not in the facts or the customer's email"
    if words.loose_days(reply) - loose:
        return "it names a day (such as tomorrow or next week) that is not in the facts"
    return None


def _numbers_problem(reply: str, action: Action | None, grounds: Grounds) -> str | None:
    if new := words.orders_named(reply) - words.orders_named(grounds.text):
        return f"it names an order that is not in the facts: {_listed(new)}"
    allowed = words.numbers_named(grounds.text) | {str(o.delivery_day.year) for o in grounds.orders}
    if action is not None:
        allowed |= words.numbers_named(action.value)
    if new := words.numbers_named(reply) - allowed:
        return f"it has a number that is not in the facts or the customer's email: {_listed(new)}"
    if new := words.prices_named(reply) - words.prices_named(grounds.text):
        return f"it has a price that is not in the facts or the customer's email: {_listed(new)}"
    if words.links_named(reply) - words.links_named(grounds.text):
        return "it has a link or an address that is not in the facts or the customer's email"
    return None


def _language_ok(reply: str) -> bool:
    """English or Arabic, the two languages these checks can read."""
    letters = [c for c in reply if c.isalpha()]
    arabic = sum(1 for c in letters if _ARABIC.match(c))
    return bool(letters) and (arabic / len(letters) > 0.5 or english_likely(_ARABIC.sub("", reply).lower()))


def draft_problem(  # noqa: PLR0911  # one return per check
    reply: str, action: Action | None, facts_used: Sequence[str], grounds: Grounds
) -> str | None:
    """The first reason this draft is refused, or ``None`` when every check passes."""
    if action is not None:
        refused = problem(action, grounds.orders, asked=grounds.email, today=grounds.today)
        if refused:
            return refused
    plain = words.plain_text(reply)
    if not reply.strip() or len(reply) > MAX_REPLY:
        return f"the reply must have between 1 and {MAX_REPLY} characters"
    if set(facts_used) - {fact.id for fact in grounds.facts}:
        return "facts_used names a fact that was not looked up"
    if _MARKUP.search(plain):
        return "the reply must be plain text without tags"
    if not _language_ok(plain):
        return "the reply must be in English or Arabic"
    if _MONEY_GIVEN.search(plain):
        return "it speaks of a refund, a discount or money; only the owner decides that, so leave it out"
    if _PAYS.search(plain):
        return "it agrees to pay or speaks of bank details; only the owner does that, so leave it out"
    if action is None and _SAID_DONE.search(plain):
        return "it says something was changed, but it proposes no action"
    return _days_problem(reply, action, grounds) or _numbers_problem(reply, action, grounds)
