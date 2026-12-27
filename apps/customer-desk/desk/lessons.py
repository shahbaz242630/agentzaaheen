"""What the owner taught about a sender: "emails from this sender are not important".

What their corrections teach about writing is in ``advice``; both are kept, accepted and switched off here.

Code counts the owner's marks; at the third from one sender it proposes a lesson with
those emails as evidence. Only the owner makes it active. An active lesson can only
turn L0, L1 and L2 into "no reply needed": it is asked after the email got its class,
and :func:`applies` refuses L3 and L4, so a lesson never hides anything serious.
"""

from __future__ import annotations

import json
from datetime import datetime
from uuid import uuid4

from agentzaaheen.core.sdk.email_triage import MailClass
from agentzaaheen.core.sdk.injection import injection_signs
from desk import seed
from desk.store import Row, Tx, strings
from desk.words import links_named

MARKS_NEEDED = 3
UNKNOWN = "lesson.unknown"
EMAIL_UNKNOWN = "email.unknown"
EMAIL_BUSY = "email.busy"
EMAIL_NOT_YOURS = "email.not_waiting"  # it was not left to the owner


class LessonError(Exception):
    """The mark or the change was not possible. ``code`` says why."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def applies(level: MailClass) -> bool:
    """Whether a lesson may touch an email of this class: never L3 or L4."""
    return level.rank < MailClass.L3.rank


def active_for(tx: Tx, desk_id: str, sender: str, level: MailClass) -> Row | None:
    """The active lesson about this sender, when its class allows one."""
    if not applies(level):
        return None
    return tx.one(
        "SELECT * FROM lessons WHERE desk_id = ? AND sender = ? AND state = 'active'", desk_id, sender.lower()
    )


def mark(tx: Tx, desk_id: str, email_id: str, now: datetime) -> None:
    """The owner marks one email "Not important"; the third from a sender proposes a lesson."""
    email = tx.one("SELECT * FROM emails WHERE id = ? AND desk_id = ?", email_id, desk_id)
    if email is None:
        raise LessonError(EMAIL_UNKNOWN)
    if email["state"] == "working":
        raise LessonError(EMAIL_BUSY)
    if email["not_important"]:
        return
    tx.run("UPDATE emails SET not_important = 1 WHERE id = ? AND desk_id = ?", email_id, desk_id)
    serious = email["level"] in {"L3", "L4"}
    if not serious and email["state"] in {"new", "needs_approval", "needs_owner", "failed"}:
        tx.run(
            "UPDATE proposals SET state = 'turned_down' WHERE email_id = ? AND desk_id = ? "
            "AND state = 'open'",
            email_id,
            desk_id,
        )
        tx.run("UPDATE emails SET state = 'no_reply' WHERE id = ? AND desk_id = ?", email_id, desk_id)
    tx.history(desk_id, now, "you", f'You marked "{email["subject"][:80]}" as not important.')
    _maybe_propose(tx, desk_id, email["sender"].lower(), email["from_name"], now)


MAX_LESSON, FEWEST_WORDS = 300, 3  # characters and words of a lesson the owner writes, for every business


def shape_problem(said: str) -> str | None:
    """Why words of the owner's own may be no lesson whatever it is about, as the page's code, or ``None``."""
    if len(said) > MAX_LESSON:
        return "lesson.too_long"
    if len(said.split()) < FEWEST_WORDS:
        return "lesson.too_short"
    if links_named(said):
        return "lesson.link"
    return "lesson.orders_an_ai" if injection_signs(said) else None


def handled(tx: Tx, desk_id: str, email_id: str, now: datetime) -> None:
    """The owner dealt with an email that was left to them. Nothing is sent, and it teaches nothing."""
    email = tx.one("SELECT state FROM emails WHERE id = ? AND desk_id = ?", email_id, desk_id)
    if email is None:
        raise LessonError(EMAIL_UNKNOWN)
    if email["state"] != "needs_owner":
        raise LessonError(EMAIL_BUSY if email["state"] == "working" else EMAIL_NOT_YOURS)
    tx.run("UPDATE emails SET state = 'handled' WHERE id = ? AND desk_id = ?", email_id, desk_id)
    tx.step(desk_id, email_id, now, "decide", "You handled this one yourself. Nothing was sent.", by="you")


def _maybe_propose(tx: Tx, desk_id: str, sender: str, name: str, now: datetime) -> None:
    marked = tx.all(
        "SELECT subject FROM emails WHERE desk_id = ? AND lower(sender) = ? AND not_important = 1 "
        "AND (level IS NULL OR level IN ('L0', 'L1', 'L2')) ORDER BY place",
        desk_id,
        sender,
    )
    known = tx.one("SELECT id FROM lessons WHERE desk_id = ? AND sender = ?", desk_id, sender)
    if len(marked) < MARKS_NEEDED or known is not None:
        return
    evidence = [row["subject"] for row in marked]
    text = f"Emails from {name} ({sender}) are not important: no reply is needed, unless one is serious."
    insert(tx, desk_id, sender, text, evidence)
    tx.history(
        desk_id, now, "agent", f"You marked {len(evidence)} emails from {name}, so I propose a lesson."
    )


def insert(tx: Tx, desk_id: str, about: str, text: str, evidence: list[str]) -> None:
    """Propose one lesson. ``about``: a sender's address, or what ``advice`` calls a kind of correction."""
    tx.run(
        "INSERT INTO lessons (id, desk_id, sender, text, evidence) VALUES (?, ?, ?, ?, ?)",
        str(uuid4()), desk_id, about, text, json.dumps(evidence),
    )  # fmt: skip


def set_state(tx: Tx, desk_id: str, lesson_id: str, state: str, now: datetime) -> None:
    """The owner accepts a lesson or switches it off.

    The first time the lesson about the sample offers is accepted, one more offer from that sender
    arrives, so the visitor can see the lesson at work.
    """
    row = tx.one("SELECT * FROM lessons WHERE id = ? AND desk_id = ?", lesson_id, desk_id)
    if row is None:
        raise LessonError(UNKNOWN)
    if row["state"] == state:
        return
    tx.run("UPDATE lessons SET state = ? WHERE id = ? AND desk_id = ?", state, lesson_id, desk_id)
    said = "accepted this lesson" if state == "active" else "switched this lesson off"
    if row["state"] == "proposed" and state == "off":
        said = "set this lesson aside"
    tx.history(desk_id, now, "you", f"You {said}: {row['text']}")
    offer = seed.NEXT_OFFER
    here = tx.one(
        "SELECT id FROM emails WHERE desk_id = ? AND subject = ? AND source = 'sample'",
        desk_id,
        offer.subject,
    )
    if state == "active" and row["sender"] == offer.sender and here is None:
        seed.add_email(tx, desk_id, offer, now, "sample")
        tx.history(
            desk_id, now, "code", "A new sample email arrived from the same sender. Run the agent on it."
        )


def evidence_of(row: Row) -> list[str]:
    """The subjects a lesson rests on."""
    return strings(row["evidence"])
