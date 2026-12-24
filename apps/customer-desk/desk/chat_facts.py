"""What the chat may know: this desk as it is now, looked up by code, each fact with an id.

Words that somebody outside wrote (emails, files, the website, a post) go inside the untrusted
fence; an email or a line that gives orders to an AI is named, but its words are left out.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from agentzaaheen.core.llm_gateway.email_triage import fenced
from agentzaaheen.core.sdk.injection import injection_signs
from desk import files, seed, site
from desk.actions import Order
from desk.config import MICRO
from desk.limits import usage_of
from desk.store import Row, Tx, strings
from desk.words import SHOP_ZONE, day_text

MAX_EMAILS, MAX_BODY, MAX_HISTORY = 25, 300, 15
STATES = {
    "new": "not handled yet",
    "working": "being worked on",
    "no_reply": "needs no reply",
    "needs_approval": "a reply waits for your yes",
    "needs_owner": "left to you, no reply written",
    "done": "answered after your yes",
    "turned_down": "you turned the reply down",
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


def _emails(tx: Tx, desk_id: str) -> list[Known]:
    rows = tx.all("SELECT * FROM emails WHERE desk_id = ? ORDER BY received_at DESC", desk_id)
    order = {"needs_owner": 0, "needs_approval": 1, "failed": 2, "working": 3, "new": 4}
    rows = sorted(rows, key=lambda r: (order.get(r["state"], 5), -int((r["level"] or "L0")[1])))
    counted = Counter(STATES[row["state"]] for row in rows)
    parts = "; ".join(f"{number} {state}" for state, number in counted.items())
    first = Known("inbox", f"Emails in all: {len(rows)}. {parts}.", "The inbox", "email")
    return [first, *(_email(tx, n, row) for n, row in enumerate(rows[:MAX_EMAILS], start=1))]


def _orders(tx: Tx, desk_id: str) -> list[Known]:
    found = []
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
              "turned_down": "you turned the fix down", "owner": "no safe fix, so it is yours"}  # fmt: skip
    found = [
        Known(
            f"website:{number}", f"{row['text']} Now: {states[row['state']]}.",
            f"Website: {row['page_title']}", "website", row["id"],
        )
        for number, row in enumerate(rows, start=1)
    ]  # fmt: skip
    prices = "; ".join(
        f"{row['text']} {row['size']} {row['price']} dirhams"
        for row in tx.all(
            "SELECT * FROM site_blocks WHERE desk_id = ? AND kind = 'product' ORDER BY path", desk_id
        )
    )
    found.append(Known("website:prices", f"Prices shown on the website: {prices}.", "The website", "website"))
    offer = tx.one("SELECT * FROM proposals WHERE desk_id = ? AND kind = 'post' AND state = 'open'", desk_id)
    if offer is not None:
        text = f'A post waits for your yes: "{offer["subject"]}". {offer["body"]}'
        found.append(Known("post", text, "The post that waits", "content", offer["id"], outside=True))
    for number, row in enumerate(site.posts(tx, desk_id)[:3], start=1):
        text = f'Published after your yes: "{row["title"]}". {row["body"]}'
        found.append(Known(f"post:{number}", text, f"Post: {row['title'][:60]}", "content", outside=True))
    return found


def _work(tx: Tx, desk_id: str) -> list[Known]:
    used = usage_of(tx, desk_id)
    seconds = tx.number("SELECT CAST(ROUND(SUM(seconds)) AS INTEGER) FROM emails WHERE desk_id = ?", desk_id)
    cost = (
        f"All work on this desk so far, this chat included, cost {_money(used.micro)} for "
        f"{used.calls} AI calls. "
        f"The emails took {seconds} seconds of work."
    )
    jobs = "; ".join(
        f"{row['job']}: {row['state'].replace('_', ' ')}, {_money(row['cost_micro'])}"
        for row in tx.all("SELECT * FROM jobs WHERE desk_id = ? AND last_run_at IS NOT NULL", desk_id)
    )
    found = [Known("cost", cost, "What it cost", "usage")]
    if jobs:
        found.append(Known("jobs", f"Jobs done: {jobs}.", "The jobs", "report"))
    report = tx.one("SELECT data FROM reports WHERE desk_id = ?", desk_id)
    if report is not None:
        data = json.loads(report["data"])
        lines = " ".join(line["text"] for part in ("done", "waiting", "found") for line in data[part])
        found.append(
            Known("report", f"The last report: {lines}", "The morning report", "report", outside=True)
        )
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
    said = f"Files the owner gave: {', '.join(names)}." if names else "The owner gave no files."
    return [
        Known("files", said, "Your files", "files"),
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
