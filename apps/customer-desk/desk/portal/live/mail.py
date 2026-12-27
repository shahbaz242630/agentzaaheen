"""The Email tab: what needs the owner, what they marked, every recent email, reply drafts and sending.

The engine's email states are the truth; this shows them the dashboard's way. An email nobody has sorted yet
counts as high priority: until an agent or a person has looked, nobody knows that it can wait.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from pydantic import AwareDatetime, Field

from desk import approvals, board, lessons
from desk.portal import state, yes
from desk.portal.live.answers import report_words
from desk.portal.live.common import HERE, Body, Empty, Id, Json, No, Signed, options, signed
from desk.portal.live.team import made_id
from desk.rules import SHOP_ADDRESS
from desk.store import Row, Tx, stamp, strings
from desk.words import SHOP_ZONE, cleaned, links_named, orders_named, shortened
from desk.world import Mine, W

MAILBOX = "sample-mailbox"
WINDOW_DAYS, MAX_REPLY, MAX_ALL = 7, 8_000, 200
MARKS, WRITTEN = "live:marks", "live:written"
UNSORTED = "Nobody has sorted this email yet, so it counts as high until an agent or you look at it"
SENDING = (
    "You approve and send one with your yes to its exact text. In this demo it goes to the customer's "
    "made-up inbox; nothing leaves the demo."
)
SENT = "It is in the customer's made-up inbox. Nothing left this demo."
_CLOSED = frozenset({"done", "handled", "no_reply"})
_REPLY = "SELECT * FROM proposals WHERE desk_id = ? AND kind = 'reply'"


class MarkBody(Body):
    """Dealt with, or not important."""

    mark: Literal["dealt_with", "not_important"]
    lesson_id: Id | None = None


class UnmarkBody(Body):
    """Which click to take back; none named: whatever mark the email has."""

    marked_at: AwareDatetime | None = None


class UndoAll(Body):
    """The moment of the press to take back."""

    marked_at: AwareDatetime


class AllBody(Body):
    """Mark every waiting email that came up to this moment."""

    mark: Literal["not_important"]
    before: AwareDatetime


class SignedAll(Signed, AllBody):
    """The same, with its yes."""


class ReplyBody(Body):
    """A reply in the owner's own words. Its length is checked with the page's own code."""

    body: str = Field(max_length=20_000)


# ---- what an email is to the dashboard


def _marks(tx: Tx, desk_id: str) -> dict[str, Json]:
    kept: dict[str, Json] = state.read(tx, desk_id, MARKS) or {}
    return kept


def _all(tx: Tx, desk_id: str) -> list[Row]:
    return list(
        tx.all("SELECT * FROM emails WHERE desk_id = ? ORDER BY received_at DESC, place DESC", desk_id)
    )


def _one(tx: Tx, desk_id: str, email_id: str) -> Row:
    row = tx.one("SELECT * FROM emails WHERE id = ? AND desk_id = ?", email_id, desk_id)
    if row is None:
        raise HTTPException(404, "email_marks.unknown")
    return row


def _needs(row: Row) -> tuple[str, list[str]] | None:
    """The class and the reasons of an email that waits for a person, else ``None``."""
    if row["state"] in _CLOSED or row["state"] in {"working", "needs_approval"}:
        return None  # with a reply ready it waits on the Proposals tab, and is counted there alone
    if row["level"] is None:
        return "L3", [UNSORTED]
    why = strings(row["why"]) or ["An agent left it to you"]
    if row["level"] in {"L3", "L4"}:
        return str(row["level"]), why
    return ("L3", why) if row["state"] in {"needs_owner", "failed"} else None


def waiting(tx: Tx, desk_id: str) -> Json:
    """How many emails wait for a person (``EmailsWaiting``)."""
    found = [need for row in _all(tx, desk_id) if (need := _needs(row)) is not None]
    return {"waiting": len(found), "severe": sum(level == "L4" for level, _ in found)}


def not_theirs(tx: Tx, row: Row) -> list[str]:
    """What the owner should know when somebody asks about another person's order."""
    if row["level"] is None:  # no agent looked at it yet
        return []
    asked = sorted(orders_named(f"{row['subject']}\n{row['body']}"))
    found = [
        number
        for number in asked
        if tx.one(
            "SELECT number FROM orders WHERE desk_id = ? AND number = ? AND owner != ?",
            row["desk_id"], number, row["sender"].lower(),
        )
    ]  # fmt: skip
    return [f"Order {number} belongs to another address, so the agent was not shown it" for number in found]


def _why(tx: Tx, row: Row) -> list[str]:
    return [*not_theirs(tx, row), *(reason.rstrip(".") for reason in strings(row["why"]))]


def _sender(row: Row) -> str:
    return f"{row['from_name']} <{row['sender']}>"


def _can_reply(row: Row) -> bool:
    return row["state"] not in {"working", "done"}


def _today(row: Row, now: datetime) -> bool:
    came = datetime.fromisoformat(row["received_at"])
    return came.astimezone(SHOP_ZONE).date() == now.astimezone(SHOP_ZONE).date()


def _suggestion(tx: Tx, desk_id: str, row: Row) -> Json | None:
    """An accepted lesson about this sender: only a hint on an email nobody sorted yet."""
    if row["level"] is not None:
        return None
    lesson = tx.one(
        "SELECT * FROM lessons WHERE desk_id = ? AND sender = ? AND state = 'active'",
        desk_id, row["sender"].lower(),
    )  # fmt: skip
    return None if lesson is None else {"lesson_id": lesson["id"], "count": len(lessons.evidence_of(lesson))}


def needs_you(  # noqa: PLR0913  # what came of a click, each named
    tx: Tx, desk_id: str, now: datetime, *, marked: int = 0, unmarked: int = 0, at: str | None = None
) -> Json:
    """The list of what waits for the owner (``NeedsYou``), severe first."""
    found = [(row, *need) for row in _all(tx, desk_id) if (need := _needs(row)) is not None]
    found.sort(key=lambda one: one[1] != "L4")
    severe = sum(level == "L4" for _, level, _ in found)
    return {
        "may_read": True, "may_mark": True, "may_write": True, "window_days": WINDOW_DAYS,
        "waiting_today": sum(_today(row, now) for row, _, _ in found),
        "severe_today": sum(_today(row, now) for row, level, _ in found if level == "L4"),
        "total": len(found),
        "rows": [
            {
                "id": row["id"], "mail_class": level, "received_at": row["received_at"],
                "sender": _sender(row), "subject": row["subject"],
                "why": list(dict.fromkeys([*not_theirs(tx, row), *(reason.rstrip(".") for reason in why)])),
                "repeats": 1,
                "provider": None, "open_url": None, "mailbox": SHOP_ADDRESS, "shared": False,
                "shared_reply": False, "reply_ready": _can_reply(row),
                "suggestion": _suggestion(tx, desk_id, row),
            }
            for row, level, why in found
        ],
        "marked": marked, "unmarked": unmarked, "marked_at": at if marked else None, "may_mark_all": True,
        "all_waiting": {
            "as_of": stamp(now), "total": len(found), "recent": len(found), "older": 0, "severe": severe,
            "limit": MAX_ALL,
        },
    }  # fmt: skip


def _recent(tx: Tx, desk_id: str) -> Json:
    marks, rows = _marks(tx, desk_id), _all(tx, desk_id)
    return {
        "may_read": True, "may_write": True, "window_days": WINDOW_DAYS, "total": len(rows),
        "rows": [
            {
                "id": row["id"], "mail_class": row["level"], "received_at": row["received_at"],
                "sender": _sender(row), "subject": row["subject"],
                "mark": marks[row["id"]]["mark"] if row["id"] in marks else None, "provider": None,
                "open_url": None, "mailbox": SHOP_ADDRESS, "shared": False, "shared_reply": False,
                "reply_ready": _can_reply(row),
            }
            for row in rows
        ],
    }  # fmt: skip


def _marked(tx: Tx, desk_id: str) -> Json:
    marks = _marks(tx, desk_id)
    rows = [row for row in _all(tx, desk_id) if row["id"] in marks]
    rows.sort(key=lambda row: str(marks[row["id"]]["at"]), reverse=True)
    return {
        "may_read": True, "may_mark": True, "may_write": True, "window_days": WINDOW_DAYS, "total": len(rows),
        "rows": [
            {
                "id": row["id"], "mail_class": marks[row["id"]]["level"], "received_at": row["received_at"],
                "sender": _sender(row), "subject": row["subject"], "mark": marks[row["id"]]["mark"],
                "marked_by": "You", "marked_at": marks[row["id"]]["at"], "repeats": 1,
                "mailbox": SHOP_ADDRESS, "shared": False, "reply_ready": _can_reply(row),
            }
            for row in rows
        ],
    }  # fmt: skip


# ---- marking and taking a mark back


def _mark(tx: Tx, desk_id: str, row: Row, how: str, now: datetime) -> None:
    """One mark, through the engine where it has the step, with what is needed to take it back."""
    need = _needs(row)
    was = row["state"]
    if how == "not_important":
        lessons.mark(tx, desk_id, row["id"], now)
        after = tx.one("SELECT state FROM emails WHERE id = ?", row["id"])
        if after is not None and after["state"] not in _CLOSED:  # the engine keeps a serious one open
            _close(tx, desk_id, row, now)
    elif was == "needs_owner":
        lessons.handled(tx, desk_id, row["id"], now)
    else:
        _close(tx, desk_id, row, now)
    marks = {
        **_marks(tx, desk_id),
        row["id"]: {
            "mark": how,
            "at": stamp(now),
            "was": was,
            "level": need[0] if need else row["level"] or "L3",
        },
    }
    state.keep(tx, desk_id, MARKS, marks)


def _close(tx: Tx, desk_id: str, row: Row, now: datetime) -> None:
    """The owner looks after an email themselves; a reply that waited for it is turned down."""
    for offer in tx.all(f"{_REPLY} AND email_id = ? AND state = 'open'", desk_id, row["id"]):
        approvals.turn_down(tx, desk_id, offer["id"], None, now)
    tx.run("UPDATE emails SET state = 'handled' WHERE id = ? AND desk_id = ?", row["id"], desk_id)
    tx.step(
        desk_id, row["id"], now, "decide", "You look after this one yourself. Nothing was sent.", by="you"
    )


def _unmark(tx: Tx, desk_id: str, now: datetime, fits: Callable[[str, Json], bool]) -> int:
    """Take marks back: the emails wait again. A reply that was turned down with one does not come back."""
    marks = _marks(tx, desk_id)
    gone = [email_id for email_id, mark in marks.items() if fits(email_id, mark)]
    for email_id in gone:
        was = marks[email_id]["was"]
        tx.run(
            "UPDATE emails SET state = ?, not_important = 0 WHERE id = ? AND desk_id = ? AND state IN "
            "('handled', 'no_reply')",
            "needs_owner" if was == "needs_approval" else was, email_id, desk_id,
        )  # fmt: skip
    if gone:
        state.keep(tx, desk_id, MARKS, {key: mark for key, mark in marks.items() if key not in gone})
        tx.history(desk_id, now, "you", f"You took back your mark on {len(gone)} email(s).")
    return len(gone)


def _mark_routes(app: FastAPI) -> None:
    @app.get(HERE + "/emails/{email_id}/text")
    async def text(email_id: str, mine: Mine, world: W) -> dict[str, str]:
        with world.store.tx() as tx:
            row = tx.one("SELECT body FROM emails WHERE id = ? AND desk_id = ?", email_id, mine)
        if row is None:
            raise HTTPException(404, "email.unknown")
        return {"text": row["body"]}

    @app.post(f"{HERE}/emails/needs-you/read")
    async def needs(body: Empty, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            return needs_you(tx, mine, world.clock())

    @app.post(f"{HERE}/emails/recent/read")
    async def recent(body: Empty, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            return _recent(tx, mine)

    @app.post(f"{HERE}/emails/marked/read")
    async def marked(body: Empty, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            return _marked(tx, mine)

    @app.post(f"{HERE}/emails/mark-all/options")
    async def all_yes(body: AllBody, mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            count = len(_up_to(tx, mine, body.before))
            says = f"Mark {count} waiting email(s) as not important?"
            return options(tx, mine, world.clock(), action="mark-all", about=stamp(body.before), says=says)

    @app.post(f"{HERE}/emails/mark-all")
    async def mark_all(body: SignedAll, mine: Mine, world: W) -> Json:
        now = world.clock()
        with world.store.tx() as tx:
            signed(tx, mine, now, action="mark-all", about=stamp(body.before), credential=body.credential,
                   failed="email_marks.passkey_failed")  # fmt: skip
            rows = _up_to(tx, mine, body.before)
            for row in rows:
                _mark(tx, mine, row, "not_important", now)
            page = needs_you(tx, mine, now, marked=len(rows), at=stamp(now))
            return {"page": page, "marked": len(rows), "marked_at": page["marked_at"], "remaining": 0}

    @app.post(f"{HERE}/emails/mark-all/undo")
    async def undo_all(body: UndoAll, mine: Mine, world: W) -> Json:
        now, at = world.clock(), body.marked_at
        with world.store.tx() as tx:
            count = _unmark(tx, mine, now, lambda _, mark: datetime.fromisoformat(mark["at"]) == at)
            return needs_you(tx, mine, now, unmarked=count)

    @app.post(HERE + "/emails/{email_id}/mark")
    async def mark(email_id: str, body: MarkBody, mine: Mine, world: W) -> Json:
        now = world.clock()
        with world.store.tx() as tx:
            row = _one(tx, mine, email_id)
            if _needs(row) is None and row["state"] != "needs_approval":
                return needs_you(tx, mine, now)
            _mark(tx, mine, row, body.mark, now)
            return needs_you(tx, mine, now, marked=1, at=stamp(now))

    @app.post(HERE + "/emails/{email_id}/unmark")
    async def unmark(email_id: str, body: UnmarkBody, mine: Mine, world: W) -> Json:
        now, at = world.clock(), body.marked_at

        def this(marked_id: str, mark: Json) -> bool:
            return marked_id == email_id and (at is None or datetime.fromisoformat(mark["at"]) == at)

        with world.store.tx() as tx:
            _one(tx, mine, email_id)
            return needs_you(tx, mine, now, unmarked=_unmark(tx, mine, now, this))

    @app.get(f"{HERE}/emails-waiting")
    async def counts(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            return waiting(tx, mine)


def _up_to(tx: Tx, desk_id: str, before: datetime) -> list[Row]:
    """The waiting emails that came up to a moment."""
    return [
        row
        for row in _all(tx, desk_id)
        if _needs(row) is not None
        and datetime.fromisoformat(row["received_at"]) - timedelta(seconds=1) <= before
    ]


# ---- drafts and sending


def _written(tx: Tx, desk_id: str) -> dict[str, str]:
    """Which drafts a person wrote or changed: ``written`` or ``edited`` by proposal id."""
    kept: dict[str, str] = state.read(tx, desk_id, WRITTEN) or {}
    return kept


def _note_hand(tx: Tx, desk_id: str, proposal_id: str, how: str) -> None:
    still = {row["id"] for row in tx.all(f"{_REPLY} AND state = 'open'", desk_id)}
    kept = {key: value for key, value in _written(tx, desk_id).items() if key in still}
    state.keep(
        tx, desk_id, WRITTEN, {**kept, proposal_id: "written" if kept.get(proposal_id) == "written" else how}
    )


def _with_it(offer: Row) -> str:
    """What is done with the reply, such as a new delivery day; empty for a reply alone."""
    return "" if offer["action"] is None else str(json.loads(offer["action"])["label"])


def _objection(tx: Tx, offer: Row, hand: str | None) -> list[str]:
    """What the Board still had against this reply, as long as the words are the agent's own."""
    said = None if hand else board.objection(tx, offer["id"])
    return [] if said is None else [f"The Board is not satisfied with this reply: {said.rstrip('.')}"]


def _draft(tx: Tx, offer: Row, hand: str | None) -> Json:
    email = tx.one("SELECT * FROM emails WHERE id = ?", offer["email_id"])
    step = tx.one(
        "SELECT MAX(at) AS at FROM steps WHERE email_id = ? AND kind IN ('draft', 'wait')", offer["email_id"]
    )
    also = _with_it(offer)
    return {
        "id": _shown_id(tx, offer), "created_at": None if step is None else step["at"],
        "to": f"{offer['recipient']} · with it, after your yes: {also}" if also else offer["recipient"],
        "body": offer["body"], "edited_by": "You" if hand == "edited" else None,
        "written_by": "You" if hand == "written" else None, "tainted": hand is None, "held": False,
        "leak_hits": [],
        "email": None if email is None else {
            "id": email["id"], "received_at": email["received_at"], "sender": _sender(email),
            "subject": email["subject"], "body": email["body"], "attachments": 0,
            "mail_class": email["level"], "category": email["category"] or None,
                "rule_ids": [*_objection(tx, offer, hand), *_why(tx, email)],

            "connector": MAILBOX, "shared": False,
        },
    }  # fmt: skip


def _open(tx: Tx, desk_id: str) -> list[Row]:
    return list(tx.all(f"{_REPLY} AND state = 'open' ORDER BY rowid DESC", desk_id))


def drafts(tx: Tx, desk_id: str, *, whole: bool = True) -> Json:
    """The reply drafts (``EmailDrafts``); without ``whole`` only their number."""
    rows, hands = _open(tx, desk_id), _written(tx, desk_id)
    return {
        "waiting": len(rows), "may_read": whole, "sending": SENDING,
        "drafts": [_draft(tx, row, hands.get(row["id"])) for row in rows] if whole else [],
        "name_check": True if whole else None, "names": "ready" if whole else None, "no_names_at": None,
    }  # fmt: skip


def sends(tx: Tx, desk_id: str) -> Json:
    """The newest sends (``EmailSends``), from the made-up outbox."""
    rows = tx.all(
        "SELECT o.*, e.from_name FROM outbox o JOIN emails e ON e.id = o.email_id WHERE o.desk_id = ? "
        "ORDER BY o.rowid DESC LIMIT 20",
        desk_id,
    )
    return {
        "may_read": True, "senders": {MAILBOX: True}, "shared_senders": {},
        "sends": [
            {
                "action_id": row["id"], "connector": MAILBOX, "email_id": row["email_id"], "state": "sent",
                "reached": "yes", "code": None,
                "says": f"To {row['from_name']}: “{shortened(row['subject'], 80)}”. {SENT}",
                "approved_at": row["sent_at"],
                "finished_at": row["sent_at"],
            }
            for row in rows
        ],
    }  # fmt: skip


def _reply_text(body: str) -> str:
    """The owner's words, or the page's code for what a reply may not hold."""
    text = cleaned(body).strip()
    if not text:
        raise HTTPException(422, "email.empty_draft")
    if len(text) > MAX_REPLY:
        raise HTTPException(422, "email.draft_too_long")
    if links_named(text):
        raise HTTPException(422, "email.link_not_allowed")
    if "<" in text and ">" in text:
        raise HTTPException(422, "email.not_plain_text")
    return text


def _shown_id(tx: Tx, offer: Row) -> str:
    """The id a draft has on the page. One that was changed is a new draft there, as in the real app."""
    changed = tx.one("SELECT 1 FROM drafts_before_edit WHERE proposal_id = ?", offer["id"])
    return str(offer["id"]) if changed is None else made_id(offer["id"], f"draft/{offer['digest']}")


def _reply(tx: Tx, desk_id: str, shown_id: str) -> Row:
    """An open reply of this desk; the other kinds of proposal have their own address."""
    for row in _open(tx, desk_id):
        if _shown_id(tx, row) == shown_id:
            return row
    if tx.one(f"{_REPLY} AND id = ?", desk_id, shown_id) is None:
        raise HTTPException(404, "email_draft.unknown")
    raise HTTPException(409, "email_draft.already_decided")  # answered, or replaced by a changed one


def _stepped(tx: Tx, desk_id: str, verdict: str) -> Json:
    return {"verdict": verdict, "detail": None, "page": drafts(tx, desk_id)}


def _draft_routes(app: FastAPI) -> None:
    @app.get(f"{HERE}/email-drafts")
    async def count(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            return drafts(tx, mine, whole=False)

    @app.post(f"{HERE}/email-drafts/read")
    async def read(body: Empty, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            return drafts(tx, mine)

    @app.post(HERE + "/email-drafts/{proposal_id}/edit")
    async def edit(proposal_id: str, body: ReplyBody, mine: Mine, world: W) -> Json:
        text = _reply_text(body.body)
        with world.store.tx() as tx:
            offer = _reply(tx, mine, proposal_id)
            approvals.edit(tx, mine, offer["id"], text, world.clock())
            _note_hand(tx, mine, offer["id"], "edited")
            return _stepped(tx, mine, "email_draft.edited")

    @app.post(HERE + "/email-drafts/{proposal_id}/reject")
    async def reject(proposal_id: str, body: No, mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            offer = _reply(tx, mine, proposal_id)
            approvals.turn_down(tx, mine, offer["id"], body.why, world.clock())
            return _stepped(tx, mine, "email_draft.rejected")

    @app.post(HERE + "/email-drafts/{proposal_id}/copied")
    async def copied(proposal_id: str, body: Empty, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            _reply(tx, mine, proposal_id)
            return _stepped(tx, mine, "email_draft.copied")

    @app.post(HERE + "/emails/{email_id}/reply-draft")
    async def write(email_id: str, body: ReplyBody, mine: Mine, world: W) -> Json:
        text, now = _reply_text(body.body), world.clock()
        with world.store.tx() as tx:
            row = tx.one("SELECT * FROM emails WHERE id = ? AND desk_id = ?", email_id, mine)
            if row is None:
                raise HTTPException(404, "email_draft.email_gone")
            if not _can_reply(row):
                raise HTTPException(409, "email_draft.already_decided")
            there = tx.one(f"{_REPLY} AND email_id = ? AND state = 'open'", mine, email_id)
            if there is not None:
                approvals.edit(tx, mine, there["id"], text, now)
                _note_hand(tx, mine, there["id"], "edited")
            else:
                made = approvals.propose(tx, mine, row, body=text, action=None, label=None, facts=[])
                tx.run(
                    "UPDATE emails SET state = 'needs_approval' WHERE id = ? AND desk_id = ?", email_id, mine
                )
                tx.step(mine, email_id, now, "wait", "You wrote a reply. It waits for your yes.", by="you")
                _note_hand(tx, mine, made, "written")
                marks = _marks(tx, mine)
                if marks.pop(email_id, None) is not None:
                    state.keep(tx, mine, MARKS, marks)
            return _stepped(tx, mine, "email_draft.written")


def _send_routes(app: FastAPI) -> None:
    def about(offer: Row) -> list[str]:
        return [offer["id"], offer["digest"]]  # the digest names recipient, subject, words and action

    @app.post(f"{HERE}/email-sends/read")
    async def sent(body: Empty, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            return sends(tx, mine)

    @app.post(HERE + "/email-drafts/{proposal_id}/send/options")
    async def send_yes(proposal_id: str, body: Empty, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            offer = _reply(tx, mine, proposal_id)
            also = _with_it(offer)
            says = (
                f"Send exactly this reply to {offer['recipient']}{f', and do this: {also}' if also else ''}?"
            )
            asked = yes.ask(tx, mine, world.clock(), action="send", about=about(offer), says=says)
            return {"ready": True, "options": asked, "code": None, "says": None}

    @app.post(HERE + "/email-drafts/{proposal_id}/send")
    async def send(proposal_id: str, body: Signed, mine: Mine, world: W) -> Json:
        now = world.clock()

        def said(code: str, says: str, *, ok: bool = False) -> Json:
            with world.store.tx() as tx:
                reached = "yes" if ok else "no"
                return {"sent": ok, "code": code, "says": says, "reached": reached, "sends": sends(tx, mine)}

        try:
            with world.store.tx() as tx:
                offer = _reply(tx, mine, proposal_id)
                signed(tx, mine, now, action="send", about=about(offer), credential=body.credential,
                       failed="email_send.passkey_failed")  # fmt: skip
                approvals.approve(tx, mine, offer["id"], offer["digest"], now)
        except approvals.ProposalError as exc:
            changed = (
                "The order changed since the reply was written, so nothing was sent. Ask for a new reply."
            )
            return said(exc.code, changed)
        except HTTPException as exc:
            if exc.detail != "email_send.passkey_failed":
                raise
            return said(
                str(exc.detail), "Your yes did not fit this exact reply any more, so nothing was sent."
            )
        return said("email_send.sent", f"Sent. {SENT}", ok=True)


# ---- the smaller parts of the tab


def _other_routes(app: FastAPI) -> None:
    @app.post(f"{HERE}/emails/shared/read")
    async def shared(body: Empty, mine: Mine) -> Json:
        del body, mine
        return {"may_read": True, "may_change": False, "limit": 5, "connections": []}

    @app.post(f"{HERE}/email-settings/read")
    async def settings(body: Empty, mine: Mine) -> Json:
        del body, mine
        return {
            "may_read": True, "may_change": False, "vip_senders": [],
            "routine_categories": ["how_to", "thanks"], "languages": ["en", "ar"],
            "routine_choices": ["how_to", "thanks"], "changed_at": None,
        }  # fmt: skip

    @app.post(f"{HERE}/email-retriage/read")
    async def again(body: Empty, mine: Mine) -> Json:
        del body, mine
        return {"may_read": True, "may_ask": False, "unread": 0, "asked": 0, "marked": 0}

    @app.get(f"{HERE}/board/email-reports")
    async def report_counts(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            return {"messages": _reports(tx, mine)}

    @app.post(f"{HERE}/board/email-reports/read")
    async def reports(body: Empty, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            return {"messages": _reports(tx, mine)}


def _reports(tx: Tx, desk_id: str) -> list[Json]:
    row = tx.one("SELECT data FROM reports WHERE desk_id = ?", desk_id)
    if row is None:
        return []
    data: dict[str, Any] = json.loads(row["data"])
    made = made_id(desk_id, f"email-report/{data['at']}")
    return [{
        "id": made, "author": "email-report", "role": None, "kind": "discussion",
        "body": report_words(data).replace("**", ""), "posted_at": data["at"], "channel": "project",
        "thread_id": made, "answers": False, "thread_closed": False, "customer_side": True,
    }]  # fmt: skip


def register(app: FastAPI) -> None:
    """Every route of the Email tab."""
    _mark_routes(app)
    _draft_routes(app)
    _send_routes(app)
    _other_routes(app)
