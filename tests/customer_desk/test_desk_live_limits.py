"""What one visitor can do to the others, or past the owner: long words, slow searches, times and caps."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from desk.portal import state
from desk.portal.live import answers, folders
from desk.portal.live.crew import crew_of
from desk.portal.live.roles import BY_ROLE
from desk.words import plain_text
from desk.world import of_app
from tests.customer_desk.live_page import L, agents, desk, give, ok, refused, until, yes
from tests.customer_desk.test_desk_chat import say
from tests.customer_desk.world import Claude, Visitor, World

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
        monkeypatch.setattr(of_app(world.app._app).reading, "waiting", lambda role: folders.SEARCHES_WAITING)
        assert refused(me.http.get(path)) == (503, "demo.busy")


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
