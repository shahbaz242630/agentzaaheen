"""The moving line of a round: real steps, never backwards, the end only at the end, one desk's own."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from itertools import pairwise
from typing import Any

import httpx
import pytest

from desk.portal.live import crew
from desk.portal.live.answers import Outcome
from desk.portal.live.roles import WORKERS, Worker
from tests.customer_desk.live_page import L, Scripted, desk, full_round, give, ok, until
from tests.customer_desk.world import Claude, Visitor

type Json = dict[str, Any]
SECRET = "the words inside of this email stay inside"


class HeldScripted(Scripted):
    """The scripted model, which answers nothing until ``held`` is taken away."""

    held = True

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        while self.held:
            await asyncio.sleep(0.005)
        await asyncio.sleep(0.02)  # long enough for a test to see the round on its way
        return await super().handle_async_request(request)


def start(me: Visitor) -> None:
    chain = me.get("setup")["round"]["chain_id"]
    ok(me.post(f"{L}chains/{chain}/run"))


def watched(me: Visitor) -> Iterator[Json]:
    """Every look at the round, until it has ended."""
    limit = time.monotonic() + 20
    while True:
        now: Json = me.get("setup")["round"]
        yield now
        if now["state"] != "working":
            return
        assert time.monotonic() < limit, now


def begun(me: Visitor, model: HeldScripted) -> Json:
    """Start a round and look at it before its first answer; then let it go on."""
    model.held = True
    start(me)
    now: Json = until(me, "setup", lambda page: len(page["round"]["recent"]) > 1)["round"]
    model.held = False
    return now


def test_the_bar_only_goes_on_and_is_full_only_when_the_round_is_done() -> None:
    model = HeldScripted()
    with desk(model) as (_, me):
        assert (me.get("setup")["round"]["progress"], me.get("setup")["round"]["recent"]) == (0.0, [])
        for again in range(2):  # the second round begins at nothing again
            if again:
                sent = {"from_name": "V", "subject": "One more", "body": "Do you deliver on Monday?"}
                assert me.post("emails", sent).status_code < 300
            looks = [begun(me, model), *watched(me)]
            *working, done = looks
            assert again or len(working) > 3
            assert (done["state"], done["progress"], done["recent"]) == ("done", 1.0, [])
            reached = [one["progress"] for one in looks]
            assert reached == sorted(reached)
            assert 0 < reached[0] < 0.7
            assert all(one["progress"] < 1 and one["progress"] <= one["next"] < 1 for one in working)
            # What the page may glide towards is never more than what the next real step gives.
            for before, after in pairwise(looks):
                assert after["progress"] == before["progress"] or after["progress"] >= before["next"] - 0.0002
            assert len({one["run"] for one in working}) == 1


def test_the_activities_are_what_the_agents_did_and_keep_their_ids() -> None:
    model = HeldScripted()
    with desk(model) as (_, me):
        seen, agents = dict[str, str](), dict[str, str]()
        for now in (begun(me, model), *watched(me)):
            assert len(now["recent"]) <= 8
            for one in now["recent"]:
                # "Left to you" is only known once an email has ended; every other activity keeps its words.
                assert seen.setdefault(one["id"], one["text"]) == one["text"]
                agents[one["text"]] = one["agent"]
        said = set(seen.values())
        assert "Opening the inbox: 10 new emails" in said
        assert agents["Opening the inbox: 10 new emails"] == "Customer Support"
        assert any(text.startswith("Reading: ") for text in said)
        assert any(text.startswith("The Board checks the reply: ") for text in said)
        assert "The Board sent the post back" in said
        assert agents["The Board sent the post back"] == "Content Writer"
        assert set(agents.values()) <= {worker.title for worker in WORKERS}
        assert not any("—" in text or len(text) > 110 for text in said)


def test_the_website_check_says_what_it_compared() -> None:
    model = HeldScripted()
    with desk(model) as (_, me):
        begun(me, model)
        shown = [one for now in watched(me) for one in now["recent"] if one["agent"] == "Website Monitor"]
        said = {one["text"] for one in shown}
        assert "Following every link" in said
        assert any(text.startswith("Comparing ") and " prices with " in text for text in said)


def test_only_this_desks_own_round_and_never_an_emails_words() -> None:
    model = HeldScripted()
    with desk(model) as (world, me):
        other = world.visitor()
        for one, subject in ((me, "Mine alone"), (other, "Theirs alone")):
            sent = one.post("emails", {"from_name": "V", "subject": subject, "body": SECRET})
            assert sent.status_code < 300
        start(me)
        start(other)
        until(me, "setup", lambda page: len(page["round"]["recent"]) > 1)
        model.held = False
        mine: list[str] = []
        theirs: list[str] = []
        for now in watched(me):
            mine += [one["text"] for one in now["recent"]]
            theirs += [one["text"] for one in other.get("setup")["round"]["recent"]]
        for now in watched(other):
            theirs += [one["text"] for one in now["recent"]]
        assert any("Mine alone" in text for text in mine)
        assert not any("Theirs alone" in text or SECRET in text for text in mine)
        assert not any("Mine alone" in text or SECRET in text for text in theirs)


def test_work_from_before_the_round_does_not_count() -> None:
    model = HeldScripted()
    model.held = False
    with desk(model) as (_, me):
        give(me, "Website Monitor", "Check the website")
        model.held = True
        start(me)
        now = until(me, "setup", lambda page: len(page["round"]["recent"]) >= 4)["round"]
        assert {one["agent"] for one in now["recent"]} == {"Customer Support"}
        assert 0 < now["progress"] < now["next"] < 0.3
        model.held = False
        assert list(watched(me))[-1]["state"] == "done"


def test_a_round_that_fails_stops_where_it_was() -> None:
    with desk(Claude(httpx.Response(500), turns=[httpx.Response(500)])) as (_, me):
        ended = full_round(me)
        now = me.get("setup")["round"]
        assert (ended["state"], now["state"]) == ("stopped", "failed")
        assert 0 < now["progress"] < 1
        assert now["recent"] == []
        assert me.get("setup")["round"] == now


def test_a_round_that_crashed_keeps_its_place_whatever_runs_later(monkeypatch: pytest.MonkeyPatch) -> None:
    real = crew.Crew._job

    async def broken(self: crew.Crew, desk_id: str, worker: Worker, task: Json) -> Outcome:
        done = await real(self, desk_id, worker, task)
        if worker.job == "content":
            raise ValueError("planted")
        return done

    with desk() as (_, me):
        with monkeypatch.context() as patch:
            patch.setattr(crew.Crew, "_job", broken)
            assert full_round(me)["state"] == "stopped"
        stopped = me.get("setup")["round"]
        assert (stopped["state"], stopped["recent"]) == ("failed", [])
        assert 0.6 < stopped["progress"] < 1
        give(me, "Content Writer", "Write about gifts")
        assert me.get("setup")["round"]["progress"] == stopped["progress"]
