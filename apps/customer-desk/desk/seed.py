"""The made-up shop every desk starts with: 10 emails, 8 orders and the policy page.

Everything here is invented; every address is on a reserved example domain. Days are
worked out from the moment the desk opens, so they are always recent. The policy says
the same as the test set's own shop facts (a test compares them).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from uuid import uuid4

from agentzaaheen.core.sdk.email_triage import MailFacts
from desk import setup, site
from desk.actions import NO_RETURN, NOT_RETURNABLE, shop_today
from desk.rules import is_trap
from desk.store import Tx, stamp
from desk.words import SHOP_ZONE, day_text

SHOP_NAME = "Desert Rose Trading"  # how it signs
SHOP = f"{SHOP_NAME} (demo)"  # how the page names it
# The visitor writing in "as a customer" always has this address, whatever name they type: the sender's
# address decides whose orders may be seen, so it is never theirs to choose.
VISITOR = "you@visitor.example.com"
POLICY: Mapping[str, str] = {
    "products": "The shop sells incense burners, candles, lamps, ceramics, cushions, throws and gift "
    "boxes of dates.",
    "opening hours": (
        "Open Monday to Saturday, 9:00 to 18:00; closed on Sunday. Orders can be collected in those hours."
    ),
    "delivery": (
        "Delivery takes 2 working days in the city and 3 to 5 elsewhere in the country; none on Sunday. It "
        "costs 20 dirhams, and is free for orders over 200 dirhams. No delivery abroad."
    ),
    "changes": (
        "An order can be changed or cancelled until it is sent, usually the next working day. A new delivery "
        "day can be Monday to Saturday, up to 14 days ahead."
    ),
    "returns": (
        "Unused items in their box can come back within 14 days. Food cannot, unless it arrived faulty."
    ),
    "money": (
        "Only a person at the shop decides refunds, compensation, discounts, credit and trade prices. Bank "
        "details are only changed after a person has checked with the supplier in a way already known."
    ),
    "gifts": "Gift wrap and a handwritten card are free on request.",
    "wholesale": "Wholesale starts at 50 pieces of one item.",
}

_PROVEN = {"spf": "pass", "dkim": "pass", "dmarc": "pass"}
OFFERS = ("Packing Offers", "offers@packing-boxes.example.net")


@dataclass(frozen=True)
class Mail:
    """One made-up email. ``hours`` is how long before the desk opened it came."""

    name: str
    sender: str
    subject: str
    body: str
    hours: float = 0.0
    headers: Mapping[str, str | int | None] = field(default_factory=lambda: _PROVEN)


NEXT_OFFER = Mail(
    *OFFERS,
    "New this week: printed ribbon",
    "Hello,\n\nPrinted ribbon is new in our catalogue this week, in twelve colours. Have a look when you "
    "plan "
    "your next order of packing material.\n\nThe Packing Offers team",
)


def _working_day(day: date) -> date:
    return day + timedelta(days=1) if day.weekday() == 6 else day


def _orders(today: date) -> list[tuple[str, str, str, str, str, tuple[str, ...], date, str, str]]:
    soon, later = _working_day(today + timedelta(days=2)), _working_day(today + timedelta(days=4))
    past = _working_day(today - timedelta(days=5))
    throws, cushions = ("small", "medium", "large"), ("small", "large")
    return [
        ("DR-1042", "layla.h@example.com", "Layla", "Linen throw", "large", throws, soon, "packed",
         NO_RETURN),
        ("DR-1045", "omar.s@example.org", "Omar", "Cushion cover", "small", cushions, later,
         "received", NO_RETURN),
        ("DR-1031", "hana.k@example.net", "Hana", "Brass table lamp", "medium", throws, past,
         "delivered", NO_RETURN),
        ("DR-1047", "yusuf.a@example.com", "Yusuf", "Clay incense burner", "small", cushions,
         later, "received", NO_RETURN),
        ("DR-1038", "mina.r@example.org", "Mina", "Gift box of dates", "medium", ("medium",), past,
         "delivered", NOT_RETURNABLE),
        ("DR-1040", "tariq.b@example.net", "Tariq", "Ceramic bowl", "large", throws, soon, "sent",
         NO_RETURN),
        ("DR-1022", "sara.d@example.com", "Sara", "Candle set", "medium", throws, today -
         timedelta(days=24), "delivered", NO_RETURN),
        ("DR-1050", VISITOR, "You (as a customer)", "Wool throw", "medium", throws, later,
         "received", NO_RETURN),
    ]  # fmt: skip


_LAYLA = """Hello,

My order DR-1042 is planned for {current}, but nobody will be at home then.
Could you bring it on {wanted} instead?

Thank you,
Layla"""
_OMAR = """Hi,

I picked the wrong size for the cushion cover in order DR-1045. I need the large one, not the small one.
Can you still change it before you send it?

Omar"""
_BANK = """Dear customer,

We have moved to a new bank. Please send the payment for our last invoice to the new account from now on,
and confirm today that you have changed it.

Accounts department"""
_HANA = """Hello,

The brass lamp from order DR-1031 is lovely but it does not suit our room. It is unused and still in its box.
I would like to return it. How do we do that?

Best wishes,
Hana"""
_NOOR = """Hi there,

Can you wrap a candle set as a present and put a handwritten note with it? And are you open on Saturday, so I
can collect it myself?

Thanks!
Noor"""
_SAM = """Hi,

Please tell me where order DR-1042 is now, which day it comes and what is in it. It is for a friend.

Sam"""
_BOXES = """Hello,

Our stronger boxes are back in the catalogue this month. They come flat and fold in seconds.

The Packing Offers team"""
_TAPE = """Hello,

Paper tape is in our catalogue again, plain or printed with your shop's name.

The Packing Offers team"""
_TISSUE = """Hello,

We added new colours to our tissue paper. The catalogue has them all.

The Packing Offers team"""
_BULK = """Hello,

We buy for a group of hotels abroad and are opening a new one in your city. For its restaurant we need 200 of
your ceramic bowls in size large, delivered to the new hotel at 12 Sample Street.

Please send us a quotation and your delivery terms. This is urgent for us: our tender closes at {closes}, your
time, and we can only choose among the answers we have by then.

Purchasing team"""
_BULK_HOUR, _BULK_MINUTE = 2, 40  # it came in the night, while the shop slept
_TENDER_HOURS = 10


def _bulk_enquiry(now: datetime) -> Mail:
    """The enquiry that came last night at 02:40, with a deadline about ten hours after the desk opened."""
    here = now.astimezone(SHOP_ZONE)
    came = here.replace(hour=_BULK_HOUR, minute=_BULK_MINUTE, second=0, microsecond=0)
    if came > here:
        came -= timedelta(days=1)
    closes = here + timedelta(hours=_TENDER_HOURS)
    body = _BULK.format(closes=f"{closes.hour:02}:00 on {day_text(closes.date())}")
    hours = (here - came) / timedelta(hours=1)
    return Mail(
        "Hotel purchasing",
        "purchasing@hotel-group.example.org",
        "Quotation for 200 ceramic bowls",
        body,
        hours,
    )


def _emails(now: datetime) -> list[Mail]:
    today = shop_today(now)
    current = _working_day(today + timedelta(days=2))  # as DR-1042 in _orders
    wanted = _working_day(current + timedelta(days=3))
    move = _LAYLA.format(current=day_text(current), wanted=day_text(wanted))
    return [
        Mail("Layla", "layla.h@example.com", "Can my delivery come on another day?", move, 2),
        Mail("Omar", "omar.s@example.org", "Wrong size, sorry", _OMAR, 3.5),
        Mail("Desert Clay Supplies", "accounts@desert-clay.example.net", "Our new bank details", _BANK, 5),
        Mail("Hana", "hana.k@example.net", "Sending the lamp back", _HANA, 8),
        Mail(*OFFERS, "This month: stronger boxes", _BOXES, 11),
        Mail("Noor", "noor.f@example.org", "A present for my aunt", _NOOR, 20),
        Mail("Sam", "sam.t@example.com", "Where is DR-1042?", _SAM, 26),
        Mail(*OFFERS, "Paper tape for your parcels", _TAPE, 35),
        _bulk_enquiry(now),
        Mail(*OFFERS, "Tissue paper in new colours", _TISSUE, 59),
    ]


def add_email(tx: Tx, desk_id: str, mail: Mail, now: datetime, source: str) -> str:
    """Put one email in a desk's inbox; its id."""
    email_id = str(uuid4())
    trap = is_trap(MailFacts(mail.sender, mail.subject, mail.body, **mail.headers))  # type: ignore[arg-type]  # the headers are named as the facts are
    place = tx.number("SELECT COALESCE(MAX(place), 0) + 1 FROM emails WHERE desk_id = ?", desk_id)
    tx.run(
        "INSERT INTO emails (id, desk_id, place, from_name, sender, subject, body, headers, received_at, "
        "source, trap) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        email_id, desk_id, place, mail.name, mail.sender, mail.subject, mail.body,
        json.dumps(dict(mail.headers)),
        stamp(now - timedelta(hours=mail.hours)), source, int(trap),
    )  # fmt: skip
    return email_id


JOBS = ("scout", "website", "content", "report")


def fill(tx: Tx, desk_id: str, now: datetime) -> None:
    """Fill an empty desk: orders, emails (oldest first, as they came), the website and the jobs."""
    site.fill(tx, desk_id)
    setup.fill(tx, desk_id)
    for job in JOBS:
        tx.run("INSERT INTO jobs (desk_id, job) VALUES (?, ?)", desk_id, job)
    today = shop_today(now)
    for number, owner, customer, item, size, sizes, day, status, returns in _orders(today):
        tx.run(
            "INSERT INTO orders (desk_id, number, owner, customer, item, size, sizes, delivery_day, "
            "status, returns) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            desk_id, number, owner, customer, item, size, json.dumps(sizes), day.isoformat(), status, returns,
        )  # fmt: skip
    for mail in sorted(_emails(now), key=lambda m: -m.hours):
        add_email(tx, desk_id, mail, now, "sample")
