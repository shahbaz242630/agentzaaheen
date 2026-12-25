"""The file itself: an older one still opens, transactions never mix, and one desk never reads another's."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from desk import seed, view
from desk.store import Store
from tests.customer_desk.world import NOON


def with_desks(*names: str) -> Store:
    store = Store(":memory:")
    with store.tx() as tx:
        for name in names:
            tx.run(
                "INSERT INTO desks (id, token_hash, created_at, ends_at) VALUES (?, ?, '', '')", name, name
            )
            seed.fill(tx, name, NOON)
    return store


def test_an_older_file_opens_with_its_chat_and_its_salt_kept(tmp_path: Path) -> None:
    file = tmp_path / "desk.sqlite3"
    store = Store(file)
    key = store.visitor_key("192.0.2.1")
    with store.tx() as tx:
        tx.run("INSERT INTO desks (id, token_hash, created_at, ends_at) VALUES ('d', 'h', '', '')")
        tx.run(
            "INSERT INTO chat (id, desk_id, at, by, text, state) VALUES ('c', 'd', '', 'you', 'Hi', 'done')"
        )
    store.close()
    old = sqlite3.connect(file)
    old.execute("ALTER TABLE chat DROP COLUMN scope")  # as it was before each project had a chat of its own
    old.commit()
    old.close()
    store = Store(file)
    with store.tx() as tx:
        row = tx.one("SELECT text, scope FROM chat WHERE id = 'c'")
        assert row is not None
        assert tuple(row) == ("Hi", "")
    assert store.visitor_key("192.0.2.1") == key
    store.close()


def test_a_transaction_inside_another_is_refused_and_the_outer_one_undone() -> None:
    store = with_desks("d")

    def nested() -> None:
        with store.tx() as tx:
            tx.run("DELETE FROM desks")
            with store.tx():
                pass

    with pytest.raises(RuntimeError, match="already open"):
        nested()
    with store.tx() as tx:  # and it can be used again
        assert tx.number("SELECT COUNT(*) FROM desks") == 1


def test_a_step_for_an_email_that_is_gone_or_anothers_leaves_no_trace() -> None:
    store = with_desks("mine", "theirs")
    with store.tx() as tx:
        lines = tx.number("SELECT COUNT(*) FROM history")
        email = tx.one("SELECT id FROM emails WHERE desk_id = 'theirs'")
        assert email is not None
        for wrong in ("gone", email["id"]):
            tx.step("mine", wrong, NOON, "read", "Read the email.", by="agent")
        assert tx.number("SELECT COUNT(*) FROM steps") == 0
        assert tx.number("SELECT COUNT(*) FROM history") == lines
        tx.step("theirs", email["id"], NOON, "read", "Read the email.", by="agent")
        assert tx.number("SELECT COUNT(*) FROM steps") == 1


def test_a_desks_page_never_shows_an_email_or_a_job_it_does_not_have() -> None:
    store = with_desks("mine", "theirs")
    with store.tx() as tx:
        email = tx.one("SELECT id FROM emails WHERE desk_id = 'theirs'")
        assert email is not None
        assert view.one_email(tx, "theirs", email["id"])["id"] == email["id"]
        with pytest.raises(LookupError):
            view.one_email(tx, "mine", email["id"])
        assert view._job(tx, "mine", "website")["state"] == "new"
        with pytest.raises(LookupError):
            view._job(tx, "mine", "nothing")
