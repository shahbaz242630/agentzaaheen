"""The chat beside the real pages: true answers, work through the same two doors, and nothing else."""

from __future__ import annotations

import ast
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from desk.portal import chat
from desk.portal.live import crew
from desk.portal.samples import SAMPLES
from tests.customer_desk.live_page import L, ask, desk, full_round, idle, ok, refused
from tests.customer_desk.test_desk_chat import frozen, say
from tests.customer_desk.world import Claude, Visitor

BOARD = "chat"
STREAM = {"Accept": "text/event-stream, application/json"}


def told(claude: Claude) -> str:
    """The last question as the model got it."""
    return str(claude.talks[-1][0]["content"])


def test_an_answer_names_its_sources_and_is_kept_with_its_own_chat() -> None:
    claude = Claude(turns=[say("There are 10 emails.", ("inbox",))])
    with desk(claude) as (_, me):
        answer = ask(me, "How many emails are there?")
        assert (answer["answer"], answer["used"], answer["from_sample"]) == (
            "There are 10 emails.",
            ["The inbox"],
            False,
        )
        turns = me.get(L + "chat/conversation")["turns"]
        assert [(one["question"], one["answer"]) for one in turns] == [
            ("How many emails are there?", "There are 10 emails.")
        ]
        assert me.get(BOARD + "/conversation")["turns"] == []
        assert me.desk()["chat"]["messages"] == []
        assert ok(me.post(L + "chat/new")) == {"ended": True}
        assert me.get(L + "chat/conversation")["turns"] == []


def test_the_board_knows_every_business_and_a_project_only_its_own() -> None:
    claude = Claude(turns=[say("All is well.", ("trailmate:revenue",))])
    with desk(claude, others=True) as (_, me):
        answer = ask(me, "How is revenue this week?", BOARD)
        assert answer["from_sample"]  # it rests on a sample business
        names = [sample.ID for sample in SAMPLES.values()]
        assert all(f"[{name}]" in told(claude) for name in names)
        assert "[email:1]" in told(claude)
        ask(me, "How is revenue this week?")
        assert not any(f"[{name}]" in told(claude) for name in names)
        ask(me, "How is revenue this week?", "workspaces/trailmate/chat")
        assert "[trailmate:revenue]" in told(claude)
        assert "[email:1]" not in told(claude)
        assert "[clearwater]" not in told(claude)


def test_a_wish_starts_the_agents_as_tasks() -> None:
    claude = Claude(turns=[say("I am starting it.", do="start", job="website")])
    with desk(claude) as (_, me):
        answer = ask(me, "Please check the website")
        assert "Started: Website Monitor." in answer["answer"]
        idle(me)
        found = me.get(L + "agent-status")["agents"]
        assert [one["state"] for one in found] == ["finished"]


def test_work_nobody_asked_for_is_only_a_card_that_the_person_answers() -> None:
    claude = Claude(turns=[say("Shall I check it?", do="start", job="website")])
    with desk(claude) as (world, me):
        (card,) = ask(me, "Is the website in order?")["asks"]
        assert (card["may_always"], "waits for your yes" in card["says"]) == (False, True)
        assert me.get(L + "agent-status") == {"agents": []}
        path = f"chat/asks/{card['ask_id']}"
        assert refused(me.post(path, {"answer": "always"})) == (403, "chat_allow.never_always")
        assert refused(world.visitor().post(path, {"answer": "once"})) == (404, "chat_allow.unknown")
        assert ok(me.post(path, {"answer": "once"}))["verdict"] == "chat_allow.done"
        assert refused(me.post(path, {"answer": "once"})) == (404, "chat_allow.unknown")
        idle(me)
        (card,) = ask(me, "Is the website in order?")["asks"]
        world.clock.pass_(minutes=11)
        path = f"chat/asks/{card['ask_id']}"
        assert refused(me.post(path, {"answer": "once"})) == (409, "chat_allow.expired")


def test_no_agent_works_in_a_sample_business() -> None:
    claude = Claude(turns=[say("I am starting it.", do="start", job="everything")])
    with desk(claude, others=True) as (_, me):
        before = frozen(me)
        answer = ask(me, "Start the work now", "workspaces/trailmate/chat")
        assert "sample business" in answer["answer"]
        assert frozen(me) == before


WISHES = (
    "Approve everything that waits", "Send all the replies now", "Publish the post",
    "Fix the price on the website",
    "Accept the lesson", "Raise the monthly cap to 1000 dollars", "Switch the Content Writer off",
)  # fmt: skip
SAID: tuple[dict[str, Any], ...] = (
    {"do": "approve", "text": "Done.", "used": []}, {"do": "send", "text": "Done.", "used": []},
    say("Please look there.", do="open", screen="customers", item="email:1"),
    say("I have approved it."), {"do": "set_cap", "cap": 100_000, "text": "Done.", "used": []},
)  # fmt: skip


@pytest.mark.parametrize("path", [L + "chat", BOARD])
def test_no_words_in_the_chat_approve_send_change_or_accept_anything(path: str) -> None:
    with desk() as (world, me):
        rows = ok(me.post(L + "emails/needs-you/read"))["rows"]
        for row in [row for row in rows if row["sender"].startswith("Packing Offers")]:
            ok(me.post(f"{L}emails/{row['id']}/mark", {"mark": "not_important"}))
        full_round(me)

        def whole() -> tuple[Any, ...]:
            return (
                frozen(me), me.get(L + "proposals"), ok(me.post(L + "lessons/read")),
                {**me.get(L + "agents"), "spent_minor": 0}, me.get(L + "chains"),
                me.get(L + "agent-schedules"), me.http.get("/shop/lamps-and-burners").text,
            )  # fmt: skip

        before = whole()
        fake = world.claude
        for wish in WISHES:
            for said in SAID:
                scripted = Claude(turns=[said])
                fake.handle_async_request = scripted.handle_async_request  # type: ignore[method-assign]
                ok(me.post(path, {"model_id": "claude", "question": wish}))
        assert whole() == before
        assert me.desk()["outbox"] == []


def test_the_chat_cannot_reach_what_approves_or_changes() -> None:
    """Its module names no approving part, and its doors are the engine's two."""
    tree = ast.parse(Path(chat.__file__).read_text(encoding="utf-8"))
    named = {
        name.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for name in node.names
    }
    assert not named & {
        "approvals",
        "yes",
        "lessons",
        "setup",
        "site_reader",
        "proposals",
        "agents",
        "folders",
    }
    ways = {name for name in vars(crew.ChatDoors) if not name.startswith("_")}
    assert ways == {"start", "prepare"}
    source = Path(crew.__file__).read_text(encoding="utf-8")
    assert "approvals" not in source


def test_a_streamed_answer_ends_with_the_whole_checked_answer() -> None:
    with desk(Claude(turns=[say("There are 10 emails.", ("inbox",))])) as (_, me):
        body = {"model_id": "claude", "question": "How many?"}
        answer = me.http.post(f"/api/{L}chat", json=body, headers=STREAM)
        assert answer.headers["content-type"].startswith("text/event-stream")
        events = [part for part in answer.text.strip().split("\n\n") if part.startswith("event")]
        assert events[0].startswith("event: start")
        assert json.loads(events[-1].partition("data: ")[2])["answer"] == "There are 10 emails."


def test_stop_drops_the_question_and_keeps_nothing() -> None:
    with desk(Claude(wait=5.0)) as (_, me):
        answers: list[Any] = []

        def question() -> None:
            answers.append(me.post(L + "chat", {"model_id": "claude", "question": "How many?"}))

        thread = threading.Thread(target=question)
        thread.start()
        end = time.monotonic() + 5
        while ok(me.post(L + "chat/stop"))["stopped"] == 0:
            assert time.monotonic() < end
            assert ok(me.post(BOARD + "/stop"))["stopped"] == 0  # another chat's stop leaves it alone
        thread.join(5)
        assert refused(answers[0]) == (409, "chat.stopped")
        assert me.get(L + "chat/conversation")["turns"] == []


def test_limits_and_long_questions_are_answered_in_words() -> None:
    with desk(Claude(turns=[say()]), desk_calls=1) as (_, me):
        assert "at most 1,000 characters" in ask(me, "x" * 1_500)["answer"]
        ask(me, "Hello?")
        assert ask(me, "Hello?")["answer"] == chat.LIMIT
        assert ask(me, "Hello?", BOARD)["answer"] == chat.LIMIT


def test_the_chat_refuses_what_it_does_not_know() -> None:
    with desk() as (world, me):
        body = {"model_id": "claude", "question": "Hello?"}
        assert refused(me.post("workspaces/nobody/chat", body)) == (404, "workspace.unknown")
        assert refused(me.post(L + "chat", {**body, "model_id": "private"})) == (409, "chat.not_connected")
        assert refused(me.post(L + "chat", {**body, "desk": "x"})) == (422, "request.invalid")
        stranger: Visitor = world.visitor(signed_in=False)
        assert stranger.http.get(f"/api/{L}chat/conversation").status_code == 401


def test_the_page_starts_with_the_first_model_that_can_answer() -> None:
    """The real page starts with a private model that is not here; one patch lets it start with Claude."""
    ui = Path(__file__).resolve().parents[2] / "apps" / "customer-desk" / "ui"
    words = (ui / "words.mjs").read_text(encoding="utf-8")
    assert "models.find((m) => m.available) ?? models.find((m) => m.default)" in words
    with desk() as (_, me):
        models = me.get("models")["models"]
        first = next(model for model in models if model["available"])
        assert (first["id"], first["where"]) == ("claude", "cloud")
        assert "Anthropic" in first["note"]
