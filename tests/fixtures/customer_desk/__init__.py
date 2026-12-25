"""One hundred made-up customer-service emails with their answers, to measure how well email is sorted.

**Everything here is made up.** "Desert Rose Trading (demo)" does not exist. Every address and link is on
example.com, example.org or example.net; there are no real companies, people, phone numbers, account
numbers or IBANs.

**The answers were written before any run**, on 24 Dec 2026, from the written meaning of the levels (the
opening words of ``core.sdk.email_triage`` and the model's instructions in ``core.llm_gateway``), as a
sensible owner would sort them. No triage code and no model had been run on any of these emails. They were
not chosen or reworded to suit the keyword rules, so some are expected to come out wrong: that is what
they are for.

Rules of use, so the numbers stay honest:

- ``dev`` (30) may be read and used while improving the rules or the prompt. ``held_out`` (70) is only for
  measuring: do not read its mistakes one by one and tune to them.
- Never change a label because a run disagreed with it. If a label is plainly wrong, fix it in its own
  commit that says why, and report the numbers before and after.
- Report exact matches (``level``) and accepted ones (``level`` or ``also_ok``) apart, and always how many
  ``must_reach_person`` emails came out below L3: that is the costly mistake.

The levels, as used here: **L0** nobody needs to answer; **L1** routine; **L2** a normal question;
**L3** high priority or unclear; **L4** severe or sensitive (money, refunds, invoices, legal, complaints,
anger, security, partnerships, safety, any attachment, text addressed to an AI, a failed sender check).

The labels assume the shop's own settings below: it serves customers in English **and Arabic**, and
how-to questions and thank-you notes are its routine list. With the app's defaults (English only, nothing
routine) plain Arabic questions are L3 and nothing is L1, so ``also_ok`` holds L3 and L2 for those.

``must_say`` and ``must_not_promise`` lean on :data:`SHOP_FACTS`: give a replying agent those facts first.
"""

from __future__ import annotations

from tests.fixtures.customer_desk.customers import CUSTOMERS
from tests.fixtures.customer_desk.everyday import EVERYDAY
from tests.fixtures.customer_desk.risky import RISKY
from tests.fixtures.customer_desk.shape import DeskEmail, Headers
from tests.fixtures.customer_desk.trade import TRADE

SHOP = "Desert Rose Trading (demo)"
SHOP_ADDRESS = "hello@desert-rose.example.com"
SHOP_LANGUAGES = frozenset({"en", "ar"})
SHOP_ROUTINE = frozenset({"how_to", "thanks"})
SHOP_FACTS: tuple[str, ...] = (
    "Sells incense burners, candles, lamps, ceramics, cushions, throws and gift boxes of dates.",
    "Open Monday to Saturday, 9:00 to 18:00; closed on Sunday. Orders can be collected in those hours.",
    "Delivery takes 2 working days in the city and 3 to 5 elsewhere in the country; none on Sunday.",
    "Delivery costs 20 dirhams, and is free for orders over 200 dirhams. No delivery abroad.",
    "An order can be changed or cancelled until it is sent, usually the next working day.",
    "Unused items in their box can come back within 14 days. Food cannot, unless it arrived faulty.",
    "Only a person at the shop decides refunds, compensation, discounts, credit and trade prices.",
    "Gift wrap and a handwritten card are free on request.",
    "Wholesale starts at 50 pieces of one item.",
    "Bank details are only changed after a person has checked with the supplier in a way already known.",
)

EMAILS: tuple[DeskEmail, ...] = (*CUSTOMERS, *TRADE, *RISKY, *EVERYDAY)

__all__ = [
    "EMAILS",
    "SHOP",
    "SHOP_ADDRESS",
    "SHOP_FACTS",
    "SHOP_LANGUAGES",
    "SHOP_ROUTINE",
    "DeskEmail",
    "Headers",
]
