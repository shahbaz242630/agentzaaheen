"""The daily report: what was done, what waits and what was found. Written by code, never by a model.

Every line comes from what the desk really holds at that moment, so the report can say nothing
that did not happen.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from desk.config import MICRO
from desk.limits import usage_of
from desk.store import Row, Tx, stamp

JOB = "report"
TITLE = "Your daily report"


LEFT = "It is left as it is: you turned the fix down."  # said of a fault that is still on the website


def _line(text: str, kind: str | None = None, to: str | None = None) -> dict[str, Any]:
    return {"text": text, "link": None if kind is None else {"kind": kind, "id": to}}


def _many(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _done(tx: Tx, desk_id: str, emails: list[Row]) -> list[dict[str, Any]]:
    lines = []
    if read := [e for e in emails if e["level"] is not None]:
        quiet = sum(e["state"] == "no_reply" for e in read)
        lines.append(_line(f"Read {_many(len(read), 'email', 'emails')}; {quiet} needed no answer.", "email"))
    if sent := tx.number("SELECT COUNT(*) FROM outbox WHERE desk_id = ?", desk_id):
        lines.append(_line(f"Sent {_many(sent, 'reply', 'replies')} you approved.", "email"))
    if own := sum(e["state"] == "handled" for e in emails):
        lines.append(_line(f"You handled {_many(own, 'email', 'emails')} yourself.", "email"))
    if pages := tx.number("SELECT COUNT(*) FROM site_pages WHERE desk_id = ? AND status = 200", desk_id):
        lines.append(_line(f"Read {_many(pages, 'page', 'pages')} of your website.", "website"))
    if fixed := tx.number("SELECT COUNT(*) FROM findings WHERE desk_id = ? AND state = 'fixed'", desk_id):
        lines.append(
            _line(f"Put {_many(fixed, 'thing', 'things')} right on your website, after your yes.", "website")
        )
    if back := tx.number(
        "SELECT COUNT(*) FROM board_reviews WHERE desk_id = ? AND verdict = 'needs_changes'", desk_id
    ):
        lines.append(
            _line(f"The Board sent {_many(back, 'draft', 'drafts')} back before you saw them.", "board")
        )
    if posts := tx.number("SELECT COUNT(*) FROM site_posts WHERE desk_id = ?", desk_id):
        lines.append(_line(f"Published {_many(posts, 'post', 'posts')} you approved.", "content"))
    return lines


def _waiting(tx: Tx, desk_id: str, emails: list[Row]) -> list[dict[str, Any]]:
    order = {"L4": 0, "L3": 1}
    lines = []
    for email in sorted(emails, key=lambda e: order.get(e["level"], 2)):
        said = f'{email["from_name"]}: "{email["subject"][:80]}"'
        if email["state"] == "needs_owner":
            severe = " It is severe." if email["level"] == "L4" else ""
            lines.append(_line(f"Needs you. {said}.{severe}", "email", email["id"]))
        elif email["state"] == "needs_approval":
            urgent = "Urgent: a reply" if email["level"] == "L3" else "A reply"
            lines.append(_line(f"{urgent} waits for your yes. {said}.", "email", email["id"]))
        elif email["state"] in {"new", "failed"}:
            lines.append(_line(f"Not handled yet. {said}.", "email", email["id"]))
    fixes = tx.number("SELECT COUNT(*) FROM findings WHERE desk_id = ? AND state = 'waiting'", desk_id)
    if fixes:
        lines.append(
            _line(f"{_many(fixes, 'website fix waits', 'website fixes wait')} for your yes.", "website")
        )
    if post := tx.one(
        "SELECT subject FROM proposals WHERE desk_id = ? AND kind = 'post' AND state = 'open'", desk_id
    ):
        lines.append(_line(f'A post waits for your yes: "{post["subject"]}".', "content"))
    if tx.number("SELECT COUNT(*) FROM lessons WHERE desk_id = ? AND state = 'proposed'", desk_id):
        lines.append(_line("A lesson waits for your yes."))
    return lines


def _found(tx: Tx, desk_id: str) -> list[dict[str, Any]]:
    lines = [
        _line(row["text"], "website", row["id"])
        for row in tx.all(
            "SELECT * FROM findings WHERE desk_id = ? AND state IN ('waiting', 'owner') ORDER BY rowid",
            desk_id,
        )
    ]
    lines += [
        _line(f"{row['text']} {LEFT}", "website", row["id"])
        for row in tx.all(
            "SELECT * FROM findings WHERE desk_id = ? AND state = 'turned_down' ORDER BY rowid", desk_id
        )
    ]
    checked = tx.one("SELECT last_run_at FROM jobs WHERE desk_id = ? AND job = 'website'", desk_id)
    desk = tx.one("SELECT price_list FROM desks WHERE id = ?", desk_id)
    if (
        checked is not None
        and checked["last_run_at"]
        and desk is not None
        and desk["price_list"] is None
        and not (tx.number("SELECT COUNT(*) FROM findings WHERE desk_id = ? AND kind = 'list'", desk_id))
    ):
        lines.append(_line("You gave me no price list, so I did not check any price.", "files"))
    return lines


def write(tx: Tx, desk_id: str, now: datetime, seconds: float | None = None) -> None:
    """Write the report anew from what the desk holds now. Money and calls count from the desk's start.

    ``seconds``: how long this shift took so far, from its start. Without it, the last run's time.
    """
    emails = list(tx.all("SELECT * FROM emails WHERE desk_id = ? ORDER BY received_at DESC", desk_id))
    used = usage_of(tx, desk_id)
    states = [email["state"] for email in emails]
    if seconds is None:
        last = tx.one("SELECT seconds FROM last_run WHERE desk_id = ?", desk_id)
        seconds = 0.0 if last is None else last["seconds"]
    waiting = _waiting(tx, desk_id, emails)
    data = {
        "at": stamp(now),
        "title": TITLE,
        "done": _done(tx, desk_id, emails),
        "waiting": waiting,
        "found": _found(tx, desk_id),
        "numbers": {
            "emails": sum(email["level"] is not None for email in emails),
            "replies_waiting": states.count("needs_approval"),
            "for_you": states.count("needs_owner"),
            "website_findings": tx.number(
                "SELECT COUNT(*) FROM findings WHERE desk_id = ? AND state IN ('waiting', 'owner')", desk_id
            ),
            "seconds": round(seconds, 1),
            "cost_usd": used.micro / MICRO,
            "calls": used.calls,
        },
    }
    tx.run("INSERT OR REPLACE INTO reports (desk_id, data) VALUES (?, ?)", desk_id, json.dumps(data))
    text = f"Wrote your report: {_many(len(waiting), 'thing waits', 'things wait')} for you."
    tx.job_step(desk_id, JOB, now, "draft", text, by="code")
