"""What the Board said about the agents' drafts, in the dashboard's shapes.

The Board reads a draft before the owner does and may send it back (``desk.board``). It approves nothing that
goes to a customer or on the website, and these words never say it did: whatever was made waits for the
owner's own yes, or shows the owner's answer.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from desk import board
from desk.portal import state
from desk.portal.live.answers import plain
from desk.portal.live.roles import BY_AREA, Worker
from desk.portal.live.team import made_id
from desk.portal.live.waits import waits
from desk.store import Tx
from desk.words import SHOP_ZONE

type Json = dict[str, Any]
MOST = 12  # pieces of work shown
DECIDED = "live:decided"  # when the owner answered each fix and post, by its id


def works(tx: Tx, desk_id: str) -> list[list[Json]]:
    """The Board's reviews by piece of work, the newest piece first, each from its first try on."""
    found: dict[str, list[Json]] = {}
    for one in board.reviews(tx, desk_id):
        found.setdefault(one["work"], []).insert(0, one)
    return list(found.values())


def _maker(tries: list[Json]) -> Worker:
    return BY_AREA[tries[0]["maker"]]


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


def said(tx: Tx, desk_id: str, area: str, since: str) -> str | None:
    """What the Board did with an agent's drafts since a moment, as text; ``None`` when it read none."""
    lines = []
    for tries in works(tx, desk_id):
        if tries[0]["maker"] != area or tries[0]["at"] < since:
            continue
        last = tries[-1]
        end = {
            "ready": "ready for you",
            "needs_changes": "not good enough, so there is no post"
            if last["email_id"] is None
            else f"not satisfied, and leaves it to you: {plain(' '.join(last['points'][:1]))}",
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
            words = f"{drafted}{one['draft']}"  # whole: board.MAX_KEPT bounds it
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
        if one["email_id"] is None:
            return f"**Not accepted.** There is no post this time, because of this:\n{points}"
        return f"**Not satisfied.** The customer waits, so I leave it to the owner, with my note:\n{points}"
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
    open_ = waits(tx, desk_id).on_proposals
    lessons = tx.number("SELECT COUNT(*) FROM lessons WHERE desk_id = ? AND state = 'active'", desk_id)
    text = (
        f"Board minutes. The Board read {len(done)} drafts. It sent {back} back, "
        f"and {better} of them came back ready. {open_} things wait for the owner on "
        f"the Proposals tab. "
        f"Lessons in use: {lessons}."
    )
    made, first = made_id(desk_id, "minutes"), done[0][-1]
    return {**_message(made, "", text, first, made), "author": "secretary", "role": None,
            "customer_side": False}  # fmt: skip


def week(tx: Tx, desk_id: str, now: datetime) -> Json:
    """The real counts for the Board's page: it closes nothing here, so what is closed the owner closed."""
    today = now.astimezone(SHOP_ZONE).replace(hour=0, minute=0, second=0, microsecond=0)
    count = "SELECT COUNT(*) FROM proposals WHERE desk_id = ? AND "
    decided = state.read(tx, desk_id, DECIDED) or {}
    people = sum(
        row["id"] in decided
        for row in tx.all(
            "SELECT id FROM proposals WHERE desk_id = ? AND state != 'open' AND kind != 'reply'", desk_id
        )
    )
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
