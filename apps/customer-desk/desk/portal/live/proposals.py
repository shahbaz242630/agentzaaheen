"""The Proposals tab: website fixes and the post that wait for a yes, and what the agents learned."""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from fastapi import FastAPI, HTTPException, Response
from pydantic import Field

from desk import advice, approvals, lessons, site
from desk.portal import state, yes
from desk.portal.live import notes
from desk.portal.live.common import HERE, Body, Empty, Id, Json, No, Signed, signed
from desk.portal.live.mail import MARKS
from desk.portal.live.notes import DECIDED
from desk.portal.live.roles import BY_JOB, Worker
from desk.portal.live.team import agent_id, made_id
from desk.store import Row, Tx, stamp
from desk.words import cleaned
from desk.world import Mine, W

SET_ASIDE = "live:lessons-aside"
SITE = "the made-up website"
MOST_LESSONS = 20
TAUGHT = ":taught:"
# Who can be taught: the two agents that write, and what each writes.
PUPILS: dict[str, tuple[Worker, advice.About]] = {
    f"role:{BY_JOB['inbox'].role}": (BY_JOB["inbox"], "reply"),
    f"role:{BY_JOB['content'].role}": (BY_JOB["content"], "post"),
}
_STATUS = {"open": "proposed", "approved": "sent", "turned_down": "rejected"}
_OTHERS = "SELECT * FROM proposals WHERE desk_id = ? AND kind != 'reply'"


class AcceptBody(Signed):
    """Accept a lesson, perhaps in the owner's own words."""

    text: str | None = Field(default=None, max_length=2_000)


class TeachBody(Body):
    """One sentence for the agent that writes replies, or posts."""

    applies_to: str = Field(max_length=80)
    text: str = Field(max_length=2_000)


class DismissBody(Body):
    """The email a lesson's hint was wrong about."""

    message_id: Id


# ---- the website and the post


def _what(row: Row) -> tuple[str, Json]:
    """The proposal's name and its arguments, as the owner reads them: before and after, or the whole post."""
    action = json.loads(row["action"])
    if row["kind"] == "post":
        return "Publish a post", {"page": f"News ({site.NEWS})", "title": row["subject"], "text": row["body"]}
    name = "Change a price" if action["kind"] == "price" else "Repair a link"
    shown = {"page": f"{action['title']} ({action['page']})", "why": row["body"]}
    return name, {**shown, "before": action["before"], "after": action["after"]}


def _shown(desk_id: str, row: Row, decided: dict[str, str]) -> Json:
    name, arguments = _what(row)
    worker = BY_JOB["content" if row["kind"] == "post" else "website"]
    at, status = decided.get(row["id"]), _STATUS[row["state"]]
    return {
        "id": row["id"], "run_id": made_id(desk_id, f"run/{row['id']}"), "tool": f"website.{row['kind']}",
        "server": SITE, "server_tool": name, "arguments": arguments, "status": status, "held": False,
        "tainted": False, "approved_at": at if status == "sent" else None, "finished_at": at,
        "outcome": "mcp_call.done" if status == "sent" else None,
        "created_at": row["made_at"], "reached": "yes" if status == "sent" else None,
        "agent": agent_id(desk_id, worker),
    }  # fmt: skip


def _turn(row: Row) -> tuple[bool, int]:
    """What waits comes first; there a price, then a link, then the post."""
    kinds = {"Change a price": 0, "Repair a link": 1}
    return row["state"] != "open", 0 if row["state"] != "open" else kinds.get(_what(row)[0], 2)


def listed(tx: Tx, desk_id: str) -> list[Json]:
    """What agents propose for the website (``Proposal``), what waits first.

    A fix an agent took back, because its reason was gone at the next check, is left out: nobody decided it.
    """
    decided: dict[str, str] = state.read(tx, desk_id, DECIDED) or {}
    rows = sorted(tx.all(f"{_OTHERS} ORDER BY rowid DESC LIMIT 40", desk_id), key=_turn)
    return [
        _shown(desk_id, row, decided) for row in rows if row["state"] != "turned_down" or row["id"] in decided
    ]


def _open(tx: Tx, desk_id: str, proposal_id: str) -> Row:
    row = tx.one(f"{_OTHERS} AND id = ?", desk_id, proposal_id)
    if row is None:
        raise HTTPException(404, "proposal.unknown")
    if row["state"] != "open":
        raise HTTPException(409, "proposal.already_decided")
    return row


def _note(tx: Tx, desk_id: str, proposal_id: str, now: datetime) -> None:
    kept = {**(state.read(tx, desk_id, DECIDED) or {}), proposal_id: stamp(now)}
    state.keep(tx, desk_id, DECIDED, dict(list(kept.items())[-100:]))


def _proposal_routes(app: FastAPI) -> None:
    def about(row: Row) -> list[str]:
        return [row["id"], row["digest"]]

    def answer(tx: Tx, mine: str, verdict: str, outcome: str | None = None) -> Json:
        return {"verdict": verdict, "outcome": outcome, "proposals": listed(tx, mine)}

    @app.get(f"{HERE}/proposals")
    async def every(mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            return {"proposals": listed(tx, mine)}

    @app.post(HERE + "/proposals/{proposal_id}/options")
    async def ask(proposal_id: str, body: Empty, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            row = _open(tx, mine, proposal_id)
            name, arguments = _what(row)
            says = f"{name} on {SITE}, exactly as shown: “{arguments.get('title', arguments['page'])}”?"
            if "after" in arguments:
                says = f"{name} on {arguments['page']}: from {arguments['before']} to {arguments['after']}?"
            return {
                "options": yes.ask(tx, mine, world.clock(), action="proposal", about=about(row), says=says)
            }

    @app.post(HERE + "/proposals/{proposal_id}/approve")
    async def approve(proposal_id: str, body: Signed, mine: Mine, world: W) -> Json:
        now = world.clock()
        try:
            with world.store.tx() as tx:
                row = _open(tx, mine, proposal_id)
                signed(tx, mine, now, action="proposal", about=about(row), credential=body.credential,
                       failed="proposal.passkey_failed")  # fmt: skip
                approvals.approve(tx, mine, proposal_id, row["digest"], now)
                _note(tx, mine, proposal_id, now)
                return answer(tx, mine, "proposal.sent", "mcp_call.done")
        except approvals.ProposalError:  # the page changed since: nothing was done, and it still waits
            with world.store.tx() as tx:
                return answer(tx, mine, "proposal.send_failed", "mcp_call.bad_arguments")

    @app.post(HERE + "/proposals/{proposal_id}/reject")
    async def reject(proposal_id: str, body: No, mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            _open(tx, mine, proposal_id)
            approvals.turn_down(tx, mine, proposal_id, body.why, world.clock())
            _note(tx, mine, proposal_id, world.clock())
            return answer(tx, mine, "proposal.rejected")

    @app.post(HERE + "/proposals/{proposal_id}/again")
    async def again(proposal_id: str, body: Empty, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            if tx.one(f"{_OTHERS} AND id = ?", mine, proposal_id) is None:
                raise HTTPException(404, "proposal.unknown")
        raise HTTPException(409, "proposal.not_failed")


# ---- lessons


def _aside(tx: Tx, desk_id: str) -> list[str]:
    kept: list[str] = state.read(tx, desk_id, SET_ASIDE) or []
    return kept


def _behind(tx: Tx, desk_id: str, row: Row) -> list[Row]:
    """The marked emails a lesson rests on now."""
    return list(tx.all(
        "SELECT * FROM emails WHERE desk_id = ? AND lower(sender) = ? AND not_important = 1 ORDER BY place",
        desk_id, row["sender"],
    ))  # fmt: skip


def _corrections(tx: Tx, desk_id: str, row: Row) -> list[Json]:
    """The owner's corrections behind a lesson about writing (``LessonWork``)."""
    found = []
    for one in tx.all(
        "SELECT c.*, p.body AS after, d.body AS before FROM corrections c "
        "JOIN proposals p ON p.id = c.proposal_id "
        "LEFT JOIN drafts_before_edit d ON d.proposal_id = p.id WHERE c.desk_id = ? AND c.about = ? "
        "ORDER BY c.id",
        desk_id, row["sender"],
    ):  # fmt: skip
        edited = one["evidence"].startswith("You ") and not one["evidence"].startswith("You turned it down")
        found.append({
            "kind": "edit" if edited else "reject",
            "at": notes.decided_at(tx, desk_id, one["proposal_id"]) or _opened(tx, desk_id), "by": "You",
            "before": one["before"] if edited else one["after"], "after": one["after"] if edited else None,
            "points": [one["evidence"]], "verdict": None,
        })  # fmt: skip
    return found


def _opened(tx: Tx, desk_id: str) -> str:
    row = tx.one("SELECT created_at FROM desks WHERE id = ?", desk_id)
    return "" if row is None else str(row["created_at"])


def _about_writing(tx: Tx, desk_id: str, row: Row, status: str) -> Json:
    """A lesson from the owner's edits and refusals: advice the agent reads before it writes."""
    about = row["sender"].removeprefix(advice.STYLE).partition(":")[0]
    worker, work = BY_JOB["inbox" if about == "reply" else "content"], _corrections(tx, desk_id, row)
    times = [one["at"] for one in work] or [_opened(tx, desk_id)]
    kind = f"draft.{'edited' if work and work[0]['kind'] == 'edit' else 'rejected'}"
    return {
        "id": row["id"], "kind": "person.taught" if TAUGHT in row["sender"] else kind,
        "text": row["text"], "status": status, "trust": "trusted", "evidence": len(lessons.evidence_of(row)),
        "days": len({at[:10] for at in times}), "emails": 0, "used": row["used"], "helped": 0,
        "contradicted": 0, "retire_suggested": False, "category": None, "rule_ids": None,
        "sender_domain": None, "list_id": None, "proposed_at": max(times),
        "decided_by": None if status == "candidate" else "You", "decided_at": None,
        "applies_to": f"role:{worker.role}", "applies_label": worker.title, "runs": row["used"],
    }  # fmt: skip


def _lesson(tx: Tx, desk_id: str, row: Row) -> Json:
    marks: dict[str, Any] = state.read(tx, desk_id, MARKS) or {}
    emails = _behind(tx, desk_id, row)
    times = sorted(marks[email["id"]]["at"] for email in emails if email["id"] in marks)
    status = {"proposed": "candidate", "active": "active", "off": "off"}[row["state"]]
    if row["id"] in _aside(tx, desk_id) and status == "off":
        status = "set_aside"
    if row["sender"].startswith(advice.STYLE):
        return _about_writing(tx, desk_id, row, status)
    proposed = times[-1] if times else _opened(tx, desk_id)
    return {
        "id": row["id"], "kind": "email.not_important", "text": row["text"], "status": status,
        "trust": "trusted", "evidence": len(emails), "days": max(1, len({at[:10] for at in times})),
        "emails": len(emails), "used": row["used"], "helped": row["used"], "contradicted": 0,
        "retire_suggested": False, "category": None, "rule_ids": None,
        "sender_domain": row["sender"].partition("@")[2] or None, "list_id": None, "proposed_at": proposed,
        "decided_by": None if status == "candidate" else "You", "decided_at": None, "applies_to": None,
        "applies_label": None, "runs": 0,
    }  # fmt: skip


def _one(tx: Tx, desk_id: str, lesson_id: str) -> Row:
    row = tx.one("SELECT * FROM lessons WHERE id = ? AND desk_id = ?", lesson_id, desk_id)
    if row is None:
        raise HTTPException(404, "lesson.unknown")
    return row


def learned(tx: Tx, desk_id: str) -> Json:
    """What the agents learned from the owner's marks (``Lessons``)."""
    rows = tx.all("SELECT * FROM lessons WHERE desk_id = ? ORDER BY rowid DESC", desk_id)
    return {
        "may_decide": True,
        "may_teach": True,
        "roles": [{"applies_to": who, "label": worker.title} for who, (worker, _) in PUPILS.items()],
        "lessons": [_lesson(tx, desk_id, r) for r in rows],
    }


def _names_a_customer(tx: Tx, desk_id: str, said: str) -> bool:
    """Whether it holds the name of somebody who wrote in: the whole name, or a part written as a name."""
    names = {row["from_name"] for row in tx.all("SELECT from_name FROM emails WHERE desk_id = ?", desk_id)}
    words = set(re.findall(r"\w+", said.partition(" ")[2]))  # the first word has a capital anyway
    parts = {part for name in names for part in re.findall(r"\w{4,}", name) if part[:1].isupper()}
    return any(name.casefold() in said.casefold() for name in names if name) or bool(words & parts)


def _own_words(tx: Tx, desk_id: str, text: str, now: datetime, about: advice.About | None = None) -> str:
    """The owner's sentence, or the page's code for what a lesson may not hold.

    A lesson about writing stands in an agent's prompt, so it passes the engine's own check for that.
    """
    said = " ".join(cleaned(text).split())
    code = lessons.shape_problem(said)
    if code is None and about is not None:
        named = _names_a_customer(tx, desk_id, said)
        code = "lesson.name" if named else advice.taught_problem(said, about, now)
    if code is not None:
        raise HTTPException(422, code)
    return said


def _lesson_routes(app: FastAPI) -> None:
    def moved(tx: Tx, mine: str, lesson_id: str, to: str, now: datetime) -> Json:
        row = _one(tx, mine, lesson_id)
        about_sender = not row["sender"].startswith(advice.STYLE)
        if to == "active" and about_sender and len(_behind(tx, mine, row)) < lessons.MARKS_NEEDED:
            raise HTTPException(409, "lesson.evidence_gone")
        lessons.set_state(tx, mine, lesson_id, to, now)
        return _lesson(tx, mine, _one(tx, mine, lesson_id))

    @app.post(f"{HERE}/lessons/read")
    async def read(body: Empty, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            return learned(tx, mine)

    @app.post(HERE + "/lessons/{lesson_id}/evidence/read")
    async def evidence(lesson_id: str, body: Empty, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            marks = state.read(tx, mine, MARKS) or {}
            lesson = _one(tx, mine, lesson_id)
            rows = _behind(tx, mine, lesson)
            work = _corrections(tx, mine, lesson)
        nothing = dict.fromkeys(("message_id", "received_at", "sender", "subject", "marked_at"))
        if work:
            return {"items": [{**nothing, "body_gone": False, "work": one} for one in work]}
        return {
            "items": [
                {
                    "message_id": row["id"], "received_at": row["received_at"],
                    "sender": f"{row['from_name']} <{row['sender']}>", "subject": row["subject"],
                    "marked_at": marks[row["id"]]["at"] if row["id"] in marks else None, "body_gone": False,
                    "work": None,
                }
                for row in rows
            ]
        }  # fmt: skip

    @app.post(HERE + "/lessons/{lesson_id}/accept")
    async def accept(lesson_id: str, body: AcceptBody, mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            row = _one(tx, mine, lesson_id)
            about: advice.About | None = None
            if row["sender"].startswith(advice.STYLE):
                about = "post" if row["sender"].startswith(f"{advice.STYLE}post:") else "reply"
            if body.text is not None:
                text = _own_words(tx, mine, body.text, world.clock(), about)
                tx.run("UPDATE lessons SET text = ? WHERE id = ? AND desk_id = ?", text, lesson_id, mine)
            return moved(tx, mine, lesson_id, "active", world.clock())

    @app.post(HERE + "/lessons/{lesson_id}/set-aside")
    async def aside(lesson_id: str, body: Empty, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            _one(tx, mine, lesson_id)
            state.keep(tx, mine, SET_ASIDE, [*_aside(tx, mine), lesson_id][-50:])
            return moved(tx, mine, lesson_id, "off", world.clock())

    @app.post(HERE + "/lessons/{lesson_id}/switch-off")
    async def off(lesson_id: str, body: Empty, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            return moved(tx, mine, lesson_id, "off", world.clock())

    @app.post(HERE + "/lessons/{lesson_id}/switch-on")
    async def on(lesson_id: str, body: Empty, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            return moved(tx, mine, lesson_id, "active", world.clock())


def _other_lesson_routes(app: FastAPI) -> None:
    @app.post(f"{HERE}/lessons/teach")
    async def teach(body: TeachBody, mine: Mine, world: W) -> Json:
        if body.applies_to not in PUPILS:
            raise HTTPException(422, "lesson.unknown_role")
        now, about = world.clock(), PUPILS[body.applies_to][1]
        find = "SELECT * FROM lessons WHERE desk_id = ? AND sender = ?"
        with world.store.tx() as tx:
            text = _own_words(tx, mine, body.text, now, about)
            name = f"{advice.STYLE}{about}{TAUGHT}{made_id(mine, text.casefold())}"
            if tx.one(find, mine, name) is None:
                if tx.number("SELECT COUNT(*) FROM lessons WHERE desk_id = ?", mine) >= MOST_LESSONS:
                    raise HTTPException(422, "lesson.too_many")
                lessons.insert(tx, mine, name, text, ["You taught it in your own words."])
            (row,) = tx.all(find, mine, name)
            lessons.set_state(tx, mine, row["id"], "active", now)
            return _lesson(tx, mine, _one(tx, mine, row["id"]))

    @app.post(HERE + "/lessons/{lesson_id}/delete")
    async def delete(lesson_id: str, body: Empty, mine: Mine, world: W) -> Json:
        del body
        with world.store.tx() as tx:
            _one(tx, mine, lesson_id)
            tx.run("DELETE FROM lessons WHERE id = ? AND desk_id = ?", lesson_id, mine)
            tx.history(mine, world.clock(), "you", "You deleted a lesson.")
        return {"deleted": True}

    @app.post(HERE + "/lessons/{lesson_id}/dismiss")
    async def dismiss(lesson_id: str, body: DismissBody, mine: Mine, world: W) -> Json:
        with world.store.tx() as tx:
            _one(tx, mine, lesson_id)
            if tx.one("SELECT id FROM emails WHERE id = ? AND desk_id = ?", body.message_id, mine) is None:
                raise HTTPException(404, "lesson.unknown")
        return {"dismissed": True}

    @app.post(f"{HERE}/lessons/export")
    async def export(body: Empty, mine: Mine, world: W) -> Response:
        del body
        with world.store.tx() as tx:
            text = json.dumps(learned(tx, mine)["lessons"], ensure_ascii=False, indent=2)
        named = {"Content-Disposition": 'attachment; filename="lessons-desert-rose.json"'}
        return Response(text, media_type="application/json", headers=named)


def register(app: FastAPI) -> None:
    """The routes of the proposals and the lessons."""
    _proposal_routes(app)
    _lesson_routes(app)
    _other_lesson_routes(app)
