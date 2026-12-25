"""A desk as its page reads it: one JSON answer, built from the caller's own rows only."""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

from desk import advice, files, lessons, rules, seed, setup, site
from desk.config import MICRO, Settings
from desk.limits import usage_of
from desk.store import Row, Tx, strings

MAX_HISTORY = 400
_WAITING = frozenset({"working", "needs_approval", "needs_owner", "failed"})


def proposal(row: Row) -> dict[str, Any]:
    """One proposal with the digest an approval must name."""
    action = None if row["action"] is None else json.loads(row["action"])
    change = None
    if row["kind"] == "site_change" and action is not None:
        change = {
            "page": action["page"],
            "page_title": action["title"],
            "what": row["body"],
            "before": action["before"],
            "after": action["after"],
        }
    return {
        "id": row["id"],
        "kind": row["kind"],
        "change": change,
        "can_edit": row["kind"] != "site_change",
        "to": row["recipient"],
        "subject": row["subject"],
        "body": row["body"],
        "action": action if row["kind"] == "reply" else None,
        "facts": strings(row["facts"]),
        "digest": row["digest"],
    }


def _step(row: Row) -> dict[str, Any]:
    return {key: row[key] for key in ("at", "kind", "text", "by", "detail")}


def email(row: Row, steps: list[dict[str, Any]], offer: Row | None) -> dict[str, Any]:
    """One email with what the agent did on it."""
    return {
        "id": row["id"],
        "from": f"{row['from_name']} <{row['sender']}>",
        "subject": row["subject"],
        "body": row["body"],
        "received_at": row["received_at"],
        "source": row["source"],
        "state": row["state"],
        "level": row["level"],
        "category": row["category"],
        "why": strings(row["why"]),
        "steps": steps,
        "proposal": None if offer is None else proposal(offer),
        "seconds": row["seconds"],
        "cost_usd": row["cost_micro"] / MICRO,
        "not_important": bool(row["not_important"]),
        "can_prepare": rules.may_prepare(row),
    }


def file(row: Row) -> dict[str, Any]:
    """One of the owner's files, without its text."""
    hidden = row["withheld"]
    warning = f"{hidden} line(s) give orders to an AI. The agent is never shown them." if hidden else None
    return {
        **{key: row[key] for key in ("id", "name", "kind", "size", "lines", "added_at", "source", "prices")},
        "warning": warning,
    }


def one_email(tx: Tx, desk_id: str, email_id: str) -> dict[str, Any]:
    """One email of a desk that was just added."""
    row = tx.one("SELECT * FROM emails WHERE id = ? AND desk_id = ?", email_id, desk_id)
    if row is None:
        raise LookupError(email_id)
    return email(row, [], None)


def _job(tx: Tx, desk_id: str, job: str) -> dict[str, Any]:
    row = tx.one("SELECT * FROM jobs WHERE desk_id = ? AND job = ?", desk_id, job)
    if row is None:
        raise LookupError(job)
    steps = tx.all("SELECT * FROM job_steps WHERE desk_id = ? AND job = ? ORDER BY id", desk_id, job)
    return {
        "state": row["state"],
        "steps": [_step(step) for step in steps],
        "seconds": row["seconds"],
        "cost_usd": row["cost_micro"] / MICRO,
        "last_run_at": row["last_run_at"],
    }


def _website(tx: Tx, desk_id: str) -> dict[str, Any]:
    offers = {
        row["id"]: row
        for row in tx.all(
            "SELECT * FROM proposals WHERE desk_id = ? AND kind = 'site_change' AND state = 'open'", desk_id
        )
    }
    used = tx.one("SELECT price_list FROM desks WHERE id = ?", desk_id)
    return {
        **_job(tx, desk_id, "website"),
        "url": site.ROOT,
        "pages": [{key: row[key] for key in ("path", "title", "status")} for row in site.pages(tx, desk_id)],
        "price_list": None if used is None else used["price_list"],
        "findings": [
            {
                **{key: row[key] for key in ("id", "kind", "page_title", "text", "before", "after", "state")},
                "page": row["path"],
                "proposal": proposal(offers[row["proposal_id"]]) if row["proposal_id"] in offers else None,
            }
            for row in tx.all("SELECT * FROM findings WHERE desk_id = ? ORDER BY rowid", desk_id)
        ],
    }


def _content(tx: Tx, desk_id: str) -> dict[str, Any]:
    offer = tx.one("SELECT * FROM proposals WHERE desk_id = ? AND kind = 'post' AND state = 'open'", desk_id)
    return {
        **_job(tx, desk_id, "content"),
        "proposal": None if offer is None else proposal(offer),
        "posts": [
            {key: row[key] for key in ("id", "title", "body", "published_at")}
            for row in site.posts(tx, desk_id)
        ],
    }


def desk(  # noqa: PLR0913  # what the page needs, each named
    tx: Tx,
    desk_id: str,
    settings: Settings,
    *,
    model: dict[str, str],
    running: bool,
    job: str | None,
    fake_model: bool,
) -> dict[str, Any]:
    """Everything on one desk.

    High and severe emails that still need the owner come first, then the newest. Sent replies are newest
    first; the history is in the order it happened.
    """
    steps: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in tx.all("SELECT * FROM steps WHERE desk_id = ? ORDER BY id", desk_id):
        steps[row["email_id"]].append(_step(row))
    offers = {
        r["email_id"]: r
        for r in tx.all(
            "SELECT * FROM proposals WHERE desk_id = ? AND kind = 'reply' ORDER BY rowid", desk_id
        )
    }
    # Python's sort keeps the newest-first order within each half.
    urgent_first = sorted(
        tx.all("SELECT * FROM emails WHERE desk_id = ? ORDER BY received_at DESC, place DESC", desk_id),
        key=lambda r: not (r["level"] in {"L3", "L4"} and r["state"] in _WAITING),
    )
    emails = [email(row, steps[row["id"]], offers.get(row["id"])) for row in urgent_first]
    seconds = [e["seconds"] for e in emails if e["seconds"] is not None]
    used = usage_of(tx, desk_id)
    kept = files.all_of(tx, desk_id)
    written = tx.one("SELECT data FROM reports WHERE desk_id = ?", desk_id)
    lines = tx.all("SELECT * FROM history WHERE desk_id = ? ORDER BY id DESC LIMIT ?", desk_id, MAX_HISTORY)
    return {
        "shop": seed.SHOP,
        "emails": emails,
        "orders": [
            {k: r[k] for k in ("number", "customer", "item", "size", "delivery_day", "status", "returns")}
            for r in tx.all("SELECT * FROM orders WHERE desk_id = ? ORDER BY number DESC", desk_id)
        ],
        "policy": [{"topic": topic, "text": text} for topic, text in seed.POLICY.items()],
        "lessons": [
            {
                **{k: r[k] for k in ("id", "text", "state", "used")},
                "sender": None if r["sender"].startswith(advice.STYLE) else r["sender"],
                "evidence": lessons.evidence_of(r),
            }
            for r in tx.all("SELECT * FROM lessons WHERE desk_id = ? ORDER BY rowid", desk_id)
        ],
        "outbox": [
            {
                "id": r["id"],
                "to": r["recipient"],
                **{k: r[k] for k in ("subject", "body", "sent_at", "email_id")},
            }
            for r in tx.all("SELECT * FROM outbox WHERE desk_id = ? ORDER BY rowid DESC", desk_id)
        ],
        "history": [{k: r[k] for k in ("at", "by", "text")} for r in reversed(lines)],
        "files": [file(row) for row in kept],
        "files_max": files.MAX_FILES,
        "sample_file": {"name": files.SAMPLE_NAME, "added": any(r["source"] == "sample" for r in kept)},
        "usage": {
            "calls": used.calls,
            "calls_max": settings.desk_calls,
            "cost_usd": used.micro / MICRO,
            "avg_seconds": round(sum(seconds) / len(seconds), 1) if seconds else None,
        },
        "model": model,
        "setup": setup.shown(tx, desk_id, settings, _job(tx, desk_id, "scout")),
        "website": _website(tx, desk_id),
        "content": _content(tx, desk_id),
        "report": None if written is None else json.loads(written["data"]),
        "running": running,
        "running_job": job,
        "fake_model": fake_model,
    }
