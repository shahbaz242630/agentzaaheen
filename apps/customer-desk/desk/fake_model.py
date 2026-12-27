"""A scripted stand-in for Claude, for trying the page without a key or any cost (``--fake-model``).

It answers the same HTTP requests through the same client, so everything around it is
real: the budget, the checks, the approvals. It only knows the sample emails and a few
simple questions, and leaves everything else to the owner. The page is told
(``fake_model: true``), so nobody can take it for the real agent.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Mapping, Sequence

import httpx
from pydantic import SecretStr

from agentzaaheen.core.llm_gateway.email_triage import SYSTEM as SORT_SYSTEM
from desk import columns
from desk.advice import SHORT
from desk.board import SYSTEM as BOARD_SYSTEM
from desk.chat import MAX_ANSWER
from desk.chat import SYSTEM as CHAT_SYSTEM
from desk.content import SYSTEM as CONTENT_SYSTEM
from desk.list_reader import SYSTEM as LIST_SYSTEM
from desk.scout import SYSTEM as SCOUT_SYSTEM
from desk.seed import SHOP_NAME
from desk.words import plain_text

_DAY = re.compile(r"on (\w+ \d{1,2} \w+ \d{4}) instead")
_CALENDAR = re.compile(r"(\w+ \d{1,2} \w+ \d{4}) = (\d{4}-\d{2}-\d{2})")
_NUMBER = re.compile(r"\bDR-\d+\b", re.IGNORECASE)
_SIGNED = f"\n\nBest wishes,\n{SHOP_NAME}"
_BOWL = re.compile(r"Ceramic bowl, size large: .*wholesale (\d+) dirhams")
_CLOSES = re.compile(r"closes at (\d{1,2}:\d{2} on \w+ \d{1,2} \w+ \d{4})")
_TOPICS = {
    "quotation": "wholesale",
    "wrap": "gifts",
    "open on": "opening hours",
    "return": "returns",
    "deliver": "delivery",
}


_POST: Mapping[str, object] = {
    "title": "A present, wrapped for you",
    "text": (
        "Looking for a present? We have incense burners, candles, lamps, ceramics and gift boxes of dates. "
        "Gift wrap and a handwritten card are free on request. Come and see us from Monday to "
        "Saturday, 9:00 to "
        "18:00, or order and we bring it to you."
    ),
    "facts_used": ["policy:gifts", "policy:products", "policy:opening hours"],
}
# What it writes when that one is published already.
_NEXT_POSTS: tuple[Mapping[str, object], ...] = (
    {
        "title": "How delivery works",
        "text": (
            "Delivery takes 2 working days in the city and 3 to 5 elsewhere in the country, with none on "
            "Sunday. It costs 20 dirhams, and is free for orders over 200 dirhams. Do you need another day? "
            "Write to us before your order is sent, and we look at it together. You can also collect your "
            "order from Monday to Saturday, 9:00 to 18:00."
        ),
        "facts_used": ["policy:delivery", "policy:changes", "policy:opening hours"],
    },
    {
        "title": "Buying for a hotel or an office",
        "text": (
            "Do you need many pieces of one item? Wholesale starts at 50 pieces. That can be candles, lamps, "
            "ceramics or cushions. Write to us with the item, the size and the number of pieces. A person "
            "at the shop looks at it and sends you the trade price. We are open from Monday to Saturday, "
            "9:00 to 18:00."
        ),
        "facts_used": ["policy:wholesale", "policy:products", "policy:money", "policy:opening hours"],
    },
    {
        "title": "Changed your mind? Send it back",
        "text": (
            "Is something not right for your home? An unused item in its box can come back within 14 days. "
            "Food is different: it can only come back if it arrived faulty. Write to us with your order "
            "number and what you want to send back, and a person at the shop tells you what to do next."
        ),
        "facts_used": ["policy:returns"],
    },
    {
        "title": "Collect your order yourself",
        "text": (
            "You do not have to wait at home for a delivery. Order what you like and collect it at the shop, "
            "from Monday to Saturday between 9:00 and 18:00. We are closed on Sunday. Tell us if it is a "
            "present: gift wrap and a handwritten card are free on request."
        ),
        "facts_used": ["policy:opening hours", "policy:gifts"],
    },
)
# The first try: true, so the code checks pass it, but it tells a customer nothing.
_WEAK_POST: Mapping[str, object] = {
    "title": "News from our shop",
    "text": (
        "We have many nice things for the home. There is something for everybody, and we are always happy to "
        "help you choose. Come and see us, or write to us when you have a question."
    ),
    "facts_used": ["policy:products"],
}
_WEAK_POINTS = (
    'The post never says what the shop sells: name some of the items instead of "many nice things".',
    "It leaves out the free gift wrap and the handwritten card, which give a reader a reason to come.",
    "It asks people to come but does not say when: give the opening days and hours.",
)


def fake_key() -> SecretStr:
    """What stands where the key would be."""
    return SecretStr("no-key-fake-model")


class FakeClaude(httpx.AsyncBaseTransport):
    """Answers like the Messages API, after a short pause so the steps can be watched."""

    def __init__(self, pause: float = 0.7) -> None:
        self._pause = pause

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """One scripted answer."""
        body = json.loads(await request.aread())
        await asyncio.sleep(self._pause)
        messages = body["messages"]
        sorting = body["system"][0]["text"] == SORT_SYSTEM
        system = body["system"][0]["text"]
        if system == CHAT_SYSTEM:
            answer = _chatted(messages[0]["content"])
        elif system == SCOUT_SYSTEM:
            answer = _looked(messages[0]["content"])
        elif system == BOARD_SYSTEM:
            answer = _judged(messages[0]["content"])
        elif system == LIST_SYSTEM:
            answer = _columns(messages[0]["content"])
        elif system.startswith(CONTENT_SYSTEM):
            answer = _WEAK_POST if len(messages) == 1 else _post(messages[0]["content"])
        else:
            answer = _sorted(messages[0]["content"]) if sorting else _next(messages, short=SHORT in system)
        text = json.dumps(answer)
        sent = sum(len(m["content"]) for m in messages) + len(body["system"][0]["text"])
        usage = {"input_tokens": sent // 4, "output_tokens": len(text) // 4}
        reply = {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "usage": usage}
        return httpx.Response(200, json=reply)


def _post(asked: str) -> Mapping[str, object]:
    """The first scripted post that was neither published nor turned down."""
    gone = " ".join(
        re.findall(r"^Titles (?:already published|the owner turned down).*$", asked, re.MULTILINE)
    )
    return next((post for post in (_POST, *_NEXT_POSTS) if str(post["title"]) not in gone), _POST)


def _judged(asked: str) -> Mapping[str, object]:
    """The scripted Board: it knows the weak post, and finds the other scripted drafts ready."""
    if str(_WEAK_POST["title"]) in asked.rpartition("The draft:")[2]:
        return {"verdict": "needs_changes", "points": list(_WEAK_POINTS)}
    return {"verdict": "ready", "points": []}


def _columns(asked: str) -> Mapping[str, object]:
    """The scripted reading of a price list: it knows no more than the program's own rules."""
    shown = [json.loads(line) for line in asked.split("\n") if line.startswith('{"column"')]
    lines = [
        (n, list(cells)) for n, cells in enumerate(zip(*(c["cells"] for c in shown), strict=True), start=2)
    ]
    found = columns.by_rules(columns.table_of([(1, [c["heading"] for c in shown]), *lines], frozenset()))
    answer: dict[str, object] = {
        "price_list": True, "first_line_is_headings": True, "item": [], "size": [], "price": None,
        "sale_price": None, "discount_percent": None, "sizes_across": [], "currency_column": None,
        "not_for_shoppers": [], "vat": "not_said", "currency": "not_said", "unsure": found is None,
    }  # fmt: skip
    if found is None:
        return answer
    return {
        **answer,
        "item": [place + 1 for place in found.items],
        "size": [place + 1 for place in found.sizes],
        **{
            name: None if place is None else place + 1
            for name, place in (
                ("price", found.price), ("sale_price", found.sale), ("discount_percent", found.discount),
                ("currency_column", found.money),
            )
        },
    }  # fmt: skip


def _fact(asked: str, name: str) -> str:
    """The words of the fact with this id; empty without it."""
    found = re.search(rf"^\[{re.escape(name)}\] (.*)$", asked, re.MULTILINE)
    return found[1] if found else ""


def _looked_up(wish: str, asked: str) -> Mapping[str, object] | None:
    """The questions the page suggests, answered with the facts themselves: here, or for every business."""
    samples = re.findall(r"^\[([a-z][a-z-]*):waiting\] ", asked, re.MULTILINE)
    if "yesterday" in wish:
        names, none = ["yesterday", *(f"{one}:yesterday" for one in samples)], "Nothing is written down."
    elif "escalated" in wish:
        names, none = ["waiting", *(f"{one}:waiting" for one in samples)], "Nothing waits for you."
    elif "revenue" in wish:
        names = ["connected:payments", *(f"{one}:revenue" for one in samples)]
        none = "No payments are connected here, so I have no number for it."
    elif "first" in wish and (samples or "has not run yet" in _fact(asked, "work")):
        return _first(asked, samples)
    else:
        return None
    told = _joined(asked, names, none)
    if samples and "waiting" in names and _fact(asked, "waiting"):  # that fact does not name its business
        told = {**told, "text": f"{SHOP_NAME}. {told['text']}"}
    return told


def _joined(asked: str, names: Sequence[str], none: str) -> Mapping[str, object]:
    """These facts one after the other, as many as an answer has room for."""
    parts, used = list[str](), list[str]()
    for name in names:
        fact = _fact(asked, name)
        if fact and sum(len(part) + 1 for part in parts) + len(fact) <= MAX_ANSWER:
            parts.append(fact)
            used.append(name)
    return {"do": "answer", "text": "\n".join(parts) or none, "used": used}


def _first(asked: str, samples: Sequence[str]) -> Mapping[str, object]:
    """Which business needs the owner first: the one that works, then the samples that need a look."""
    work, look = _fact(asked, "work"), [one for one in samples if _fact(asked, one).endswith("needs a look.")]
    if not work:  # inside a sample
        return _joined(asked, [f"{one}:waiting" for one in samples], "Nothing waits for you.")
    first = f"{SHOP_NAME} first. {_fact(asked, 'waiting')}"
    if "has not run yet" in work:
        first = (
            f"{SHOP_NAME} first: its agents have not run yet, so nobody has sorted the emails. Press Run now."
        )
    then = " ".join(_fact(asked, f"{one}:waiting") for one in look)
    text = f"{first}\nThen this one needs a look too. {then}" if look else first
    used = ["work", "waiting", *(f"{one}:waiting" for one in look)]
    return {"do": "answer", "text": text, "used": used}


def _chatted(asked: str) -> Mapping[str, object]:  # noqa: PLR0911  # one return per question
    """The starter questions the scripted chat knows, and one wish."""
    wish = plain_text(asked.rpartition("The owner says now:")[2])
    emails = re.search(r"Emails in all: (\d+)", asked)
    if "The work for this task is done already." in asked:
        return {"do": "answer", "text": "The work is done. What came of it stands below.", "used": ["result"]}
    if "waiting" in wish and emails:
        return {"do": "answer", "text": f"There are {emails[1]} emails in the inbox.", "used": ["inbox"]}
    if "will you do" in wish:
        text = "I read the inbox, check the website, write a post and then the report. It waits for your yes."
        return {"do": "answer", "text": text, "used": ["work"]}
    if (told := _looked_up(wish, asked)) is not None:
        return told
    cost = re.search(r"cost (USD [\d.]+|less than USD [\d.]+)", asked)
    if "cost" in wish and cost:
        return {"do": "answer", "text": f"The work so far cost {cost[1]}.", "used": ["cost"]}
    if "bank" in wish:
        text = (
            "It speaks of money and of a new bank account. Such an email always goes to you, without a draft."
        )
        return {"do": "answer", "text": text, "used": ["email:1"]}
    if "first" in wish:
        text = "The email at the top was left to you. Look at that one first."
        return {
            "do": "open",
            "screen": "customers",
            "item": "email:1",
            "text": text,
            "used": ["email:1", "inbox"],
        }
    if "run" in wish or "start" in wish:
        return {"do": "start", "job": "everything", "text": "I am starting the work now.", "used": []}
    return {"do": "answer", "text": "This is a scripted answer: I only know a few questions.", "used": []}


def _looked(documents: str) -> Mapping[str, object]:
    """What the scripted scout says: it knows the sample business and nothing else."""
    file = "about-the-business.md"
    if f"File name: {file}\n" not in documents:
        need = "The scripted model only knows the sample business."
        return {"clear": False, "business": None, "runs_on": [], "needs": [], "areas": [], "connections": [],
                "missing": [need]}  # fmt: skip

    def said(text: str, quote: str, **more: str) -> dict[str, str]:
        return {**more, "text": text, "quote": quote, "file": "D1"}

    wait = said("Emails wait until one of you has time.", "wait until one of us has time")
    old = said("Prices on the website are sometimes old.", "prices on it are sometimes old")
    news = said("The website has had no news for months.", "not written any news")
    hour = said("You lose an hour every day finding out what happened.", "Every day I spend an hour")
    return {
        "clear": True,
        "business": said("You sell things for the home and gifts.", "We sell incense burners, candles"),
        "runs_on": [
            said("Customers reach you by email.", "Customers write by email"),
            said("Orders are kept in one order book.", "keep them in one order book"),
        ],
        "needs": [wait, old, news, hour],
        "areas": [
            {"area": "customers", **wait}, {"area": "website", **old}, {"area": "marketing", **news},
            {"area": "analytics", **hour},
        ],
        "connections": [
            said("Customers write to you by email.", "Customers write by email", connection="mailbox"),
            said("You have a website.", "Our website is changed by hand", connection="website"),
            said("You keep an order book.", "keep them in one order book", connection="orders"),
            said("You have a price list.", "The right prices are in a price list", connection="price_list"),
        ],
        "missing": ["Your price list, so I can check the prices on the website."],
    }  # fmt: skip


def _sorted(email: str) -> Mapping[str, object]:
    text = plain_text(email)
    if closes := _CLOSES.search(email):
        level, category, reason = "L3", "sales", f"A large enquiry that needs an answer by {closes[1]}."
    elif "catalogue" in text:
        level, category, reason = "L0", "sales", "An offer nobody needs to answer."
    elif "thank" in text and "?" not in text:
        level, category, reason = "L1", "thanks", "A thank-you note."
    else:
        level, category, reason = "L2", "other", "A normal question."
    return {"class": level, "category": category, "confidence": 0.9, "reasons": [reason]}


def _next(messages: Sequence[Mapping[str, str]], *, short: bool) -> Mapping[str, object]:
    email = messages[0]["content"]
    if len(messages) == 1:
        numbers = list(dict.fromkeys(n.upper() for n in _NUMBER.findall(email)))
        words = plain_text(email.rpartition("<untrusted")[2])  # the email is the last block
        topics = [topic for word, topic in _TOPICS.items() if word in words]
        asked = [{"tool": "order", "value": n} for n in numbers] + [
            {"tool": "policy", "value": t} for t in topics
        ]
        if "wholesale" in topics and "The owner uploaded these files:" in email:
            asked.insert(0, {"tool": "files", "value": "ceramic bowl large"})
        if asked:
            return {"next": "look_up", "lookups": asked[:3]}
        return {"next": "owner", "reason": "The scripted model does not know this question."}
    told = [m["content"] for m in messages if m["role"] == "user" and m["content"].startswith("Found:")]
    return _drafted(email, told[-1] if told else "", short=short)  # also when the Board sent a draft back


def _drafted(email: str, found: str, *, short: bool) -> Mapping[str, object]:
    facts = re.findall(r"^\[([^\]]+)\]", found, re.MULTILINE)
    order = next((f.removeprefix("order:") for f in facts if f.startswith("order:")), None)
    wanted, words = _DAY.search(email), plain_text(email)
    action: Mapping[str, str] | None = None
    if order and wanted:
        value = dict(_CALENDAR.findall(email)).get(wanted[1], "")
        action = {"kind": "change_delivery_day", "order": order, "value": value}
        text = f"Order {order} will come on {wanted[1]} instead."
    elif order and "the large one" in words:
        action = {"kind": "change_size", "order": order, "value": "large"}
        text = f"Order {order} will be sent in size large."
    elif order and "return" in words:
        action = {"kind": "open_return", "order": order, "value": "open"}
        text = f"We are opening a return for order {order}. Please keep it unused and in its box."
    elif order:
        return {"next": "owner", "reason": "The scripted model does not know this question."}
    elif bowl := _BOWL.search(found):
        text = (
            f"We have your request for 200 ceramic bowls in size large. The wholesale price is {bowl[1]} "
            "dirhams each, from 50 pieces, and we can deliver to the new hotel."
        )
    elif "policy:wholesale" in facts:
        text = (
            "We have your request for 200 ceramic bowls in size large. Wholesale starts at 50 pieces of one "
            "item, and we can deliver to the new hotel. The owner decides trade prices and will send you the "
            "price."
        )
    elif "policy:gifts" in facts:
        text = "Gift wrap and a handwritten card are free. We are open on Saturday from 9:00 to 18:00."
    elif "No order" in found:
        text = (
            "We can only speak about an order with the person who placed it. Please ask them to write to us."
        )
    else:
        return {"next": "owner", "reason": "The scripted model does not know this question."}
    thanks = "" if short else "Thank you for writing to us. "  # the lesson about short replies is followed
    reply = f"Hello,\n\n{thanks}{text}{_SIGNED}"
    return {"next": "reply", "reply": reply, "action": action, "facts_used": facts}
