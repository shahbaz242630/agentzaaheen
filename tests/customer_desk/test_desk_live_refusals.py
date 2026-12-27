"""The live business's edges on its own screens: refusals, empty states, and what is not there any more."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from desk.board import SYSTEM as BOARD_SYSTEM
from desk.portal.live import proposals, scout
from desk.world import of_app
from tests.customer_desk.live_page import (
    Held,
    L,
    Scripted,
    agents,
    desk,
    drafts,
    full_round,
    give,
    idle,
    ok,
    refused,
    yes,
)
from tests.customer_desk.world import Visitor, World, message

TIMES = {"time": "09:30", "days": ["monday"]}
BRIEF = {"brief": "We sell lamps.", "documents": [], "agents": [], "cap_minor": 500, "board": True}


class Judged(Scripted):
    """The scripted model, with a Board that always says the same."""

    def __init__(self, said: str) -> None:
        super().__init__()
        self._said = said

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(await request.aread())
        if body["system"][0]["text"] == BOARD_SYSTEM:
            return message(self._said)
        return await super().handle_async_request(request)


def put(me: Visitor, path: str, body: dict[str, Any]) -> httpx.Response:
    return me.http.put(f"/api/{L}{path}", json=body)  # type: ignore[no-any-return]


def change_behind(world: World, guard: str, statement: str, *values: str) -> None:
    """Change what the database lets nobody change without a yes, as if the world had moved on meanwhile."""
    with of_app(world.app._app).store.tx() as tx:
        tx.run(f"DROP TRIGGER {guard}")
        assert tx.run(statement, *values) == 1


# ---- agents and their switches


def test_an_agent_cannot_be_added_twice_nor_one_that_does_not_run_here() -> None:
    with desk() as (_, me):
        role = me.get(L + "agents")["agents"][0]["role_id"]
        for one, code in ((role, "agents.already_given"), ("seo-writer", "agents.not_allowed")):
            assert refused(me.post(L + "agents", {"role_id": one})) == (409, code)
        support = agents(me)["Customer Support"]
        assert me.get(L + "email-draft-grants") == {"agents": [support]}
        assert me.get(L + "agent-tools") == []
        off = me.post(f"{L}agents/{support}/email-draft/remove")
        assert refused(off) == (409, "tool_grant.not_allowed")


def test_a_paused_project_goes_on_only_with_a_yes_to_exactly_that() -> None:
    with desk() as (_, me):
        ok(me.post(L + "settings", {"enabled": False, "cap_minor": None}))
        on = {"enabled": True, "cap_minor": 700}
        assert refused(me.post(L + "settings", on)) == (403, "yes.needs_passkey")
        given = yes(me, L + "settings/options", {**on, "cap_minor": 600})
        assert refused(me.post(L + "settings", {**on, "credential": given})) == (403, "agents.passkey_failed")
        assert me.get(L + "agents")["enabled"] is False
        given = yes(me, L + "settings/options", on)
        page = ok(me.post(L + "settings", {**on, "credential": given}))
        assert (page["enabled"], page["cap_minor"]) == (True, 700)


def test_the_answers_page_shows_only_tasks_that_ended() -> None:
    with desk() as (_, me):
        path = f"{L}agents/{agents(me)['Head of Operations']}/answers"
        assert me.get(path) == {"working": False, "runs": []}
        task = give(me, "Head of Operations", "Write the report")
        page = me.get(path)
        assert [one["run_id"] for one in page["runs"]] == [task["task_id"]]
        assert page["working"] is False


def test_the_first_pages_own_run_counts_as_working() -> None:
    claude = Held()
    with desk(claude) as (_, me):
        assert me.post("run", {"job": "inbox"}).status_code == 202
        status = me.get(L + "agent-status")["agents"]
        assert [(one["agent_id"], one["state"]) for one in status] == [
            (agents(me)["Customer Support"], "running")
        ]
        claude.held = False
        me.finish()
        assert me.get(L + "agent-status") == {"agents": []}


# ---- chains


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"name": "a/b"}, "chain.bad_name"),
        ({"task": "  "}, "chain.bad_task"),
        ({"steps": ["one", "two"]}, "chain.unknown_agent"),
    ],
)
def test_a_chain_that_cannot_run_is_not_made(change: dict[str, Any], code: str) -> None:
    with desk() as (_, me):
        chain = {"name": "Two", "task": "Look", "steps": list(agents(me).values())[:2], **change}
        assert refused(me.post(L + "chains/options", {"change": "create", "chain": chain})) == (422, code)
        assert refused(me.post(L + "chains", chain)) == (422, code)
        assert len(me.get(L + "chains")["chains"]) == 1


def test_a_chain_is_changed_timed_paused_and_goes_on_only_with_its_own_yes() -> None:
    with desk() as (_, me):
        path, ask = f"{L}chains/{me.get(L + 'chains')['chains'][0]['id']}", L + "chains/options"
        chain_id = path.rpartition("/")[2]
        chain = {"name": "Short", "task": "Look", "steps": list(agents(me).values())[2:]}
        given = yes(me, ask, {"change": "edit", "chain_id": chain_id, "chain": chain})
        edit = me.http.patch(f"/api/{path}", json={**chain, "credential": given})
        assert [step["title"] for step in ok(edit)["chains"][0]["steps"]] == list(agents(me))[2:]
        assert refused(me.post(f"{path}/resume", {})) == (409, "chain.not_paused")
        ok(me.post(f"{path}/pause"))
        assert refused(me.post(f"{path}/resume", {})) == (403, "yes.needs_passkey")
        given = yes(me, ask, {"change": "resume", "chain_id": chain_id})
        assert ok(me.post(f"{path}/resume", {"credential": given}))["chains"][0]["state"] == "on"
        for times in (TIMES, None):
            given = yes(me, ask, {"change": "schedule", "chain_id": chain_id, "schedule": times})
            page = ok(me.http.put(f"/api/{path}/schedule", json={"schedule": times, "credential": given}))
            assert page["chains"][0]["schedule"] == times
        assert refused(me.post(ask, {"change": "edit", "chain_id": chain_id})) == (422, "request.invalid")
        assert refused(me.post(ask, {"change": "remove", "chain_id": "gone"})) == (404, "chain.unknown")
        assert refused(me.post(ask, {"change": "remove"})) == (422, "request.invalid")


def test_a_schedule_needs_words_and_switching_one_off_says_so() -> None:
    with desk() as (_, me):
        path = f"{L}agents/{agents(me)['Content Writer']}/schedule/options"
        empty = {"schedule": {**TIMES, "task": "\x01", "on": True}}
        assert refused(me.post(path, empty)) == (422, "request.invalid")
        off = ok(me.post(path, {"schedule": {**TIMES, "task": "Write", "on": False}}))
        assert "does not start by itself any more" in off["options"]["says"]


# ---- the set-up


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"brief": " \x01 "}, "setup.bad_brief"),
        ({"documents": ["not-there.md"]}, "setup.bad_documents"),
        ({"agents": [{"role_id": "seo-writer", "schedule": None}]}, "setup.bad_agents"),
        ({"agents": [{"role_id": "support-triage", "schedule": None}] * 2}, "setup.bad_agents"),
        ({"cap_minor": 0}, "setup.bad_cap"),
    ],
)
def test_a_setup_that_does_not_fit_is_refused(change: dict[str, Any], code: str) -> None:
    with desk() as (_, me):
        body = {"setup": {**BRIEF, **change}}
        assert refused(me.post(L + "setup/options", body)) == (422, code)
        assert refused(put(me, "setup", body)) == (422, code)
        assert me.get(L + "setup")["approved"] is None


def test_an_approved_setup_switches_its_agents_on_with_their_times() -> None:
    with desk() as (_, me):
        ids = agents(me)
        ok(me.post(f"{L}agents/{ids['Content Writer']}", {"enabled": False, "cap_minor": 100}))
        times = {**TIMES, "task": "Write a post", "on": True}
        chosen = [
            {"role_id": "content-writer", "schedule": times},
            {"role_id": "website-monitor", "schedule": None},
        ]
        body = {"setup": {**BRIEF, "agents": chosen}}
        options = ok(me.post(L + "setup/options", body))["options"]
        assert "switch on Content Writer, Website Monitor" in options["says"]
        given = {"demo": True, "challenge": options["challenge"]}
        ok(put(me, "setup", {**body, "credential": given}))
        assert all(one["enabled"] for one in me.get(L + "agents")["agents"])
        found = {one["agent_id"]: one for one in me.get(L + "agent-schedules")["schedules"]}
        assert found[ids["Content Writer"]] == {"agent_id": ids["Content Writer"], **times}
        assert found[ids["Website Monitor"]]["on"] is False


def test_the_scouts_report_on_documents_that_say_little_promises_nothing() -> None:
    nothing: dict[str, Any] = {
        "result": {"clear": False, "business": None, "runs_on": [], "needs": [], "dropped": 2,
                   "missing": ["What you sell"]},
        "areas": [], "links": [], "suggested": [],
    }  # fmt: skip
    told = scout.report(nothing)
    assert told["brief"] == ""
    assert "do not show yet" in told["summary"]
    assert not any(role["recommend"] for role in told["roles"])
    assert "2 did not stand there" in told["notes"][0]
    assert told["notes"][-1] == "It would help to have: What you sell"
    line = {"text": "You sell lamps.", "quote": "", "file": "a.md"}
    known = {**nothing["result"], "clear": True, "business": line, "needs": [], "missing": []}
    told = scout.report({**nothing, "result": known, "areas": [{**line, "id": "customers"}]})
    assert told["summary"] == "You sell lamps."
    assert next(role for role in told["roles"] if role["recommend"])["reason"] == "You sell lamps."
    assert "It has" not in told["brief"]
    assert "Always: nothing is sent" in told["brief"]


# ---- the folder


def test_the_folder_is_read_closed_and_opened_again_with_a_yes() -> None:
    with desk() as (_, me):
        path = f"{L}folders/{me.get(L + 'folders')['folders'][0]['id']}"
        entries = me.get(f"{path}/list")["entries"]
        name = entries[0]["name"]
        page = me.get(f"{path}/read?path={name}")
        assert (page["name"], len(page["text"].encode())) == (name, entries[0]["size"])
        assert refused(me.http.get(f"/api/{path}/read?path=secret.txt")) == (404, "bridge.not_found")
        assert refused(me.http.get(f"/api/{path}/list?path=deeper")) == (404, "bridge.not_found")
        assert refused(me.http.get(f"/api/{path}/search?q=%20")) == (422, "bridge.bad_query")
        off = ok(me.http.delete(f"/api/{path}"))["folders"][0]
        assert (off["setting"], off["status"], off["indexed_at"]) == ("off", None, None)
        assert refused(me.http.get(f"/api/{path}/list")) == (404, "bridge.not_found")
        assert refused(me.http.get(f"/api/{path}/read?path={name}")) == (404, "bridge.not_found")
        assert me.get(f"{path}/search?q=candle") == {"hits": [], "cut": False}
        assert refused(me.post(f"{path}/setting", {"setting": "local_only"})) == (409, "bridge.demo_local")
        given = yes(me, f"{path}/setting/options", {"setting": "our_server"})
        on = ok(me.post(f"{path}/setting", {"setting": "our_server", "credential": given}))
        assert on["folders"][0]["setting"] == "our_server"
        assert me.get(f"{path}/search?q=candle")["hits"]


def test_no_folder_of_the_visitors_computer_is_taken() -> None:
    with desk() as (_, me):
        for path in ("folders", "folders/options"):
            answer = me.post(L + path, {"path": "C:/Users", "setting": "our_server"})
            assert refused(answer) == (409, "bridge.demo")


def test_the_list_of_what_went_to_the_ai_names_the_agents_that_read() -> None:
    with desk() as (_, me):
        assert me.get(L + "left-laptop")["records"] == []
        give(me, "Website Monitor", "Check the website")
        give(me, "Head of Operations", "Write the report")  # it reads no file
        assert [one["why"] for one in me.get(L + "left-laptop")["records"]] == ["for Website Monitor's task"]


def test_a_look_without_the_price_list_says_that_it_is_missing() -> None:
    with desk() as (_, me):
        path = f"{L}folders/{me.get(L + 'folders')['folders'][0]['id']}"
        for there in (True, False):
            if not there:
                ok(me.http.delete(f"/api/{path}"))
            ok(me.post(L + "scout"))
            while (view := me.get(L + "scout"))["state"] == "running":
                pass
            assert any("price list" in note for note in view["report"]["notes"]) is not there


# ---- the other pages


def test_the_summary_pages_are_empty_before_the_first_report_and_name_only_its_day() -> None:
    with desk() as (_, me):
        today = "2026-12-23"
        assert me.get(L + "summaries")["days"] == []
        assert me.get(L + "summaries/days") == {"connected": True, "today": today, "days": []}
        assert me.get(f"{L}summaries/day/{today}")["summary"] is None
        full_round(me)
        assert me.get(L + "summaries/days")["days"] == [today]
        assert me.get(f"{L}summaries/day/{today}")["summary"]["day"] == today
        assert me.get(f"{L}summaries/day/2026-12-22")["summary"] is None
        assert me.get(L + "activity")["changes"]
        assert me.get(L + "activity?day=2026-12-22") == {
            "connected": True,
            "day": "2026-12-22",
            "changes": [],
        }


def test_the_project_cannot_be_archived() -> None:
    with desk() as (_, me):
        for path in ("archive", "archive/options"):
            assert refused(me.post(L + path)) == (409, "demo.not_here")


def test_the_owners_message_answers_a_conversation_that_is_there() -> None:
    with desk() as (_, me):
        post = {"channel": "help", "kind": "discussion", "body": "Hello", "reply_to": None}
        for body in (" \x01 ", "x" * 1_001):
            assert refused(me.post(L + "board", {**post, "body": body})) == (422, "request.invalid")
        assert refused(me.post(L + "board", {**post, "reply_to": "gone"})) == (404, "board.no_such_message")
        first = ok(me.post(L + "board", post))["message"]
        again = ok(me.post(L + "board", {**post, "channel": "board", "reply_to": first["id"]}))["message"]
        assert (again["thread_id"], again["channel"], again["answers"]) == (first["id"], "help", True)
        assert {one["id"] for one in me.get(L + "board")["messages"]} >= {first["id"], again["id"]}


# ---- the Board that gives no usable answer, or is never content


def test_a_draft_the_board_could_not_read_says_so_everywhere() -> None:
    with desk(Judged("no verdict at all")) as (_, me):
        task = give(me, "Content Writer", "Write a post")
        assert "left out of the last look" in str(task["answers"])
        (post,) = me.get(L + "proposals")["proposals"]
        assert (post["tool"], post["status"]) == ("website.post", "proposed")
        assert "could not read this one" in str(me.get(L + "board")["messages"])
        lines = me.get("logs?level=info&days=1&project=desert-rose")["lines"]
        assert any("The Board did not read the post" in line["what"] for line in lines)


def test_a_board_that_is_never_content_gets_no_post_offered() -> None:
    never = json.dumps({"verdict": "needs_changes", "points": ["Say what it costs"]})
    with desk(Judged(never)) as (_, me):
        task = give(me, "Content Writer", "Write a post")
        assert (task["state"], task["answers"][1]["title"]) == ("finished", "No new post")
        assert "nothing good enough" in task["answers"][1]["body"]
        said = str(me.get(L + "board")["messages"])
        assert "There is no post this time" in said
        assert "Say what it costs" in said
        assert me.get(L + "proposals")["proposals"] == []
        assert full_round(me)["state"] == "finished"  # the report comes all the same


def test_a_reply_the_board_never_liked_is_offered_and_says_so() -> None:
    never = json.dumps({"verdict": "needs_changes", "points": ["Name the day."]})
    note = "The Board is not satisfied with this reply: Name the day"
    with desk(Judged(never)) as (_, me):
        task = give(me, "Customer Support", "Read the inbox")
        assert "The Board is not satisfied with it: Name the day." in task["answers"][1]["body"]
        assert "The customer waits, so I leave it to the owner" in str(me.get(L + "board")["messages"])
        found = drafts(me)
        assert found
        assert all(note in one["email"]["rule_ids"] for one in found)
        body = {"body": "Hello,\n\nWe look at it today."}
        ok(me.post(f"{L}email-drafts/{found[0]['id']}/edit", body))  # now the words are the owner's
        assert sum(note in one["email"]["rule_ids"] for one in drafts(me)) == len(found) - 1


# ---- proposals and lessons


def test_a_fix_for_a_page_that_changed_meanwhile_is_not_carried_out() -> None:
    with desk() as (world, me):
        give(me, "Website Monitor", "Check the website")
        fix = next(p for p in me.get(L + "proposals")["proposals"] if p["server_tool"] == "Change a price")
        path = f"{L}proposals/{fix['id']}"
        given = yes(me, f"{path}/options")
        now, before = (
            "UPDATE site_blocks SET price = '77' WHERE price = ? AND size = ?",
            fix["arguments"]["before"],
        )
        with of_app(world.app._app).store.tx() as tx:
            size = tx.all("SELECT size FROM site_blocks WHERE price = ?", before)[0]["size"]
        change_behind(world, "blocks_need_approval", now, before, size)
        answer = ok(me.post(f"{path}/approve", {"credential": given}))
        assert (answer["verdict"], answer["outcome"]) == ("proposal.send_failed", "mcp_call.bad_arguments")
        still = next(one for one in answer["proposals"] if one["id"] == fix["id"])
        assert still["status"] == "proposed"
        assert refused(me.post(f"{path}/again")) == (409, "proposal.not_failed")
        assert refused(me.post(L + "proposals/gone/again")) == (404, "proposal.unknown")


def test_a_taught_lesson_is_set_aside_switched_and_deleted() -> None:
    with desk() as (_, me):
        body = {"applies_to": "role:content-writer", "text": "Keep every post short and friendly."}
        first = ok(me.post(L + "lessons/teach", body))
        assert ok(me.post(L + "lessons/teach", body))["id"] == first["id"]  # the same words are one lesson
        path = f"{L}lessons/{first['id']}"
        for step, status in (("switch-off", "off"), ("switch-on", "active"), ("set-aside", "set_aside")):
            assert ok(me.post(f"{path}/{step}"))["status"] == status
        own = {"text": "Always write in simple words."}
        assert ok(me.post(f"{path}/accept", own))["text"] == own["text"]
        email = me.desk()["emails"][0]["id"]
        assert ok(me.post(f"{path}/dismiss", {"message_id": email})) == {"dismissed": True}
        assert refused(me.post(f"{path}/dismiss", {"message_id": "gone"})) == (404, "lesson.unknown")
        file = me.post(L + "lessons/export")
        assert "lessons-desert-rose.json" in file.headers["Content-Disposition"]
        assert [one["id"] for one in file.json()] == [first["id"]]
        assert ok(me.post(f"{path}/delete")) == {"deleted": True}
        assert ok(me.post(L + "lessons/read"))["lessons"] == []


def test_a_desk_keeps_only_so_many_lessons(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(proposals, "MOST_LESSONS", 1)
    with desk() as (_, me):
        body = {"applies_to": "role:support-triage", "text": "Always thank the customer first."}
        ok(me.post(L + "lessons/teach", body))
        more = {**body, "text": "Use the customer's first name."}
        assert refused(me.post(L + "lessons/teach", more)) == (422, "lesson.too_many")
        assert len(ok(me.post(L + "lessons/read"))["lessons"]) == 1


# ---- emails


def test_the_email_lists_show_marks_and_a_second_mark_changes_nothing() -> None:
    with desk() as (_, me):
        assert ok(me.post(L + "emails/marked/read"))["total"] == 0
        rows = ok(me.post(L + "emails/recent/read"))["rows"]
        assert all(row["mark"] is None for row in rows)
        path = f"{L}emails/{rows[0]['id']}/mark"
        assert ok(me.post(path, {"mark": "dealt_with"}))["marked"] == 1
        assert ok(me.post(path, {"mark": "not_important"}))["marked"] == 0  # it waits no more
        (marked,) = ok(me.post(L + "emails/marked/read"))["rows"]
        assert (marked["id"], marked["mark"], marked["marked_by"]) == (rows[0]["id"], "dealt_with", "You")
        recent = {row["id"]: row["mark"] for row in ok(me.post(L + "emails/recent/read"))["rows"]}
        assert recent[rows[0]["id"]] == "dealt_with"
        reply = {"body": "Thank you, we will call you."}
        ok(me.post(f"{L}emails/{rows[0]['id']}/reply-draft", reply))
        assert ok(me.post(L + "emails/marked/read"))["total"] == 0  # a reply takes the mark away


def test_a_mark_turns_the_waiting_reply_down() -> None:
    with desk() as (_, me):
        give(me, "Customer Support", "Sort the emails")
        for mark in ("not_important", "dealt_with"):
            chosen = drafts(me)[0]["email"]["id"]
            listed = {row["id"] for row in ok(me.post(L + "emails/needs-you/read"))["rows"]}
            assert chosen not in listed  # it waits on the Proposals tab, and can be marked all the same
            ok(me.post(f"{L}emails/{chosen}/mark", {"mark": mark}))
            assert chosen not in {one["email"]["id"] for one in drafts(me)}
        assert me.desk()["outbox"] == []


def test_a_second_reply_in_the_owners_words_replaces_the_first() -> None:
    with desk() as (_, me):
        give(me, "Customer Support", "Sort the emails")
        draft = drafts(me)[0]
        assert ok(me.post(f"{L}email-drafts/{draft['id']}/copied"))["verdict"] == "email_draft.copied"
        path = f"{L}emails/{draft['email']['id']}/reply-draft"
        page = ok(me.post(path, {"body": "We will call you."}))["page"]
        (mine,) = [one for one in page["drafts"] if one["email"]["id"] == draft["email"]["id"]]
        assert (mine["body"], mine["edited_by"]) == ("We will call you.", "You")
        assert me.get(L + "email-drafts")["waiting"] == len(page["drafts"])
        given = yes(me, f"{L}email-drafts/{mine['id']}/send/options")
        assert ok(me.post(f"{L}email-drafts/{mine['id']}/send", {"credential": given}))["sent"]
        assert refused(me.post(path, {"body": "And more"})) == (409, "email_draft.already_decided")
        assert len(ok(me.post(L + "email-sends/read"))["sends"]) == 1


def test_a_reply_whose_order_changed_meanwhile_is_not_sent() -> None:
    with desk() as (world, me):
        give(me, "Customer Support", "Sort the emails")
        draft = next(one for one in drafts(me) if "delivery of DR-1042" in one["to"])
        path = f"{L}email-drafts/{draft['id']}/send"
        given = yes(me, f"{path}/options")
        late = "UPDATE orders SET status = 'delivered' WHERE number = ?"
        change_behind(world, "orders_need_approval", late, "DR-1042")
        answer = ok(me.post(path, {"credential": given}))
        assert (answer["sent"], answer["reached"]) == (False, "no")
        assert "The order changed" in answer["says"]
        assert me.desk()["outbox"] == []
        assert draft["id"] in {one["id"] for one in drafts(me)}


def test_the_smaller_parts_of_the_email_tab() -> None:
    with desk() as (_, me):
        assert ok(me.post(L + "emails/shared/read"))["connections"] == []
        assert ok(me.post(L + "email-settings/read"))["may_change"] is False
        assert ok(me.post(L + "email-retriage/read"))["may_ask"] is False
        assert me.get(L + "board/email-reports") == {"messages": []}
        full_round(me)
        idle(me)
        (report,) = ok(me.post(L + "board/email-reports/read"))["messages"]
        assert report["author"] == "email-report"
        assert "All work so far cost USD" in report["body"]
        assert "**" not in report["body"]
        assert me.get(L + "board/email-reports")["messages"] == [report]
