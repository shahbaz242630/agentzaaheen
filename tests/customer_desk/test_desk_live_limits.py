"""What one visitor can do to the others, or past the owner: long words, slow searches, times and caps."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from fastapi import HTTPException

from desk.limits import GUEST, ORGANISER, Who
from desk.portal import state
from desk.portal.live import answers, folders
from desk.portal.live.crew import crew_of
from desk.portal.live.roles import BY_ROLE
from desk.turns import Turns
from desk.words import plain_text
from desk.world import of_app
from tests.customer_desk.live_page import L, agents, ask, desk, give, idle, ok, refused, until, yes
from tests.customer_desk.test_desk_chat import say
from tests.customer_desk.world import Claude, Visitor, World

BOARD = "chat"
ARABIC, EMOJI = "\u0634", "\U0001f600"
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
letters = pytest.mark.parametrize("letter", [ARABIC, EMOJI], ids=["arabic", "emoji"])


def put(me: Visitor, path: str, body: dict[str, Any]) -> Any:
    given = yes(me, f"{path}/options", body)
    return ok(me.http.put(f"/api/{path}", json={**body, "credential": given}))


# ---- long words


@letters
def test_every_agent_takes_the_longest_task_and_schedule(letter: str) -> None:
    with desk() as (_, me):
        for title, agent in agents(me).items():
            times = {"time": "09:00", "days": DAYS, "task": letter * 2_000, "on": True}
            page = put(me, f"{L}agents/{agent}/schedule", {"schedule": times})
            assert sum(one["task"] == letter * 2_000 for one in page["schedules"]) >= 1
            assert give(me, title, letter * 2_000)["task"] == letter * 2_000


@letters
def test_the_longest_chains_fit_and_one_too_many_is_refused_in_words(letter: str) -> None:
    with desk() as (_, me):
        ids = list(agents(me).values())[:4]
        for number in range(5):
            chain = {"name": letter * 79 + str(number), "task": letter * 2_000, "steps": ids}
            given = yes(me, L + "chains/options", {"change": "create", "chain": chain})
            ok(me.post(L + "chains", {**chain, "credential": given}))
        given = yes(me, L + "chains/options", {"change": "create", "chain": chain})
        assert refused(me.post(L + "chains", {**chain, "credential": given})) == (409, "demo.full")
        last = me.get(L + "chains")["chains"][-1]["id"]
        given = yes(
            me,
            L + "chains/options",
            {"change": "schedule", "chain_id": last, "schedule": {"time": "09:00", "days": DAYS}},
        )
        body = {"schedule": {"time": "09:00", "days": DAYS}, "credential": given}
        ok(me.http.put(f"/api/{L}chains/{last}/schedule", json=body))


@letters
def test_the_longest_brief_message_and_reply_are_kept(letter: str) -> None:
    with desk() as (_, me):
        setup = {"brief": letter * 4_000, "documents": [], "agents": [], "cap_minor": 100, "board": True}
        assert put(me, L + "setup", {"setup": setup})["approved"]["brief"] == letter * 4_000
        post = {"channel": "project", "kind": "discussion", "body": letter * 1_000, "reply_to": None}
        for _ in range(17):
            assert ok(me.post(L + "board", post))["message"]["body"] == letter * 1_000
        email = ok(me.post(L + "emails/needs-you/read"))["rows"][0]["id"]
        page = ok(me.post(f"{L}emails/{email}/reply-draft", {"body": letter * 8_000}))["page"]
        (draft,) = page["drafts"]
        page = ok(me.post(f"{L}email-drafts/{draft['id']}/edit", {"body": letter * 7_999}))["page"]
        assert page["drafts"][0]["body"] == letter * 7_999
        ok(me.post(f"{L}email-drafts/{page['drafts'][0]['id']}/reject", {"reason": letter * 500}))


@letters
def test_no_writing_route_answers_with_a_fault(letter: str) -> None:
    with desk(Claude(turns=[say()])) as (_, me):
        rows = ok(me.post(L + "emails/needs-you/read"))["rows"]
        for row in [row for row in rows if row["sender"].startswith("Packing Offers")]:
            ok(me.post(f"{L}emails/{row['id']}/mark", {"mark": "not_important"}))
        lesson = ok(me.post(L + "lessons/read"))["lessons"][0]["id"]
        sample = "workspaces/trailmate/"
        steps: list[tuple[str, dict[str, Any]]] = [
            (f"{L}lessons/{lesson}/accept", {"text": letter * 300}),
            (f"{L}lessons/teach", {"applies_to": "role:support-triage", "text": letter * 300}),
            (f"{L}chat", {"model_id": "claude", "question": letter * 1_000}),
            ("chat", {"model_id": "claude", "question": letter * 8_000}),
            *(
                (
                    f"{sample}board",
                    {"channel": "project", "kind": "discussion", "body": letter * 1_000, "reply_to": None},
                )
                for _ in range(20)
            ),
            (f"{sample}lessons/teach", {"applies_to": "role:content-writer", "text": letter * 300}),
        ]
        for path, body in steps:
            assert me.post(path, body).status_code < 500, path


def test_half_a_sign_is_no_fault_either() -> None:
    with desk() as (_, me):
        agent = agents(me)["Website Monitor"]
        for path, body in (
            (f"agents/{agent}/ask", b'{"task": "\\ud800 look"}'),
            ("board", b'{"channel": "project", "kind": "request", "body": "\\ud800", "reply_to": null}'),
        ):
            assert me.http.post(f"/api/{L}{path}", content=body).status_code < 500


def test_what_does_not_fit_is_refused_and_changes_nothing() -> None:
    with desk() as (world, me):
        me.get(L + "agents")
        with of_app(world.app._app).store.tx() as tx:
            row = tx.one("SELECT id FROM desks")
            assert row is not None
            state.keep(tx, row["id"], "x", ARABIC * 29_000)
            with pytest.raises(Exception, match=state.FULL):
                state.keep(tx, row["id"], "x", ARABIC * 31_000)
            assert state.read(tx, row["id"], "x") == ARABIC * 29_000


# ---- one visitor and the others


def due(world: World, me: Visitor) -> int:
    async def look() -> int:
        return int(crew_of(of_app(world.app._app)).start_due())

    return int(me.http.portal.call(look))  # type: ignore[union-attr]  # on the app's own loop


def test_a_desk_with_a_fault_does_not_stop_the_agents_of_another(monkeypatch: pytest.MonkeyPatch) -> None:
    with desk() as (world, bad):
        good = world.visitor()
        for me in (bad, good):
            times = {"time": "12:30", "days": DAYS, "task": "Check the website", "on": True}
            put(me, f"{L}agents/{agents(me)['Website Monitor']}/schedule", {"schedule": times})
        store = of_app(world.app._app).store
        with store.tx() as tx:
            first = tx.one("SELECT id FROM desks ORDER BY rowid")
            assert first is not None
            tx.run(
                "UPDATE portal SET data = 'broken' WHERE desk_id = ? AND name = 'live:schedules'", first["id"]
            )
        world.clock.pass_(minutes=31)
        good.get(L + "agent-status")
        assert due(world, good) == 1
        path = f"{L}agents/{agents(good)['Website Monitor']}/tasks"
        until(good, path, lambda found: [one["state"] for one in found["tasks"]] == ["finished"])

        def crash(*_: Any, **__: Any) -> str:
            raise RuntimeError("a fault")

        world.clock.pass_(days=1)
        good.get(L + "agents")
        monkeypatch.setattr(type(crew_of(of_app(world.app._app))), "give", crash)
        assert due(world, good) == 0  # each start alone, and the clock goes on


def test_a_removed_chain_is_forgotten_by_the_clock() -> None:
    with desk() as (world, me):
        world.clock.pass_(hours=19, minutes=5)
        me.get(L + "agents")
        assert due(world, me) == 1  # the full round, at 07:00
        chain = until(me, L + "chains", lambda p: p["chains"][0]["last_run"]["state"] == "finished")[
            "chains"
        ][0]["id"]
        given = yes(me, L + "chains/options", {"change": "remove", "chain_id": chain})
        ok(me.post(f"{L}chains/{chain}/remove", {"credential": given}))
        times = {"time": "07:10", "days": DAYS, "task": "Check the website", "on": True}
        put(me, f"{L}agents/{agents(me)['Website Monitor']}/schedule", {"schedule": times})
        world.clock.pass_(minutes=10)
        me.get(L + "agents")
        assert due(world, me) == 1
        with of_app(world.app._app).store.tx() as tx:
            row = tx.one("SELECT id FROM desks")
            assert row is not None
            assert set(state.read(tx, row["id"], "live:started")) == {"website-monitor"}


def test_a_search_reads_each_line_once_and_leaves_the_app_free(monkeypatch: pytest.MonkeyPatch) -> None:
    looked = 0
    real = plain_text

    def counted(text: str) -> str:
        nonlocal looked
        looked += 1
        return real(text)

    monkeypatch.setattr(folders, "plain_text", counted)
    lines = 3_000
    text = "\n".join(f"\u00e9 one two three {number}" for number in range(lines))
    words = ["one", "two", "three", "absent"]
    assert folders._search({"a.txt": text}, words) == []
    assert looked == lines  # not once for each word
    looked = 0
    assert len(folders._search({"a.txt": text}, words[:3])) == folders.MOST_HITS + 1
    assert looked == folders.MOST_HITS + 1

    async def beside() -> tuple[float, int]:
        """The longest the loop was kept from its other work while a search ran."""
        search = asyncio.create_task(asyncio.to_thread(folders._search, {"a.txt": text * 5}, words))
        longest, turns = 0.0, 0
        while not search.done():
            began = time.monotonic()
            await asyncio.sleep(0)
            longest, turns = max(longest, time.monotonic() - began), turns + 1
        return longest, turns

    _, turns = asyncio.run(beside())
    assert turns > 5  # it ran beside the search, not after it


def test_too_many_searches_are_asked_to_come_again(monkeypatch: pytest.MonkeyPatch) -> None:
    with desk() as (world, me):
        folder = me.get(L + "folders")["folders"][0]["id"]
        path = f"/api/{L}folders/{folder}/search?q=lamp"
        assert me.http.get(path).json()["hits"]
        monkeypatch.setattr(of_app(world.app._app).reading, "full", lambda who, desk_id: True)
        assert refused(me.http.get(path)) == (503, "demo.busy")


def test_an_address_has_its_share_of_the_queue_and_no_more() -> None:
    def guest(address: str) -> Who:
        return Who(address, GUEST)

    async def queue() -> None:
        turns = Turns(1)
        many, other, judge = guest("one"), guest("two"), Who("one", ORGANISER)
        waits: list[asyncio.Task[Any]] = []

        async def wait(who: Who, desk_id: str) -> None:
            waits.append(asyncio.create_task(turns.take(who, desk_id)))
            await asyncio.sleep(0)

        await wait(many, "a")  # under way
        for desk_id in ("a", "b"):  # many desks are still one address
            assert not turns.full(many, desk_id)
            await wait(many, desk_id)
        assert turns.full(many, "c")
        for _ in range(9):  # lists the website check reads: they wait, and never count for more than a share
            await wait(many, "d")
        assert turns.full(many, "c")
        assert not turns.full(other, "e")
        assert not turns.full(judge, "f")
        for address in ("two", "three"):
            await wait(guest(address), address)
            await wait(guest(address), address)
        assert turns.full(guest("four"), "g")  # together there is an end too
        assert not turns.full(judge, "f")
        for one in waits:
            one.cancel()
        await asyncio.gather(*waits, return_exceptions=True)

    asyncio.run(queue())


# ---- full, and still readable


def test_control_characters_are_taken_out_of_what_is_kept() -> None:
    with desk() as (_, me):
        ids = agents(me)
        times = {"time": "09:00", "days": DAYS, "task": "\x01Look\x02", "on": True}
        writer = ids["Content Writer"]
        page = put(me, f"{L}agents/{writer}/schedule", {"schedule": times})
        assert "Look" in {one["task"] for one in page["schedules"]}
        chain = {"name": "c\x01 one", "task": "\x01" * 1_998 + "ab", "steps": list(ids.values())[:2]}
        given = yes(me, L + "chains/options", {"change": "create", "chain": chain})
        kept = ok(me.post(L + "chains", {**chain, "credential": given}))["chains"][-1]
        assert (kept["name"], kept["task"]) == ("c one", "ab")
        empty = {**chain, "task": "\x01\x02"}
        assert me.post(L + "chains/options", {"change": "create", "chain": empty}).status_code == 422


def test_new_words_are_refused_before_the_room_for_notes_is_gone() -> None:
    with desk() as (world, me):
        me.desk()
        with of_app(world.app._app).store.tx() as tx:
            desk_id, value = tx.all("SELECT id FROM desks")[0]["id"], "x" * (state.MAX_NEW + 1)
            with pytest.raises(HTTPException):
                state.keep(tx, desk_id, "it", value, new=True)
            state.keep(tx, desk_id, "it", value)


def test_a_page_is_read_even_when_the_note_about_a_stopped_task_finds_no_room(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with desk() as (world, me):
        task = give(me, "Customer Support", "Answer the emails")
        idle(me)
        name = f"live:task:{task['task_id']}"
        with of_app(world.app._app).store.tx() as tx:
            desk_id = tx.all("SELECT desk_id FROM portal WHERE name = ?", name)[0]["desk_id"]
            kept = state.read(tx, desk_id, name)
            state.keep(tx, desk_id, name, {**kept, "state": "running"})
        real = state.keep

        def no_room(tx: Any, desk_id: str, name: str, value: object, *, new: bool = False) -> None:
            if name.startswith("live:task:"):
                raise HTTPException(409, state.FULL)
            real(tx, desk_id, name, value, new=new)

        monkeypatch.setattr(state, "keep", no_room)
        for page in ("agent-status", "chains", "board", "pulse", "scout", "agents", "proposals"):
            assert me.http.get(f"/api/{L}{page}").status_code == 200, page


def test_five_files_before_the_folder_is_opened_leave_out_the_sample_list() -> None:
    with desk() as (_, me):
        for number in range(5):
            ok(me.http.post("/api/files", params={"name": f"n{number}.txt"}, content=b"hello there"))
        assert me.http.get(f"/api/{L}folders").status_code == 200
        assert len(me.desk()["files"]) == 5
        for title in agents(me):
            assert give(me, title, "Do your job")["state"] == "finished", title


def test_the_chat_keeps_to_the_projects_cap() -> None:
    with desk() as (_, me):
        ok(me.post(L + "settings", {"enabled": True, "cap_minor": 0}))
        before = calls(me)
        for path in (L + "chat", BOARD):
            answer = ask(me, "What waits for me?", path)
            assert "monthly cap" in answer["answer"]
        assert calls(me) == before


# ---- the owner's word


def test_an_agent_switched_off_while_the_scout_looks_stays_off() -> None:
    with desk(Claude(wait=0.3)) as (_, me):
        ok(me.post(L + "scout"))
        writer = agents(me)["Content Writer"]
        ok(me.post(f"{L}agents/{writer}", {"enabled": False, "cap_minor": 100}))
        assert me.post("connections/mailbox", {"on": False}).status_code == 204
        until(me, L + "scout", lambda found: found["state"] != "running")
        page = {one["title"]: one["enabled"] for one in me.get(L + "agents")["agents"]}
        assert (page["Content Writer"], page["Customer Support"]) == (False, True)
        links = {one["id"]: one["on"] for one in me.desk()["setup"]["connections"]}
        assert (links["mailbox"], links["website"]) == (False, True)


def calls(me: Visitor) -> int:
    return int(me.desk()["usage"]["calls"])


def test_the_owners_caps_hold_for_the_website_check_and_the_scout() -> None:
    with desk() as (_, me):
        path = f"{L}agents/{agents(me)['Website Monitor']}"
        ok(me.post(path, {"enabled": True, "cap_minor": 0}))
        assert refused(me.post(f"{path}/ask", {"task": "Check the website"})) == (409, "run.agent_cap_used")
        ok(me.post(L + "settings", {"enabled": True, "cap_minor": 0}))
        for title in ("Website Monitor", "Customer Support", "Content Writer"):
            answer = me.post(f"{L}agents/{agents(me)[title]}/ask", {"task": "Do your work"})
            assert refused(answer) == (409, "run.workspace_cap_used")
        assert refused(me.post(L + "scout")) == (409, "scout.cap")
        assert calls(me) == 0


def test_a_capped_agent_whose_job_is_free_works_without_asking_the_ai() -> None:
    with desk() as (_, me):
        path = f"{L}agents/{agents(me)['Head of Operations']}"
        ok(me.post(path, {"enabled": True, "cap_minor": 0}))
        task = give(me, "Head of Operations", "Write the report")
        assert [one["title"] for one in task["answers"]] == ["The report"]
        task = give(me, "Head of Operations", "What did the work cost?")
        assert (task["state"], "cap is used up" in task["answers"][0]["body"]) == ("failed", True)
        assert calls(me) == 0


def test_what_an_answer_costs_counts_for_the_agent_that_gave_it() -> None:
    with desk() as (_, me):
        give(me, "Head of Operations", "What did the work cost?")
        spent = {one["title"]: one["spent_minor"] for one in me.get(L + "agents")["agents"]}
        assert (spent["Head of Operations"] > 0, spent["Content Writer"]) == (True, 0)


def test_no_label_says_an_agent_never_uses_an_ai() -> None:
    with desk() as (_, me):
        models = {one["title"]: one["model"] for one in me.get(L + "agents")["agents"]}
        assert not any("No AI" in model for model in models.values())
        assert "a new price list" in models["Website Monitor"]
        assert set(BY_ROLE) == {one["role_id"] for one in me.get(L + "agents")["agents"]}


@pytest.mark.parametrize(
    ("moment", "status"),
    [
        ("2026-12-25T10:00:00", 422), ("9999-12-31T23:59:59Z", 200), ("9999-12-31T23:59:59-12:00", 200),
        ("0001-01-01T00:00:00+14:00", 200), ("nonsense", 422),
    ],
)  # fmt: skip
def test_no_moment_is_a_fault(moment: str, status: int) -> None:
    with desk() as (_, me):
        body = {"mark": "not_important", "before": moment}
        assert me.post(L + "emails/mark-all/options", body).status_code == status
        assert me.post(L + "emails/mark-all/undo", {"marked_at": moment}).status_code == status
        email = ok(me.post(L + "emails/needs-you/read"))["rows"][0]["id"]
        assert me.post(f"{L}emails/{email}/unmark", {"marked_at": moment}).status_code == status


def test_long_answers_are_cut_until_they_fit() -> None:
    one = answers.answer("Title", EMOJI * 6_000, [EMOJI * 160 + str(n) for n in range(15)])
    kept = answers.fitting([one, one, one])
    assert state.size(kept) <= answers.MOST_BYTES
    assert [len(found["body"]) > 1_000 for found in kept] == [True] * 3
    short = [answers.answer("Title", "All is well.", ["The desk"])]
    assert answers.fitting(short) == short
