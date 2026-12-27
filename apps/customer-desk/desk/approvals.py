"""The only way out: a proposal, and the owner's yes to its exact text.

A proposal is bound to the SHA-256 of its recipient, subject, body and action. An
edit makes a new digest. :func:`approve` takes the digest the person saw, uses the
proposal up, does the action and puts the reply in the simulated inbox, all in one
transaction. Nothing else in this app writes to ``outbox``, changes an order or the
website, and the database itself refuses all of it without an approved proposal (``store``).
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime
from html import escape
from uuid import uuid4

from desk import advice, site, site_reader
from desk.actions import Action, carry_out, dumped, loaded, order_of, problem, shop_today
from desk.log import note
from desk.store import Row, Tx, stamp

UNKNOWN = "proposal.unknown"
CHANGED = "proposal.changed"
USED = "proposal.used"
NOT_POSSIBLE = "proposal.not_possible"  # the order or the page changed since
FIXED = "proposal.fixed"  # a website fix is taken or left, not edited
WEBSITE = "website"  # who a website fix or a post is "for"


class ProposalError(Exception):
    """Nothing was sent and nothing changed. ``code`` says why."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def digest_of(recipient: str, subject: str, body: str, action: str | None) -> str:
    """The SHA-256 of exactly what would be sent and done."""
    exact = json.dumps([recipient, subject, body, action], ensure_ascii=True)
    return hashlib.sha256(exact.encode()).hexdigest()


def reply_subject(subject: str) -> str:
    """The reply's subject line: one line, one ``Re:``."""
    line = " ".join(subject.split())
    return line[:200] if line.lower().startswith("re:") else f"Re: {line}"[:200]


def propose(  # noqa: PLR0913  # one field each
    tx: Tx, desk_id: str, email: Row, *, body: str, action: Action | None, label: str | None, facts: list[str]
) -> str:
    """Keep a checked draft as an open proposal to the email's own sender; its id."""
    proposal_id, what = str(uuid4()), dumped(action, label)
    to, subject = email["sender"], reply_subject(email["subject"])
    tx.run(
        "INSERT INTO proposals (id, desk_id, email_id, recipient, subject, body, action, action_order, "
        "facts, digest)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        proposal_id, desk_id, email["id"], to, subject, body, what, None if action is None else action.order,
        json.dumps(facts), digest_of(to, subject, body, what),
    )  # fmt: skip
    return proposal_id


def propose_change(  # noqa: PLR0913  # one field each
    tx: Tx,
    desk_id: str,
    *,
    now: datetime,
    block: str,
    path: str,
    title: str,
    what: str,
    before: str,
    after: str,
    kind: str,
) -> str:
    """Keep one fix to the website as an open proposal; its id."""
    proposal_id = str(uuid4())
    change = {"kind": kind, "block": block, "page": path, "title": title, "before": before, "after": after}
    exact = json.dumps(change, sort_keys=True)
    subject = f"{title}: {'price' if kind == 'price' else 'link'}"
    tx.run(
        "INSERT INTO proposals (id, desk_id, kind, target, after, recipient, subject, body, action, facts, "
        "digest, made_at) "
        "VALUES (?, ?, 'site_change', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        proposal_id, desk_id, block, after, WEBSITE, subject, what, exact, json.dumps([what]),
        digest_of(WEBSITE, subject, what, exact), stamp(now),
    )  # fmt: skip
    return proposal_id


def propose_post(  # noqa: PLR0913  # one field each
    tx: Tx, desk_id: str, *, now: datetime, title: str, body: str, facts: list[str]
) -> str:
    """Keep a checked post as an open proposal; its id."""
    proposal_id, exact = str(uuid4()), json.dumps({"kind": "post", "page": site.NEWS})
    tx.run(
        "INSERT INTO proposals (id, desk_id, kind, recipient, subject, body, action, facts, digest, "
        "made_at) VALUES (?, ?, 'post', ?, ?, ?, ?, ?, ?, ?)",
        proposal_id, desk_id, WEBSITE, title, body, exact, json.dumps(facts),
        digest_of(WEBSITE, title, body, exact), stamp(now),
    )  # fmt: skip
    return proposal_id


def _tell(  # noqa: PLR0913, PLR0917  # one field each
    tx: Tx, row: Row, now: datetime, kind: str, text: str, by: str, detail: str | None = None
) -> None:
    """A step on the email, or on the website or content job, a proposal belongs to."""
    if row["kind"] == "reply":
        tx.step(row["desk_id"], row["email_id"], now, kind, text, by=by, detail=detail)
    else:
        job = "website" if row["kind"] == "site_change" else "content"
        tx.job_step(row["desk_id"], job, now, kind, text, by=by, detail=detail)


def _open_one(tx: Tx, desk_id: str, proposal_id: str) -> Row:
    row = tx.one("SELECT * FROM proposals WHERE id = ? AND desk_id = ?", proposal_id, desk_id)
    if row is None:
        raise ProposalError(UNKNOWN)
    if row["state"] != "open":
        raise ProposalError(USED)
    return row


def edit(tx: Tx, desk_id: str, proposal_id: str, body: str, now: datetime) -> Row:
    """Replace the reply's text by the owner's own words; the proposal with its new digest."""
    row = _open_one(tx, desk_id, proposal_id)
    if row["kind"] == "site_change":
        raise ProposalError(FIXED)
    advice.keep_first(tx, row)
    digest = digest_of(row["recipient"], row["subject"], body, row["action"])
    tx.run(
        "UPDATE proposals SET body = ?, digest = ? WHERE id = ? AND desk_id = ?",
        body,
        digest,
        proposal_id,
        desk_id,
    )
    _tell(tx, row, now, "wait", "You changed the text. The new one waits for your yes.", "you")
    return _open_one(tx, desk_id, proposal_id)


def approve(tx: Tx, desk_id: str, proposal_id: str, digest: str, now: datetime) -> None:
    """Use up the owner's yes to exactly this text, and do what it says: the only way anything happens."""
    row = _open_one(tx, desk_id, proposal_id)
    exact = digest_of(row["recipient"], row["subject"], row["body"], row["action"])
    if not (hmac.compare_digest(digest.encode(), exact.encode()) and row["digest"] == exact):
        raise ProposalError(CHANGED)
    action = _still_possible(tx, desk_id, row, now) if row["kind"] == "reply" else None
    claimed = tx.run(
        "UPDATE proposals SET state = 'approved' WHERE id = ? AND desk_id = ? AND state = 'open' AND "
        "digest = ?",
        proposal_id,
        desk_id,
        exact,
    )
    if claimed != 1:
        raise ProposalError(USED)
    _tell(tx, row, now, "approve", "You approved exactly this.", "you", exact)
    if row["kind"] == "site_change":
        if not site_reader.carry_out(tx, desk_id, row, now):
            raise ProposalError(NOT_POSSIBLE)
    elif row["kind"] == "post":
        _publish(tx, desk_id, row, exact, now)
    else:
        _send(tx, desk_id, row, action, now)
    advice.from_edit(tx, row, now)
    note("proposal_carried_out", kind=row["kind"], with_action=action is not None)


def _still_possible(tx: Tx, desk_id: str, row: Row, now: datetime) -> Action | None:
    """The reply's action, checked again against the order as it is now."""
    action = loaded(row["action"])
    if action is not None:
        order = order_of(tx, desk_id, action.order, row["recipient"])
        if order is None or problem(action, [order], asked=None, today=shop_today(now)):
            raise ProposalError(NOT_POSSIBLE)
    return action


def _send(tx: Tx, desk_id: str, row: Row, action: Action | None, now: datetime) -> None:
    """Do the action, then put the approved reply in the customer's inbox."""
    if action is not None:
        carry_out(tx, desk_id, row["id"], action)
        _tell(tx, row, now, "act", f"{json.loads(row['action'])['label']}: done.", "code")
    tx.run(
        "INSERT INTO outbox (id, desk_id, email_id, proposal_id, digest, recipient, subject, body, sent_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        str(uuid4()), desk_id, row["email_id"], row["id"], row["digest"], row["recipient"], row["subject"],
        row["body"], stamp(now),
    )  # fmt: skip
    _tell(tx, row, now, "send", "The reply is in the customer's inbox (simulated).", "code")
    tx.run("UPDATE emails SET state = 'done' WHERE id = ? AND desk_id = ?", row["email_id"], desk_id)


def _publish(tx: Tx, desk_id: str, row: Row, digest: str, now: datetime) -> None:
    """Put the approved post on the made-up website, and read the page to see it there."""
    tx.run(
        "INSERT INTO site_posts (id, desk_id, title, body, published_at, proposal_id, digest) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        str(uuid4()), desk_id, row["subject"], row["body"], stamp(now), row["id"], digest,
    )  # fmt: skip
    _tell(tx, row, now, "act", "The post is on your made-up website.", "code")
    there = escape(row["subject"]) in site.answer(tx, desk_id, site.NEWS)[1]
    said = "it is there" if there else "it is not there yet"
    _tell(tx, row, now, "check", f"Read the news page: {said}.", "code")
    tx.run("UPDATE jobs SET state = 'done' WHERE desk_id = ? AND job = 'content'", desk_id)


def turn_down(tx: Tx, desk_id: str, proposal_id: str, reason: str | None, now: datetime) -> None:
    """The owner's no: the proposal is closed for good and nothing happens."""
    row = _open_one(tx, desk_id, proposal_id)
    tx.run("UPDATE proposals SET state = 'turned_down' WHERE id = ? AND desk_id = ?", proposal_id, desk_id)
    if row["kind"] == "reply":
        tx.run(
            "UPDATE emails SET state = 'turned_down' WHERE id = ? AND desk_id = ?", row["email_id"], desk_id
        )
    _tell(tx, row, now, "stop", "You turned it down. Nothing happened.", "you", reason)
    if row["kind"] == "site_change":
        tx.run(
            "UPDATE findings SET state = 'turned_down' WHERE desk_id = ? AND proposal_id = ?",
            desk_id,
            proposal_id,
        )
        site_reader.settle(tx, desk_id)
    elif row["kind"] == "post":
        tx.run("UPDATE jobs SET state = 'done' WHERE desk_id = ? AND job = 'content'", desk_id)
    advice.from_refusal(tx, row, reason, now)
