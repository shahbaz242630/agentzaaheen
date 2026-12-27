"""What a piece of work came to, in words and with its sources. Written by code from what the desk holds."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from desk import board, files, site
from desk.portal import state
from desk.portal.live.roles import Worker
from desk.store import Row, Tx, strings

MOST_BYTES = 45_000  # beside them stands the task itself, 8,000 at most
MAX_SOURCES, MAX_SOURCE, MAX_LISTED, MAX_BODY = 15, 160, 12, 6_000
STOPPED = "Stopped before the end"


@dataclass(frozen=True)
class Outcome:
    """``answers`` as the page shows them (``AgentAnswer``); ``done`` is false when it did not end well."""

    answers: list[dict[str, Any]] = field(default_factory=list)
    done: bool = True


def answer(title: str, body: str, sources: Sequence[str] = (), *, untrusted: bool = False) -> dict[str, Any]:
    """One answer, each part cut to a size the page can hold."""
    kept = [" ".join(source.split())[:MAX_SOURCE] for source in dict.fromkeys(sources)]
    return {
        "title": title[:200],
        "body": body[:MAX_BODY],
        "sources": kept[:MAX_SOURCES],
        "untrusted": untrusted,
    }


def fitting(found: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The answers, their texts cut shorter until all of them fit in what one task may keep."""
    kept, most = [dict(one) for one in found], MAX_BODY
    while kept and state.size(kept) > MOST_BYTES and most > 100:
        most //= 2
        for one in kept:
            if len(one["body"]) > most:
                one["body"] = one["body"][: most - 1] + "…"
            one["sources"] = one["sources"][: max(3, len(one["sources"]) // 2)]
    return kept


def stopped(why: str) -> Outcome:
    """Work that did not end, with the reason in words."""
    return Outcome([answer(STOPPED, why)], done=False)


def many(count: int, one: str, more: str) -> str:
    """``1 email``, ``3 emails``."""
    return f"{count} {one if count == 1 else more}"


def plain(text: str) -> str:
    """Somebody else's words inside our own line: one line, and no sign that would format it."""
    return " ".join(text.translate({ord(sign): " " for sign in "*_`#[]<>|"}).split())


def of(tx: Tx, desk_id: str, worker: Worker, emails: Sequence[str]) -> Outcome:
    """What this agent's last run came to. ``emails``: the ones it was given."""
    if worker.job == "inbox":
        return _inbox(tx, desk_id, emails)
    job = tx.one("SELECT state FROM jobs WHERE desk_id = ? AND job = ?", desk_id, worker.job)
    last = tx.one(
        "SELECT text FROM job_steps WHERE desk_id = ? AND job = ? AND kind = 'stop' ORDER BY id DESC LIMIT 1",
        desk_id, worker.job,
    )  # fmt: skip
    why = "It did not run." if last is None else str(last["text"])
    if job is None or job["state"] in {"failed", "new"}:
        return stopped(why)
    if worker.job == "website":
        return _website(tx, desk_id)
    return _post(tx, desk_id, why) if worker.job == "content" else _report(tx, desk_id)


# ---- the inbox


def _named(row: Row) -> str:
    return f"{plain(row['from_name'])}: “{plain(row['subject'])[:80]}”"


def _change(tx: Tx, row: Row) -> str:
    """What else would happen with the reply, such as a new delivery day."""
    offer = tx.one("SELECT action FROM proposals WHERE email_id = ? AND state = 'open'", row["id"])
    if offer is None or offer["action"] is None:
        return ""
    return f" With it: {plain(json.loads(offer['action'])['label'])}."


def _unhappy(tx: Tx, row: Row) -> str:
    """Said when the Board was not content with the reply that waits."""
    offer = tx.one("SELECT id FROM proposals WHERE email_id = ? AND state = 'open'", row["id"])
    said = None if offer is None else board.objection(tx, offer["id"])
    return "" if said is None else f" The Board is not satisfied with it: {plain(said)}"


def _inbox(tx: Tx, desk_id: str, ids: Sequence[str]) -> Outcome:
    mine = set(ids)
    rows = [
        row
        for row in tx.all("SELECT * FROM emails WHERE desk_id = ? ORDER BY place DESC", desk_id)
        if row["id"] in mine
    ]
    if not rows:
        return Outcome(
            [answer("No new emails", "Every email here was sorted already, so there was nothing new.")]
        )
    by: dict[str, list[Row]] = {}
    for row in rows:
        by.setdefault(row["state"], []).append(row)
    waiting, yours = by.get("needs_approval", []), by.get("needs_owner", [])
    quiet, left = by.get("no_reply", []), [*by.get("new", []), *by.get("failed", [])]
    parts = [f"Read {many(len(rows) - len(left), 'email', 'emails')}."]
    if yours:
        lines = [f"- {_named(row)}. {plain(' '.join(strings(row['why'])))}" for row in yours[:MAX_LISTED]]
        parts.append("**Left to you, without a reply**\n" + "\n".join(lines))
    if waiting:
        lines = [f"- {_named(row)}.{_change(tx, row)}{_unhappy(tx, row)}" for row in waiting[:MAX_LISTED]]
        parts.append("**A reply waits for your yes on Proposals**\n" + "\n".join(lines))
    if quiet:
        parts.append(f"**No answer needed:** {many(len(quiet), 'email', 'emails')}.")
    if left:
        parts.append(f"**Not read:** {many(len(left), 'email', 'emails')}. The work stopped before them.")
    facts = [
        fact
        for row in waiting
        for offer in tx.all("SELECT facts FROM proposals WHERE email_id = ? AND state = 'open'", row["id"])
        for fact in strings(offer["facts"])
    ]
    sources = [*(f"Email from {row['from_name']}: {row['subject']}" for row in [*yours, *waiting]), *facts]
    title = "The inbox is sorted" if len(rows) > 1 else "The email is read"
    if len(left) == len(rows):
        return stopped(
            "No email could be read: the AI did not answer, or the demo's spending limit is reached."
        )
    return Outcome([answer(title, "\n\n".join(parts), sources, untrusted=True)])


# ---- the website, the post and the report


def _website(tx: Tx, desk_id: str) -> Outcome:
    pages = [row for row in site.pages(tx, desk_id) if row["status"] is not None]
    found = tx.all(
        "SELECT * FROM findings WHERE desk_id = ? AND state IN ('waiting', 'owner') ORDER BY rowid", desk_id
    )
    left = tx.all(
        "SELECT * FROM findings WHERE desk_id = ? AND state = 'turned_down' ORDER BY rowid", desk_id
    )
    parts = [f"Read {many(len(pages), 'page', 'pages')} and followed every link on them."]
    lists = [name for name, _ in files.price_lists(tx, desk_id)]
    if lists:
        parts.append(f"Compared each price with {plain(', '.join(lists))}.")
    else:
        parts.append("There is no price list in the folder, so no price was compared.")
    if found:
        said = {
            "waiting": "The fix waits for your yes on Proposals.",
            "owner": "There is no safe fix, so it is yours.",
        }
        lines = [f"- {plain(row['text'])} {said[row['state']]}" for row in found[:MAX_LISTED]]
        parts.append("**Found**\n" + "\n".join(lines))
    if left:
        lines = [f"- {plain(row['text'])}" for row in left[:MAX_LISTED]]
        parts.append("**Left as it is, because you turned the fix down**\n" + "\n".join(lines))
    if not found and not left:
        parts.append("Nothing is wrong now.")
    sources = [f"Page: {row['title']} ({row['path']})" for row in pages] + [f"File: {name}" for name in lists]
    title = "The website is in order"
    if found:
        title = f"{many(len(found), 'thing', 'things')} to put right"
    elif left:
        title = f"{many(len(left), 'thing is', 'things are')} still wrong, left as you decided"
    return Outcome([answer(title, "\n\n".join(parts), sources)])


def _post(tx: Tx, desk_id: str, why: str) -> Outcome:
    offer = tx.one("SELECT * FROM proposals WHERE desk_id = ? AND kind = 'post' AND state = 'open'", desk_id)
    if offer is None:
        return Outcome([answer("No new post", plain(why))])
    waits = "**It waits for your yes on Proposals.** Nothing is published before."
    body = f"{plain(offer['subject'])}\n\n{offer['body']}\n\n{waits}"
    return Outcome([answer("A post is ready", body, strings(offer["facts"]))])


def _report(tx: Tx, desk_id: str) -> Outcome:
    row = tx.one("SELECT data FROM reports WHERE desk_id = ?", desk_id)
    if row is None:
        return stopped("No report was written.")
    return Outcome(
        [answer("The report", report_words(json.loads(row["data"])), ["The records of this project"])]
    )


def report_words(data: dict[str, Any]) -> str:
    """The engine's report as text."""
    parts = []
    for name, title in (("done", "Done"), ("waiting", "Waiting for you"), ("found", "Found on the website")):
        if data[name]:
            lines = "\n".join(f"- {plain(line['text'])}" for line in data[name][:MAX_LISTED])
            parts.append(f"**{title}**\n{lines}")
    numbers = data["numbers"]
    parts.append(
        f"All work so far cost USD {numbers['cost_usd']:.2f}, "
        f"for {many(numbers['calls'], 'AI call', 'AI calls')}."
    )
    return "\n\n".join(parts)
