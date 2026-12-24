"""Nothing is sent or changed without the owner's yes to the exact text, once."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from desk import approvals, seed
from desk.store import Store
from tests.customer_desk.world import NOON, Claude, Visitor, look_up, reply, running

LAYLA = "Can my delivery come on another day?"
MOVE = {"kind": "change_delivery_day", "order": "DR-1042", "value": "2026-12-28"}
TURNS = [look_up(("order", "DR-1042")), reply("Hello Layla, we will bring it on Monday 28 December.", MOVE)]


def ready(me: Visitor) -> dict[str, Any]:
    me.run(LAYLA)
    offer: dict[str, Any] = me.email(LAYLA)["proposal"]
    return offer


def test_an_approved_text_is_sent_once_and_its_action_done() -> None:
    with running(Claude(turns=TURNS)) as world:
        me = world.visitor()
        offer = ready(me)
        assert me.post(f"proposals/{offer['id']}/approve", {"digest": offer["digest"]}).status_code == 204
        again = me.post(f"proposals/{offer['id']}/approve", {"digest": offer["digest"]})
        assert (again.status_code, again.json()) == (409, {"detail": "proposal.used"})
        desk = me.desk()
        assert [(o["to"], o["body"]) for o in desk["outbox"]] == [("layla.h@example.com", offer["body"])]
        assert me.order("DR-1042")["delivery_day"] == "2026-12-28"
        email = me.email(LAYLA)
        assert email["state"] == "done"
        assert [(s["kind"], s["by"]) for s in email["steps"][-3:]] == [
            ("approve", "you"), ("act", "code"), ("send", "code")
        ]  # fmt: skip


def test_an_edit_makes_a_new_digest_and_the_old_yes_no_longer_counts() -> None:
    with running(Claude(turns=TURNS)) as world:
        me = world.visitor()
        offer = ready(me)
        edited = me.post(f"proposals/{offer['id']}/edit", {"body": "My own words."}).json()
        assert edited["digest"] != offer["digest"]
        stale = me.post(f"proposals/{offer['id']}/approve", {"digest": offer["digest"]})
        assert (stale.status_code, stale.json()) == (409, {"detail": "proposal.changed"})
        assert me.desk()["outbox"] == []
        assert me.order("DR-1042")["delivery_day"] == "2026-12-25"
        assert me.post(f"proposals/{offer['id']}/approve", {"digest": edited["digest"]}).status_code == 204
        assert me.desk()["outbox"][0]["body"] == "My own words."


@pytest.mark.parametrize("digest", ["", "0" * 64, "é" * 64])
def test_a_made_up_digest_sends_nothing(digest: str) -> None:
    with running(Claude(turns=TURNS)) as world:
        me = world.visitor()
        offer = ready(me)
        assert me.post(f"proposals/{offer['id']}/approve", {"digest": digest}).status_code == 409
        assert me.post(f"proposals/{offer['id']}/approve", {}).status_code == 422
        assert me.desk()["outbox"] == []


def test_a_turned_down_text_can_never_be_sent_or_edited() -> None:
    with running(Claude(turns=TURNS)) as world:
        me = world.visitor()
        offer = ready(me)
        assert me.post(f"proposals/{offer['id']}/turn-down", {"reason": "too short"}).status_code == 204
        assert me.email(LAYLA)["state"] == "turned_down"
        assert me.email(LAYLA)["steps"][-1]["detail"] == "too short"
        for path, body in (
            ("approve", {"digest": offer["digest"]}),
            ("edit", {"body": "x"}),
            ("turn-down", {}),
        ):
            answer = me.post(f"proposals/{offer['id']}/{path}", body)
            assert (answer.status_code, answer.json()) == (409, {"detail": "proposal.used"})
        assert me.desk()["outbox"] == []


def test_many_approvals_at_the_same_moment_send_once() -> None:
    with running(Claude(turns=TURNS)) as world:
        me = world.visitor()
        offer = ready(me)

        def yes(_: int) -> int:
            return me.post(f"proposals/{offer['id']}/approve", {"digest": offer["digest"]}).status_code

        with ThreadPoolExecutor(8) as pool:
            codes = sorted(pool.map(yes, range(8)))
        assert codes == [204] + [409] * 7
        assert len(me.desk()["outbox"]) == 1


def test_an_action_the_order_no_longer_allows_is_not_done_and_nothing_is_sent() -> None:
    with running(Claude(turns=TURNS)) as world:
        me = world.visitor()
        offer = ready(me)
        with world.store.tx() as tx:
            tx.run("DELETE FROM orders WHERE number = 'DR-1042'")
        late = me.post(f"proposals/{offer['id']}/approve", {"digest": offer["digest"]})
        assert (late.status_code, late.json()) == (409, {"detail": "proposal.not_possible"})
        assert me.desk()["outbox"] == []


def filled() -> Store:
    store = Store(":memory:")
    with store.tx() as tx:
        tx.run("INSERT INTO desks (id, token_hash, created_at, ends_at) VALUES ('d', 'h', '', '')")
        seed.fill(tx, "d", NOON)
        email = tx.one("SELECT * FROM emails WHERE sender = 'layla.h@example.com'")
        assert email is not None
        approvals.propose(tx, "d", email, body="Hi", action=None, label=None, facts=[])
    return store


OUT = (
    "INSERT INTO outbox (id, desk_id, email_id, proposal_id, digest, recipient, subject, body, sent_at) "
    "SELECT 'o', desk_id, email_id, id, digest, recipient, subject, {body}, '' FROM proposals"
)
APPROVED = "UPDATE proposals SET state = 'approved'"


@pytest.mark.parametrize(
    ("before", "sql", "code"),
    [
        ("", OUT.format(body="body"), "send.not_approved"),
        (APPROVED, OUT.format(body="'other text'"), "send.not_approved"),
        ("", "UPDATE orders SET size = 'small'", "act.not_approved"),
        ("", "UPDATE orders SET size = 'small', proposal_id = 'made-up'", "act.not_approved"),
        (APPROVED, "UPDATE proposals SET state = 'open'", "proposal.used"),
        (APPROVED, "UPDATE proposals SET body = 'other'", "proposal.used"),
    ],
)
def test_the_database_itself_refuses_a_way_round(before: str, sql: str, code: str) -> None:
    with filled().tx() as tx:
        if before:
            tx.run(before)
        with pytest.raises(sqlite3.Error, match=code):
            tx.run(sql)


def test_a_sent_reply_cannot_be_sent_again_or_rewritten() -> None:
    with filled().tx() as tx:
        tx.run(APPROVED)
        tx.run(OUT.format(body="body"))
        with pytest.raises(sqlite3.Error, match="UNIQUE"):
            tx.run(OUT.format(body="body").replace("'o'", "'p'"))
        with pytest.raises(sqlite3.Error, match=r"send\.final"):
            tx.run("UPDATE outbox SET body = 'x'")


def test_the_reply_subject_is_one_line_with_one_re() -> None:
    assert approvals.reply_subject("Hello\r\nBcc: all") == "Re: Hello Bcc: all"
    assert approvals.reply_subject("RE: Hello") == "RE: Hello"
