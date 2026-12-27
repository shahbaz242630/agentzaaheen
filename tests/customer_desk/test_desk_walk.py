"""What a walk through the online demo found (27 Dec 2026)."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.customer_desk.live_page import Held, L, ask, desk, full_round, ok
from tests.customer_desk.world import Claude


@pytest.mark.parametrize("words", ["price", "Prices", "49", "how much", "brass lamp"])
def test_a_folder_can_be_searched_for_any_plain_word(words: str) -> None:
    with desk() as (_, me):
        folder = me.get(L + "folders")["folders"][0]["id"]
        answer = me.http.get(f"/api/{L}folders/{folder}/search", params={"q": words})
        assert answer.status_code == 200
    if words in {"price", "Prices", "brass lamp"}:
        assert answer.json()["hits"]


def test_a_round_that_stopped_says_why() -> None:
    with desk(Claude(), desk_calls=1) as (_, me):
        assert me.get("setup")["round"]["reason"] is None
        assert full_round(me)["state"] == "stopped"
        shown = me.get("setup")["round"]
        assert shown["state"] == "failed"
        assert "spending limit is reached" in shown["reason"]


def test_a_round_that_ended_well_has_no_reason() -> None:
    with desk() as (_, me):
        full_round(me)
        assert me.get("setup")["round"]["reason"] is None


def test_a_page_loaded_again_gets_the_answer_that_was_under_way() -> None:
    claude = Held()
    with desk(claude) as (_, me), ThreadPoolExecutor(2) as pool:
        asked = pool.submit(ask, me, "How many emails are there?")
        end = time.monotonic() + 10
        while not me.desk()["chat"] and time.monotonic() < end:
            time.sleep(0.01)
        loaded = pool.submit(me.get, L + "chat/conversation")
        time.sleep(0.2)
        assert not loaded.done()  # it waits for the answer
        claude.held = False
        answer = asked.result(20)["answer"]
        assert [turn["answer"] for turn in loaded.result(20)["turns"]] == [answer]
        assert ok(me.post(L + "chat/stop")) == {"stopped": 0}
