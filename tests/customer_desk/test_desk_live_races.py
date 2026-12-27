"""What happens while the live agents work: switched off, over a limit, crashed, asked twice, come due."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest

from desk.chat import Chat, Refused
from desk.portal import chat, state
from desk.portal.live import answers, chains, crew, looks
from desk.portal.live.roles import BY_ROLE
from desk.world import of_app
from tests.customer_desk.live_page import (
    Held,
    L,
    agents,
    ask,
    desk,
    full_round,
    give,
    idle,
    ok,
    refused,
    until,
    yes,
)
from tests.customer_desk.test_desk_chat import say
from tests.customer_desk.world import Claude, Visitor, World, sort_as

DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def switch_off(me: Visitor, title: str) -> None:
    ok(me.post(f"{L}agents/{agents(me)[title]}", {"enabled": False, "cap_minor": 100}))


def newest(me: Visitor, title: str) -> dict[str, Any]:
    return dict(me.get(f"{L}agents/{agents(me)[title]}/tasks")["tasks"][0])


def ended_chain(me: Visitor) -> dict[str, Any]:
    page = until(me, L + "chains", lambda p: p["chains"][0]["last_run"]["state"] != "running")
    return dict(page["chains"][0]["last_run"])


def crew_in(world: World) -> crew.Crew:
    return crew.crew_of(of_app(world.app._app))


def at_time(me: Visitor, title: str, at: str) -> None:
    path = f"{L}agents/{agents(me)[title]}/schedule"
    body = {"schedule": {"time": at, "days": DAYS, "task": "Do your job", "on": True}}
    ok(me.http.put(f"/api/{path}", json={**body, "credential": yes(me, f"{path}/options", body)}))


# ---- switched off, or asked twice


def test_an_agent_switched_off_while_its_task_waits_does_not_start_it() -> None:
    claude = Held()
    with desk(claude) as (_, me):
        ok(me.post(f"{L}agents/{agents(me)['Customer Support']}/ask", {"task": "Sort the emails"}))
        ok(me.post(f"{L}agents/{agents(me)['Website Monitor']}/ask", {"task": "Check the website"}))
        queued = me.get("logs?level=info&days=1&project=desert-rose")["lines"]
        assert not any("Website Monitor started" in line["what"] for line in queued)
        switch_off(me, "Website Monitor")
        claude.held = False
        idle(me)
        task = newest(me, "Website Monitor")
        assert (task["state"], task["code"]) == ("failed", "run.stopped")
        assert task["answers"][0]["body"] == "This agent is switched off."
        logs = me.get("logs?level=info&days=1&project=desert-rose")["lines"]
        (line,) = [one for one in logs if one["what"] == "Website Monitor could not finish."]
        assert line["why"] == "This agent is switched off."


def test_a_chain_stops_at_an_agent_that_is_off_and_is_busy_until_then() -> None:
    claude = Held()
    with desk(claude) as (world, me):
        path = f"{L}chains/{me.get(L + 'chains')['chains'][0]['id']}"
        ok(me.post(f"{path}/run"))
        assert refused(me.post(f"{path}/run")) == (409, "chain.busy")
        assert refused(me.post(f"{path}/remove", {})) == (409, "chain.busy")
        switch_off(me, "Website Monitor")
        claude.held = False
        assert ended_chain(me) | {"at": ""} == {"state": "stopped", "step": 2, "at": ""}
        assert me.get(L + "chain-results")["undecided"] == 0
        with world.store.tx() as tx:  # one the owner made names its agents itself: all of them, or none
            desk_id = tx.all("SELECT id FROM desks")[0]["id"]
            mine = {**chains.all_of(tx, desk_id)[0], "id": "my-own", "last_run": None}
            chains.keep(tx, desk_id, mine)
        assert refused(me.post(f"{L}chains/my-own/run")) == (409, "run.agent_off")
        switch_off(me, "Content Writer")  # this stand-in writes no posts
        ok(me.post(f"{path}/run"))  # the full round goes on with those that are on
        assert ended_chain(me) | {"at": ""} == {"state": "finished", "step": 2, "at": ""}
        for title in ("Customer Support", "Head of Operations"):
            switch_off(me, title)
        assert refused(me.post(f"{path}/run")) == (409, "run.agent_off")


def test_the_scout_is_sent_once_at_a_time() -> None:
    with desk(Held()) as (_, me):
        ok(me.post(L + "scout"))
        assert refused(me.post(L + "scout")) == (409, "scout.busy")


def test_an_empty_task_is_refused_and_old_tasks_are_forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(crew, "MOST_KEPT", 2)
    with desk() as (_, me):
        path = f"{L}agents/{agents(me)['Head of Operations']}"
        assert refused(me.post(f"{path}/ask", {"task": " \x01 "})) == (422, "ask.empty")
        ids = [give(me, "Head of Operations", f"Report {number}")["task_id"] for number in range(4)]
        assert [one["task_id"] for one in me.get(f"{path}/tasks")["tasks"]] == ids[:0:-1]


def test_the_oldest_results_make_room_and_the_chain_shows_its_newest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chains, "MOST_RESULTS", 1)
    with desk() as (_, me):
        runs = set()
        for _ in range(2):
            full_round(me)
            (kept,) = [one for one in me.get(L + "chain-results")["results"] if one["kind"] == "chain"]
            runs.add(kept["chain_run"])
        assert len(runs) == 2
        ok(me.post(f"{L}chain-results/{kept['id']}/decide", {"decision": "set_aside"}))
        assert me.get(L + "chains")["chains"][0]["last_review"]["decision"] == "set_aside"


def test_a_note_about_a_removed_chain_does_not_bring_it_back() -> None:
    with desk() as (world, me):
        chain = me.get(L + "chains")["chains"][0]["id"]
        given = yes(me, L + "chains/options", {"change": "remove", "chain_id": chain})
        ok(me.post(f"{L}chains/{chain}/remove", {"credential": given}))
        with of_app(world.app._app).store.tx() as tx:
            desk_id = tx.all("SELECT id FROM desks")[0]["id"]
            chains.ran(tx, desk_id, chain, "finished", 4, world.clock())
        assert me.get(L + "chains")["chains"] == []


# ---- a limit, or no answer from the AI


def test_a_task_that_waited_until_the_limit_was_reached_says_so() -> None:
    with desk(Claude(turns=[say()]), desk_calls=1) as (world, me):
        with of_app(world.app._app).store.tx() as tx:
            desk_id = tx.all("SELECT id FROM desks")[0]["id"]

        async def both() -> None:  # given together, while there is still one call left
            for task in ("What did the work cost?", "Sort the emails"):
                crew_in(world).give(desk_id, BY_ROLE["support-triage"], task)

        me.http.portal.call(both)  # type: ignore[union-attr]
        idle(me)
        task = newest(me, "Customer Support")
        assert task["state"] == "failed"
        assert task["answers"][0]["body"] == crew.LIMIT_WORDS


def test_emails_the_ai_could_not_sort_are_left_to_the_owner() -> None:
    with desk(Claude(sort=httpx.Response(500))) as (_, me):
        whole = give(me, "Customer Support", "Sort the emails")["answers"][0]["body"]
        assert "The AI gave no usable answer" in whole
        assert "**Left to you, without a reply**" in whole
        assert "A reply waits" not in whole
        assert me.desk()["outbox"] == []
        again = give(me, "Customer Support", "Sort the emails")["answers"][0]
        assert again["title"] == "No new emails"


def test_an_inbox_read_in_part_says_how_many_are_left() -> None:
    with desk(Claude(sort=sort_as("L3")), desk_calls=4) as (_, me):
        (told,) = [one for one in give(me, "Customer Support", "Sort the emails")["answers"]
                   if one["title"] == "The inbox is sorted"]  # fmt: skip
        assert "**Not read:**" in told["body"]
        assert "**Left to you, without a reply**" in told["body"]
        assert "A reply waits" not in told["body"]


def test_a_post_that_could_not_be_written_is_told_as_that() -> None:
    with desk(Claude(turns=["no post at all"])) as (_, me):
        task = give(me, "Content Writer", "Write a post")
        assert not any(one["title"] == "A post is ready" for one in task["answers"])
        assert me.get(L + "proposals")["proposals"] == []


def test_a_website_put_right_has_nothing_left_to_find() -> None:
    with desk() as (_, me):
        give(me, "Website Monitor", "Check the website")
        for fix in me.get(L + "proposals")["proposals"]:
            path = f"{L}proposals/{fix['id']}"
            ok(me.post(f"{path}/approve", {"credential": yes(me, f"{path}/options")}))
        found = give(me, "Website Monitor", "Check the website")["answers"][1]
        assert (found["title"], "Nothing is wrong now." in found["body"]) == ("The website is in order", True)


def test_long_answers_are_cut_until_they_fit() -> None:
    long = [answers.answer("One", "\U0001f600" * 6_000, ["a source"] * 3) for _ in range(6)]
    long.append(answers.answer("Short", "ok"))
    kept = answers.fitting(long)
    assert state.size(kept) <= answers.MOST_BYTES
    assert kept[0]["body"].endswith("…")
    assert kept[-1]["body"] == "ok"
    assert len(long[0]["body"]) == 6_000  # the answers given are left as they are


def test_advice_too_long_to_keep_loses_what_it_rests_on_and_not_its_sentences() -> None:
    with desk() as (world, me):
        me.get(L + "folders")
        with of_app(world.app._app).store.tx() as tx:
            desk_id = tx.all("SELECT id FROM desks")[0]["id"]
            result = {"business": {"text": "You sell lamps."}, "missing": ["Your price list"]}
            looks.keep(tx, desk_id, result, [], [{"id": "mailbox", "quote": "x" * state.MAX_BYTES}])
            found = looks.found(tx, desk_id)
        assert found is not None
        assert (found["links"], found["result"]["business"]["text"]) == ([], "You sell lamps.")


# ---- a crash


def test_a_task_that_crashed_is_closed_and_the_next_one_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(*_: object) -> None:
        raise ValueError("planted")

    with desk() as (_, me):
        with monkeypatch.context() as patch:
            patch.setattr(crew.Crew, "_job", broken)
            task = give(me, "Head of Operations", "Write the report")
        assert (task["state"], task["code"]) == ("failed", "task.interrupted")
        assert any(one["body"].startswith("Blocked") for one in me.get(L + "board")["messages"])
        lines = me.get("logs?level=info&days=1&project=desert-rose")["lines"]
        assert any(line["why"] == "The demo was restarted meanwhile." for line in lines)
        assert give(me, "Head of Operations", "Write the report")["state"] == "finished"


def test_a_chain_that_crashed_is_shown_as_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(*_: object) -> None:
        raise ValueError("planted")

    monkeypatch.setattr(crew.Crew, "_job", broken)
    with desk() as (_, me):
        ok(me.post(f"{L}chains/{me.get(L + 'chains')['chains'][0]['id']}/run"))
        assert ended_chain(me)["state"] == "stopped"


def test_a_look_that_was_interrupted_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(*_: object) -> None:
        raise ValueError("planted")

    monkeypatch.setattr(crew.Crew, "_scout", broken)
    with desk() as (_, me):
        ok(me.post(L + "scout"))
        view = until(me, L + "scout", lambda found: found["state"] != "running")
        assert (view["state"], view["reason"]) == ("failed", "scout.interrupted")


# ---- the agents' own times


def test_the_clock_goes_on_after_a_fault_and_starts_what_is_due(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(crew, "CLOCK_SECONDS", 0.01)
    real, looked = crew.Crew._desks_in_use, [0]

    def once_broken(self: crew.Crew) -> list[str]:
        looked[0] += 1
        if looked[0] == 1:
            raise OSError("planted")
        return real(self)

    monkeypatch.setattr(crew.Crew, "_desks_in_use", once_broken)
    with desk() as (world, me):
        at_time(me, "Head of Operations", "12:30")
        world.clock.pass_(minutes=31)
        me.get(L + "agent-status")  # the page asks for it, and that starts the clock
        path = f"{L}agents/{agents(me)['Head of Operations']}/tasks"
        found = until(me, path, lambda page: page["tasks"] and page["tasks"][0]["state"] == "finished")
        assert looked[0] > 1
        assert len(found["tasks"]) == 1


def test_what_is_due_and_may_not_run_is_passed_over(monkeypatch: pytest.MonkeyPatch) -> None:
    real = crew.Crew.give

    def broken_for_one(self: crew.Crew, desk_id: str, worker: Any, text: str, **more: Any) -> str:
        if worker.title == "Content Writer":
            raise ValueError("planted")
        return real(self, desk_id, worker, text, **more)

    monkeypatch.setattr(crew.Crew, "give", broken_for_one)
    with desk() as (world, me):
        for title in ("Website Monitor", "Content Writer", "Head of Operations"):
            at_time(me, title, "12:30")
        switch_off(me, "Website Monitor")
        world.clock.pass_(minutes=31)
        me.get(L + "agents")

        async def due() -> int:
            return crew_in(world).start_due()

        assert me.http.portal.call(due) == 1  # type: ignore[union-attr]  # one is off, one breaks
        idle(me)
        assert newest(me, "Head of Operations")["state"] == "finished"
        assert me.get(L + "chain-results")["undecided"] == 1
        assert me.get(L + "chains")["chains"][0]["last_review"] is None  # that result is no chain's
        assert me.http.portal.call(due) == 0  # type: ignore[union-attr]  # none is tried again


# ---- the chat


def test_a_reply_is_prepared_from_the_chat_and_waits_for_its_yes() -> None:
    claude = Claude(turns=[say("I prepare it.", do="prepare", email="email:2")])
    with desk(claude) as (_, me):
        give(me, "Customer Support", "Sort the emails")  # none may be answered before it is read
        answer = ask(me, "Please prepare a reply to the second email")["answer"]
        assert "Customer Support prepares the reply" in answer
        idle(me)
        (card,) = ask(me, "What about the second email?")["asks"]
        assert card["says"].startswith("Prepare a reply to “")
        done = ok(me.post(f"chat/asks/{card['ask_id']}", {"answer": "once"}))
        assert done["verdict"] == "chat_allow.done"
        idle(me)
        assert me.desk()["outbox"] == []


def test_a_wish_for_an_email_that_may_not_be_answered_is_refused_in_words() -> None:
    with desk() as (world, me):
        email = me.email("Where is DR-1042?")["id"]
        doors = crew.ChatDoors(of_app(world.app._app))
        with of_app(world.app._app).store.tx() as tx:
            desk_id = tx.all("SELECT id FROM desks")[0]["id"]

        async def code(email_id: str) -> str:
            try:
                doors.prepare(desk_id, email_id)
            except Refused as exc:
                return exc.code
            return "started"

        def asked(email_id: str) -> str:
            return str(me.http.portal.call(code, email_id))  # type: ignore[union-attr]

        assert asked("gone") == "email.unknown"
        assert asked(email) == "email.not_preparable"  # nobody has read it yet
        give(me, "Customer Support", "Sort the emails")
        switch_off(me, "Customer Support")
        assert asked(email) == "run.agent_off"
        with pytest.raises(Refused):
            crew.NoDoors().prepare(desk_id, email)


def test_starting_all_agents_from_the_chat_leaves_out_the_one_that_is_off() -> None:
    claude = Claude(turns=[say("I can start them.", do="start", job="everything")])
    with desk(claude) as (_, me):
        switch_off(me, "Content Writer")
        (card,) = ask(me, "Is everything in order?")["asks"]
        assert card["says"].startswith("Start all agents")
        assert (
            ok(me.post(f"chat/asks/{card['ask_id']}", {"answer": "deny"}))["verdict"] == "chat_allow.denied"
        )
        assert me.get(L + "agent-status") == {"agents": []}
        (card,) = ask(me, "Is everything in order?")["asks"]
        assert ok(me.post(f"chat/asks/{card['ask_id']}", {"answer": "once"}))["verdict"] == "chat_allow.done"
        idle(me)
        assert len(me.get(L + "agent-status")["agents"]) == 3
        (card,) = ask(me, "Is everything in order?")["asks"]
        ok(me.post(L + "settings", {"enabled": False, "cap_minor": 300}))
        late = ok(me.post(f"chat/asks/{card['ask_id']}", {"answer": "once"}))
        assert (late["verdict"], "paused" in late["result"]) == ("chat_allow.failed", True)


def test_a_screen_is_named_by_its_place_and_empty_words_are_no_question() -> None:
    claude = Claude(
        turns=[say("Look there.", do="open", screen="home"), say("There.", do="open", screen="team")]
    )
    with desk(claude) as (_, me):
        assert ask(me, "Where do I begin?")["answer"].endswith("You find it on Home.")
        assert "the Agents tab of Desert Rose" in ask(me, "Where are the agents?")["answer"]
        empty = me.post(L + "chat", {"model_id": "claude", "question": "\x01 "})
        assert refused(empty) == (422, "request.invalid")


def test_the_chat_answers_also_when_the_owner_has_no_chain() -> None:
    claude = Claude(turns=[say("All is well.")])
    with desk(claude) as (_, me):
        chain = me.get(L + "chains")["chains"][0]["id"]
        given = yes(me, L + "chains/options", {"change": "remove", "chain_id": chain})
        assert ok(me.post(f"{L}chains/{chain}/remove", {"credential": given}))["chains"] == []
        assert ask(me, "How are the agents?")["answer"] == "All is well."
        assert "[chains]" not in str(claude.talks[-1])


def test_a_slow_streamed_answer_is_kept_alive_and_tells_when_it_was_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(chat, "BEAT_SECONDS", 0.01)
    monkeypatch.setattr(chat, "REOPEN_SECONDS", 0.01)
    beats, real = [0], Chat.wait

    async def counted(self: Chat, desk_id: str, seconds: float) -> bool:
        done = await real(self, desk_id, seconds)
        beats[0] += not done
        return done

    monkeypatch.setattr(Chat, "wait", counted)
    with desk(Held()) as (_, me), ThreadPoolExecutor(1) as pool:
        assert ok(me.post(L + "chat/stop")) == {"stopped": 0}
        long = {"model_id": "claude", "question": "x" * 1_500}
        at_once = me.http.post(f"/api/{L}chat", json=long, headers={"Accept": "text/event-stream"}).text
        assert "event: done" in at_once
        assert "at most 1,000 characters" in at_once
        body = {"model_id": "claude", "question": "How many?"}
        for headers in ({"Accept": "text/event-stream"}, {}):  # streamed, and in one piece
            beats[0] = 0
            asked = pool.submit(me.http.post, f"/api/{L}chat", json=body, headers=headers)
            end = time.monotonic() + 20
            while beats[0] < 2:
                assert time.monotonic() < end
                time.sleep(0.005)
            assert me.get(L + "chat/conversation")["turns"] == []  # not shown before it is written
            assert ok(me.post(L + "chat/stop")) == {"stopped": 1}
            answer = asked.result(20)
            assert "chat.stopped" in answer.text
            if headers:
                assert ": still thinking" in answer.text
                assert "event: done" not in answer.text
            else:
                assert refused(answer) == (409, "chat.stopped")
