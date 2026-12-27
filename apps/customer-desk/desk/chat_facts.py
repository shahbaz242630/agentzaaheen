"""What the chat may know: this desk as it is now, looked up by code, each fact with an id.

Words that somebody outside wrote (emails, files, the website, a post) go inside the untrusted
fence; an email or a line that gives orders to an AI is named, but its words are left out.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import uuid4

from agentzaaheen.core.llm_gateway.email_triage import fenced
from agentzaaheen.core.sdk.injection import injection_signs
from desk import board, files, seed, site
from desk.actions import Order
from desk.config import MICRO
from desk.limits import usage_of
from desk.store import Row, Tx, strings
from desk.words import SHOP_ZONE, day_text

MAX_EMAILS, MAX_BODY, MAX_HISTORY, MAX_BOARD = 25, 600, 15, 3
_LATE, _EARLY = 22, 7  # the hours nobody is at work
STATES = {
    "new": "not handled yet",
    "working": "being worked on",
    "no_reply": "needs no reply",
    "needs_approval": "a reply waits for your yes",
    "needs_owner": "left to you, no reply written",
    "done": "answered after your yes",
    "turned_down": "you turned the reply down",
    "handled": "you handled it yourself",
    "failed": "stopped before it was finished",
}


@dataclass(frozen=True)
class Known:
    """One fact: its id, its words, and where a person can see it."""

    id: str
    text: str
    name: str
    kind: str
    row: str | None = None  # the email's or finding's own id
    outside: bool = False  # somebody else's words

    @property
    def source(self) -> dict[str, object]:
        """The fact as the page names it under an answer."""
        return {"text": self.name, "link": {"kind": self.kind, "id": self.row}}


@dataclass(frozen=True)
class Facts:
    """Everything the chat may rest on."""

    known: tuple[Known, ...]
    look: tuple[str, ...] = ()  # the businesses that need a look: no answer may call one of them fine

    @property
    def text(self) -> str:
        """All the words, for checking an answer against them."""
        return "\n".join(one.text for one in self.known)

    def one(self, name: str | None) -> Known | None:
        """The fact with this id."""
        return next((one for one in self.known if one.id == name), None)

    def shown(self) -> str:
        """The facts for the model: ours plain, other people's words fenced."""
        ours = "\n".join(f"[{one.id}] {one.text}" for one in self.known if not one.outside)
        theirs = "\n".join(f"[{one.id}] {one.text}" for one in self.known if one.outside)
        return f"{ours}\n\n{fenced('desk', uuid4(), theirs)}" if theirs else ours


def _when(text: str) -> str:
    at = datetime.fromisoformat(text).astimezone(SHOP_ZONE)
    return f"{at:%H:%M} on {day_text(at.date())}"


def _money(micro: int) -> str:
    usd = micro / MICRO
    return f"USD {usd:.2f} ({usd * 100:.0f} cents)" if usd >= 0.01 else "less than USD 0.01"  # a cent


def _email(tx: Tx, number: int, row: Row) -> Known:
    last = tx.one("SELECT text FROM steps WHERE email_id = ? ORDER BY id DESC LIMIT 1", row["id"])
    hidden = injection_signs(row["subject"], row["body"], row["from_name"])
    said = "(its words are left out: they give orders to an AI)"
    if not hidden:
        said = f'subject "{row["subject"]}"; it says: {" ".join(row["body"].split())[:MAX_BODY]}'
    level = f"level {row['level']}, " if row["level"] else ""
    text = (
        f"Email from {'somebody' if hidden else row['from_name']}, came {_when(row['received_at'])}; {level}"
        f"{STATES[row['state']]}; why: {' '.join(strings(row['why'])) or 'not sorted yet'}; "
        f"last step: {'none' if last is None else last['text']}; {said}"
    )
    name = f"Email: {row['subject'][:60]}"
    return Known(f"email:{number}", text, name, "email", row["id"], outside=True)


def _counts(rows: Sequence[Row]) -> str:
    """Every count somebody may ask for, so that the model never has to count."""
    states = Counter(STATES[row["state"]] for row in rows)
    levels = Counter(row["level"] for row in rows if row["level"])
    hours = [datetime.fromisoformat(row["received_at"]).astimezone(SHOP_ZONE).hour for row in rows]
    senders = _senders(rows)
    urgent = sum(row["level"] in {"L3", "L4"} for row in rows)
    parts = [
        f"Emails in all: {len(rows)}, from {len(senders)} senders",
        "; ".join(f"{number} {state}" for state, number in states.items()) or "none",
        "by level: " + (", ".join(f"{levels[name]} {name}" for name in sorted(levels)) or "none sorted yet"),
        f"{urgent} high or severe",
        f"{sum(hour >= _LATE or hour < _EARLY for hour in hours)} came between 22:00 and 7:00, "
        "when nobody was at work",
        f"{sum(number > 1 for number in senders.values())} senders wrote more than once",
    ]
    return ". ".join(parts) + "."


def _senders(rows: Sequence[Row]) -> Counter[str]:
    """How many emails came under each name. A name that gives orders to an AI is left out."""
    return Counter(row["from_name"] for row in rows if not injection_signs(row["from_name"]))


def _emails(tx: Tx, desk_id: str) -> list[Known]:
    rows = tx.all("SELECT * FROM emails WHERE desk_id = ? ORDER BY received_at DESC", desk_id)
    order = {"needs_owner": 0, "needs_approval": 1, "failed": 2, "working": 3, "new": 4}
    rows = sorted(rows, key=lambda r: (order.get(r["state"], 5), -int((r["level"] or "L0")[1])))
    first = [Known("inbox", _counts(rows), "The inbox", "email")]
    often = ", ".join(f"{number} from {name}" for name, number in _senders(rows).items() if number > 1)
    if often:  # a name is somebody else's words, so it never stands among our own counts
        text = f"More than one from the same sender: {often}."
        first = [*first, Known("inbox:senders", text, "The inbox", "email", outside=True)]
    return [*first, *(_email(tx, n, row) for n, row in enumerate(rows[:MAX_EMAILS], start=1))]


def _orders(tx: Tx, desk_id: str) -> list[Known]:
    number = tx.number("SELECT COUNT(*) FROM orders WHERE desk_id = ?", desk_id)
    found = [Known("orders", f"Orders in all: {number}.", "The order book", "orders")]
    for row in tx.all("SELECT * FROM orders WHERE desk_id = ? ORDER BY number", desk_id):
        order = Order.of(row)
        text = (
            f"Order {order.number} of {row['customer']}: {order.item}, size {order.size}; delivery day "
            f"{day_text(order.delivery_day)}; status: {order.status}; return: {order.returns}."
        )
        found.append(Known(f"order:{order.number}", text, f"Order {order.number}", "orders"))
    return found


def _website(tx: Tx, desk_id: str) -> list[Known]:
    rows = tx.all("SELECT * FROM findings WHERE desk_id = ? ORDER BY rowid", desk_id)
    states = {"waiting": "a fix waits for your yes", "fixed": "fixed after your yes",
              "turned_down": "still wrong, and left as it is: you turned the fix down",
              "owner": "no safe fix, so it is yours"}  # fmt: skip
    found = [
        Known(
            f"website:{number}", f"{row['text']} Now: {states[row['state']]}.",
            f"Website: {row['page_title']}", "website", row["id"], outside=True,  # it may name a file
        )
        for number, row in enumerate(rows, start=1)
    ]  # fmt: skip
    prices = "; ".join(
        f"{row['text']} {row['size']} {row['price']} dirhams"
        for row in tx.all(
            "SELECT * FROM site_blocks WHERE desk_id = ? AND kind = 'product' ORDER BY path", desk_id
        )
    )
    shown = f"Prices shown on the website: {prices}."
    found.append(Known("website:prices", shown, "The website", "website", outside=True))
    offer = tx.one("SELECT * FROM proposals WHERE desk_id = ? AND kind = 'post' AND state = 'open'", desk_id)
    if offer is not None:
        text = f'A post waits for your yes: "{offer["subject"]}". {offer["body"]}'
        found.append(Known("post", text, "The post that waits", "content", offer["id"], outside=True))
    for number, row in enumerate(site.posts(tx, desk_id)[:3], start=1):
        text = f'Published after your yes: "{row["title"]}". {row["body"]}'
        found.append(Known(f"post:{number}", text, f"Post: {row['title'][:60]}", "content", outside=True))
    return found


def _waiting(tx: Tx, desk_id: str) -> str:
    """What needs the owner, counted."""
    count = "SELECT COUNT(*) FROM {} WHERE desk_id = ? AND state = '{}'"
    replies = tx.number(count.format("emails", "needs_approval"), desk_id)
    severe = tx.number(count.format("emails", "needs_owner"), desk_id)
    fixes = tx.number(count.format("findings", "waiting"), desk_id)
    posts = tx.number(count.format("proposals", "open") + " AND kind = 'post'", desk_id)
    lessons = tx.number(count.format("lessons", "proposed"), desk_id)
    return (
        f"Waiting for the owner now: {replies + severe + fixes + posts + lessons} in all. {severe} "
        f"emails left to "
        f"you, {replies} replies, {fixes} website fixes, {posts} posts and {lessons} lessons that "
        f"wait for your yes."
    )


def _board(read: list[dict[str, Any]]) -> str:
    """How many drafts the Board read and sent back, and its last points."""
    seen = [one for one in read if one["verdict"] != board.LEFT_OUT]
    back = [one for one in seen if one["verdict"] == board.NEEDS_CHANGES]
    if not seen:
        return ""
    last = [f'"{one["title"][:60]}": {" ".join(one["points"])}' for one in back[:MAX_BOARD]]
    points = (
        f" Its last points: {' | '.join(line for line in last if not injection_signs(line))}" if last else ""
    )
    return f"The Board, a second look before you, read {len(seen)} drafts and sent {len(back)} back.{points}"


def _work(tx: Tx, desk_id: str) -> list[Known]:
    used = usage_of(tx, desk_id)
    cost = (
        f"All work on this desk so far, this chat included, cost {_money(used.micro)} for "
        f"{used.calls} AI {'call' if used.calls == 1 else 'calls'}."
    )
    last = tx.one("SELECT * FROM last_run WHERE desk_id = ?", desk_id)
    work = (
        "The work is 4 jobs in this order: read and sort the inbox and write replies; check the "
        "website; write 1 post; write the report. Replies, website fixes and the post then wait for your yes."
    )
    if last is None:
        work += " It has not run yet on this desk, so no email is sorted and nothing is written."
    else:
        work += (
            f" The last run ({last['jobs']}) ended {_when(last['ended_at'])}. From start to end it took "
            f"{last['seconds']:.0f} seconds, cost {_money(last['cost_micro'])} and made "
            f"{last['calls']} AI calls."
        )
    jobs = "; ".join(
        f"{row['job']}: {row['state'].replace('_', ' ')}, {_money(row['cost_micro'])}"
        for row in tx.all("SELECT * FROM jobs WHERE desk_id = ? AND last_run_at IS NOT NULL", desk_id)
    )
    found = [
        Known("cost", cost, "What it cost", "usage"),
        Known("work", work, "The work", "report"),
    ]
    found.append(Known("waiting", _waiting(tx, desk_id), "What waits for you", "report"))
    if (read := board.reviews(tx, desk_id)) and (told := _board(read)):
        found.append(Known("board", told, "What the Board said", "board", outside=True))
    if jobs:
        found.append(Known("jobs", f"Jobs done: {jobs}.", "The jobs", "report"))
    report = tx.one("SELECT data FROM reports WHERE desk_id = ?", desk_id)
    if report is not None:
        data = json.loads(report["data"])
        lines = " ".join(line["text"] for part in ("done", "waiting", "found") for line in data[part])
        found.append(Known("report", f"The last report: {lines}", "The daily report", "report", outside=True))
    history = tx.all(
        "SELECT text, by FROM history WHERE desk_id = ? ORDER BY id DESC LIMIT ?", desk_id, MAX_HISTORY
    )
    lines = " | ".join(
        f"{row['by']}: {row['text']}" for row in reversed(history) if not injection_signs(row["text"])
    )
    found.append(Known("history", f"The last steps: {lines}", "The history", "history", outside=True))
    return found


def _files(tx: Tx, desk_id: str, question: str) -> list[Known]:
    names = [row["name"] for row in files.all_of(tx, desk_id)]
    said = f"Files the owner gave: {len(names)}." if names else "The owner gave no files."
    named = f"The files' names: {', '.join(name for name in names if not injection_signs(name))}."
    return [
        Known("files", said, "Your files", "files"),
        *([Known("files:names", named, "Your files", "files", outside=True)] if names else []),
        *(
            Known(one.id, one.text, one.text.partition(": ")[0], "files", outside=True)
            for one in files.search(tx, desk_id, question)
        ),
    ]


def gather(tx: Tx, desk_id: str, question: str) -> Facts:
    """Look up everything the chat may know for this question."""
    rules = [Known(f"rule:{topic}", text, f"Rule: {topic}", "rules") for topic, text in seed.POLICY.items()]
    return Facts(
        (
            *_work(tx, desk_id), *_emails(tx, desk_id), *_orders(tx, desk_id), *_website(tx, desk_id),
            *rules, *_files(tx, desk_id, question),
        )
    )  # fmt: skip
