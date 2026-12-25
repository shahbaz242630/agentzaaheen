"""What the Board said about the agents' drafts, in the dashboard's shapes.

The Board reads a draft before the owner does and may send it back (``desk.board``). It approves nothing that
goes to a customer or on the website, and these words never say it did: whatever was made waits for the
owner's own yes, or shows the owner's answer.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from desk import board
from desk.portal.live.answers import plain
from desk.portal.live.roles import BY_AREA, Worker
from desk.portal.live.team import agent_id, made_id
from desk.store import Tx
from desk.words import SHOP_ZONE

type Json = dict[str, Any]
MOST = 12  # pieces of work shown
WAITS = "The Board has read it. It waits for your own yes, above on this page."
LEFT_OUT = "The Board was left out of this one, so only the code check and you look at it."
_ANSWERS = {"approved": "accepted", "turned_down": "set_aside"}


def works(tx: Tx, desk_id: str) -> list[list[Json]]:
    """The Board's reviews by piece of work, the newest piece first, each from its first try on."""
    found: dict[str, list[Json]] = {}
    for one in board.reviews(tx, desk_id):
        found.setdefault(one["work"], []).insert(0, one)
    return list(found.values())


def _maker(tries: list[Json]) -> Worker:
    return BY_AREA[tries[0]["maker"]]


def _review(one: Json, **more: object) -> Json:
    """One try's note (``ReviewOut``)."""
    out = one["verdict"] == "left_out"
    return {
        "verdict": None if out else one["verdict"], "summary": None,
        "points": one["points"], "skipped": "review.left_out" if out else None,
        "reason": LEFT_OUT if out else None, "model": None,
        "cost_usd": f"{one['cost_usd']:.6f}", "at": one["at"], "decision": None, "decided_by": None,
        "decided_at": None, "decided_by_board": False, "board_reason": None, **more,
    }  # fmt: skip


def _owners(tx: Tx, desk_id: str, tries: list[Json]) -> str | None:
    """What the owner said to it: ``open``, ``approved``, ``turned_down``; ``None`` without a proposal."""
    row = tx.one(
        "SELECT state FROM proposals WHERE desk_id = ? AND id = ?", desk_id, tries[-1]["proposal_id"]
    )
    return None if row is None else str(row["state"])


def decided_at(tx: Tx, desk_id: str, proposal_id: str) -> str | None:
    """When the owner answered a reply or a post."""
    row = tx.one(
        "SELECT COALESCE((SELECT sent_at FROM outbox WHERE proposal_id = p.id), "
        "(SELECT published_at FROM site_posts WHERE proposal_id = p.id), "
        "(SELECT MAX(at) FROM steps WHERE email_id = p.email_id AND by = 'you'), "
        "(SELECT MAX(at) FROM job_steps WHERE desk_id = p.desk_id AND job = 'content' AND by = 'you')) AS at "
        "FROM proposals p WHERE p.id = ? AND p.desk_id = ?",
        proposal_id, desk_id,
    )  # fmt: skip
    return None if row is None or row["at"] is None else str(row["at"])


def results(tx: Tx, desk_id: str) -> list[Json]:
    """Each piece of work with the tries before it, as a result (``ChainResult``). Nothing is decided here."""
    found = []
    for tries in works(tx, desk_id):
        last, worker, said = tries[-1], _maker(tries), _owners(tx, desk_id, tries)
        if said is None:
            continue
        reply = last["email_id"] is not None
        if said == "open":
            review = _review(last, board_reason=WAITS)
        else:
            when = decided_at(tx, desk_id, last["proposal_id"]) or last["at"]
            review = _review(last, decision=_ANSWERS[said], decided_by="You", decided_at=when)
        found.append({
            "id": made_id(desk_id, f"board/{last['work']}"), "kind": "agent", "chain_id": None,
            "agent_id": agent_id(desk_id, worker), "chain_name": worker.title, "chain_run": last["work"],
            "task": f"{'Reply to' if reply else 'Post'}: {last['title']}",
            "answers": [_answer(last)], "tainted": reply, "untrusted": None, "review": review,
            "round": last["try"],
            "earlier": [
                {
                    "round": one["try"], "answers": [_answer(one)],
                    "review": _review(one, decision="sent_back", decided_by="The Board", decided_at=one["at"],
                                      decided_by_board=True),
                }
                for one in reversed(tries[:-1])
            ],
        })  # fmt: skip
    return found[:MOST]


def _answer(one: Json) -> Json:
    return {"title": f"Try {one['try']}", "body": one["draft"]}


def said(tx: Tx, desk_id: str, area: str, since: str) -> str | None:
    """What the Board did with an agent's drafts since a moment, as text; ``None`` when it read none."""
    lines = []
    for tries in works(tx, desk_id):
        if tries[0]["maker"] != area or tries[0]["at"] < since:
            continue
        last = tries[-1]
        end = {
            "ready": "ready for you", "needs_changes": "it still has a note, and leaves it to you",
            "left_out": "left out of the last look",
        }[last["verdict"]]  # fmt: skip
        back = [f"sent back: {plain(one['points'][0])}" for one in tries[:-1] if one["points"]]
        lines.append(f"- “{plain(last['title'])[:80]}”: {' Then '.join([*back, end])}")
    return "\n".join(lines[:MOST]) or None


def messages(tx: Tx, desk_id: str) -> list[Json]:
    """The Board's conversations with the agents (``BoardMessage``), and its minutes, from real reviews."""
    found: list[Json] = []
    done = works(tx, desk_id)
    talks = [tries for tries in done if len(tries) > 1] or done[:2]  # where something was said, if anywhere
    for tries in talks[:MOST]:
        worker, thread = _maker(tries), made_id(desk_id, f"talk/{tries[0]['work']}")
        for one in tries:
            again = one["try"] > 1
            drafted = (
                f"{'I tried again' if again else 'I made a draft'} for “{plain(one['title'])[:80]}”:\n\n"
            )
            words = f"{drafted}{one['draft'][:500]}"
            name = f"{thread}/{one['try']}"
            mine = made_id(desk_id, name) if again else thread
            found.append(_message(mine, worker.role, words, one, thread))
            found.append(
                _message(made_id(desk_id, f"{name}/board"), "board-reviewer", _verdict(one), one, thread)
            )
    if minutes := _minutes(tx, desk_id):
        found.append(minutes)
    return found


def _verdict(one: Json) -> str:
    if one["verdict"] == "ready":
        return "**Ready.** It goes to the owner now, who decides."
    if one["verdict"] == "left_out":
        return "I could not read this one. The code check passed it, and the owner decides."
    points = "\n".join(f"- {plain(point)}" for point in one["points"])
    if one["try"] > board.MAX_BACK:
        return f"I leave it to the owner, with my note:\n{points}"
    return f"**Sent back.** Please put this right:\n{points}"


def _message(made: str, role: str, body: str, one: Json, thread: str) -> Json:
    return {
        "id": made, "author": "agent", "role": role, "kind": "discussion", "body": body,
        "posted_at": one["at"],
        "channel": "board", "thread_id": thread, "answers": made != thread, "thread_closed": False,
        "customer_side": one["email_id"] is not None,
    }  # fmt: skip


def _minutes(tx: Tx, desk_id: str) -> Json | None:
    """The Board's minutes so far, written by code from the counts."""
    done = works(tx, desk_id)
    if not done:
        return None
    back = sum(len(tries) > 1 or tries[-1]["verdict"] == "needs_changes" for tries in done)
    better = sum(len(tries) > 1 and tries[-1]["verdict"] == "ready" for tries in done)
    open_ = tx.number("SELECT COUNT(*) FROM proposals WHERE desk_id = ? AND state = 'open'", desk_id)
    lessons = tx.number("SELECT COUNT(*) FROM lessons WHERE desk_id = ? AND state = 'active'", desk_id)
    text = (
        f"Board minutes. The Board read {len(done)} drafts. It sent {back} back, "
        f"and {better} of them came back ready. {open_} proposals wait for the owner's yes. "
        f"Lessons in use: {lessons}."
    )
    made, first = made_id(desk_id, "minutes"), done[0][-1]
    return {**_message(made, "", text, first, made), "author": "secretary", "role": None,
            "customer_side": False}  # fmt: skip


def week(tx: Tx, desk_id: str, now: datetime) -> Json:
    """The real counts for the Board's page: it closes nothing here, so what is closed the owner closed."""
    today = now.astimezone(SHOP_ZONE).replace(hour=0, minute=0, second=0, microsecond=0)
    count = "SELECT COUNT(*) FROM proposals WHERE desk_id = ? AND "
    people = tx.number(f"{count}state != 'open' AND kind != 'reply'", desk_id)
    return {
        "today": sum(
            one["verdict"] == "needs_changes" and datetime.fromisoformat(one["at"]) >= today
            for one in board.reviews(tx, desk_id)
        ),
        "week": {
            "since": (today.date() - timedelta(days=7)).isoformat(), "by_board": 0, "by_people": people,
            "waiting": tx.number(f"{count}state = 'open'", desk_id),
            "share_without_person": 0.0 if people else None,
            "email_replies_by_people": tx.number(f"{count}state = 'approved' AND kind = 'reply'", desk_id),
        },
    }  # fmt: skip
