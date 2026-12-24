"""The only way out: a proposal, and the owner's yes to its exact text.

A proposal is bound to the SHA-256 of its recipient, subject, body and action. An
edit makes a new digest. :func:`approve` takes the digest the person saw, uses the
proposal up, does the action and puts the reply in the simulated inbox, all in one
transaction. Nothing else in this app writes to ``outbox`` or changes an order, and
the database itself refuses both without an approved proposal (``store``).
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime
from uuid import uuid4

from desk.actions import Action, carry_out, dumped, loaded, order_of, problem, shop_today
from desk.log import note
from desk.store import Row, Tx, stamp

UNKNOWN = "proposal.unknown"
CHANGED = "proposal.changed"
USED = "proposal.used"
NOT_POSSIBLE = "proposal.not_possible"  # the order changed since, so the action no longer fits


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
    digest = digest_of(row["recipient"], row["subject"], body, row["action"])
    tx.run(
        "UPDATE proposals SET body = ?, digest = ? WHERE id = ? AND desk_id = ?",
        body,
        digest,
        proposal_id,
        desk_id,
    )
    tx.step(
        desk_id,
        row["email_id"],
        now,
        "wait",
        "You changed the reply. The new text waits for your yes.",
        by="you",
    )
    return _open_one(tx, desk_id, proposal_id)


def approve(tx: Tx, desk_id: str, proposal_id: str, digest: str, now: datetime) -> None:
    """Use up the owner's yes to exactly this text: do the action, then put the reply in the inbox."""
    row = _open_one(tx, desk_id, proposal_id)
    exact = digest_of(row["recipient"], row["subject"], row["body"], row["action"])
    if not (hmac.compare_digest(digest.encode(), exact.encode()) and row["digest"] == exact):
        raise ProposalError(CHANGED)
    action = loaded(row["action"])
    if action is not None:
        order = order_of(tx, desk_id, action.order, row["recipient"])
        if order is None or problem(action, [order], asked=None, today=shop_today(now)):
            raise ProposalError(NOT_POSSIBLE)
    claimed = tx.run(
        "UPDATE proposals SET state = 'approved' WHERE id = ? AND desk_id = ? AND state = 'open' AND "
        "digest = ?",
        proposal_id,
        desk_id,
        exact,
    )
    if claimed != 1:
        raise ProposalError(USED)
    email_id = row["email_id"]
    tx.step(desk_id, email_id, now, "approve", "You approved exactly this text.", by="you", detail=exact)
    if action is not None:
        carry_out(tx, desk_id, proposal_id, action)
        tx.step(desk_id, email_id, now, "act", f"{json.loads(row['action'])['label']}: done.", by="code")
    tx.run(
        "INSERT INTO outbox (id, desk_id, email_id, proposal_id, digest, recipient, subject, body, sent_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        str(uuid4()), desk_id, email_id, proposal_id, exact, row["recipient"], row["subject"], row["body"],
        stamp(now),
    )  # fmt: skip
    tx.step(desk_id, email_id, now, "send", "The reply is in the customer's inbox (simulated).", by="code")
    tx.run("UPDATE emails SET state = 'done' WHERE id = ? AND desk_id = ?", email_id, desk_id)
    note("proposal_carried_out", with_action=action is not None)


def turn_down(tx: Tx, desk_id: str, proposal_id: str, reason: str | None, now: datetime) -> None:
    """The owner's no: the proposal is closed for good and nothing is sent."""
    row = _open_one(tx, desk_id, proposal_id)
    tx.run("UPDATE proposals SET state = 'turned_down' WHERE id = ? AND desk_id = ?", proposal_id, desk_id)
    tx.run("UPDATE emails SET state = 'turned_down' WHERE id = ? AND desk_id = ?", row["email_id"], desk_id)
    tx.step(
        desk_id,
        row["email_id"],
        now,
        "stop",
        "You turned the reply down. Nothing was sent.",
        by="you",
        detail=reason,
    )
