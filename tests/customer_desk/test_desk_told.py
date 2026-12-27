"""What every page says must be true and agree: what four testers found (27 Dec 2026)."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from desk.store import Store
from desk.words import shortened
from tests.customer_desk.live_page import (
    L,
    agents,
    ask,
    desk,
    drafts,
    full_round,
    give,
    ok,
    refused,
    until,
    yes,
)
from tests.customer_desk.world import Claude, Visitor

type Json = dict[str, Any]
SUGGESTED = ("Summarise yesterday's actions", "What is escalated to me?", "How is revenue this week?")
FIRST = "Which of my businesses needs me first, and why?"


def fixes(me: Visitor, name: str = "") -> list[Json]:
    found = me.get(L + "proposals")["proposals"]
    return [one for one in found if name in one["server_tool"]]


def approve(me: Visitor, one: Json) -> None:
    path = f"{L}proposals/{one['id']}"
    done = ok(me.post(f"{path}/approve", {"credential": yes(me, f"{path}/options")}))
    assert done["verdict"] == "proposal.sent"


def card(me: Visitor, name: str) -> Json:
    return dict(next(one for one in me.get("workspaces/desert-rose")["cards"] if one["id"] == name))


# ---- the website


def test_a_fault_whose_fix_was_turned_down_is_never_called_fine() -> None:
    with desk() as (_, me):
        give(me, "Website Monitor", "Check the website")
        for one in fixes(me):
            ok(me.post(f"{L}proposals/{one['id']}/reject"))
        left = len(fixes(me))
        assert left > 1
        said = give(me, "Website Monitor", "Check the website")["answers"][-1]
        assert said["title"] == f"{left} things are still wrong, left as you decided"
        assert "because you turned the fix down" in said["body"]
        assert "Nothing is wrong" not in said["body"]
        shown = card(me, "own-website")
        assert {one["tone"] for one in shown["entries"]} == {"warn"}
        assert all("left as it is" in one["text"] for one in shown["entries"])
        assert {m["label"]: m["value"]["value"] for m in shown["metrics"]}["Left as it is"] == left
        report = give(me, "Head of Operations", "Write the report")["answers"][-1]["body"]
        assert report.count("you turned the fix down") == left
        assert me.get("workspaces/desert-rose")["project"]["health"] == "warn"


def test_the_strip_says_what_was_found_and_what_is_left() -> None:
    with desk() as (_, me):
        full_round(me)
        before = me.get("setup")["round"]
        assert before["website_faults"] == before["faults_left"] > 0
        approve(me, fixes(me, "price")[0])
        after = me.get("setup")["round"]
        assert after["website_faults"] == before["website_faults"]
        assert after["faults_left"] == before["faults_left"] - 1


def test_a_fix_the_agent_took_back_is_not_shown_as_the_owners_no() -> None:
    with desk() as (_, me):
        give(me, "Website Monitor", "Check the website")
        assert fixes(me, "price")
        for one in me.get(L + "files")["files"]:
            ok(me.post(f"{L}files/{one['id']}/remove"))
        give(me, "Website Monitor", "Check the website")
        assert fixes(me, "price") == []
        week = ok(me.post(L + "board-approvals/read"))["week"]
        assert week["by_people"] == 0


def test_each_proposal_keeps_the_time_it_was_made() -> None:
    with desk() as (world, me):
        give(me, "Website Monitor", "Check the website")
        made = {one["id"]: one["created_at"] for one in fixes(me)}
        world.clock.pass_(minutes=20)
        give(me, "Website Monitor", "Check the website")
        assert made == {one["id"]: one["created_at"] for one in fixes(me)}
        assert all(made.values())


def test_no_post_is_offered_twice() -> None:
    def open_posts(me: Visitor) -> list[Json]:
        return [one for one in fixes(me, "post") if one["status"] == "proposed"]

    with desk() as (_, me):
        titles = []
        for _ in range(5):
            give(me, "Content Writer", "Write a post")
            (offer,) = open_posts(me)
            titles.append(offer["arguments"]["title"])
            approve(me, offer)
        assert len(set(titles)) == 5
        task = give(me, "Content Writer", "Write a post")  # the script knows no sixth
        assert open_posts(me) == []
        assert "nothing good enough" in task["answers"][1]["body"]


def test_a_post_the_owner_turned_down_does_not_come_back() -> None:
    with desk() as (_, me):
        titles = []
        for _ in range(3):
            give(me, "Content Writer", "Write a post")
            offer = next(one for one in fixes(me, "post") if one["status"] == "proposed")
            titles.append(offer["arguments"]["title"])
            ok(me.post(f"{L}proposals/{offer['id']}/reject", {"reason": "not now please"}))
        assert len(set(titles)) == 3


def test_the_writer_is_told_what_was_turned_down_and_the_same_words_are_refused() -> None:
    text = "Gift wrap is free on request."
    old: Json = {"title": "Wrapped", "text": text, "facts_used": ["policy:gifts"]}
    claude = Claude(turns=[old, old, {**old, "title": "Other"}, {**old, "title": "Third"}])
    with desk(claude) as (_, me):
        give(me, "Content Writer", "Write a post")
        (offer,) = fixes(me, "post")
        ok(me.post(f"{L}proposals/{offer['id']}/reject"))
        me.work("content")
        asked = [talk[0]["content"] for talk in claude.talks]
        assert "Titles the owner turned down: Wrapped." in asked[-1]
        assert [one["status"] for one in fixes(me, "post")] == ["rejected"]


# ---- the folder


def folder(me: Visitor) -> str:
    return f"{L}folders/{me.get(L + 'folders')['folders'][0]['id']}"


def bring(me: Visitor, name: str, text: bytes) -> int:
    return int(me.http.post("/api/files", params={"name": name}, content=text).status_code)


@pytest.mark.parametrize("how", ["off", "disconnect"])
def test_a_closed_folder_keeps_the_files_and_nothing_reads_them(how: str) -> None:
    with desk() as (_, me):
        path = folder(me)
        assert bring(me, "mine.txt", b"The blue lamp is in the window.") == 200
        before = me.get(L + "files")["files"]
        if how == "off":
            ok(me.post(f"{path}/setting", {"setting": "off"}))
        else:
            ok(me.http.delete(f"/api/{path}"))
        assert me.get(L + "folders")["folders"][0]["setting"] == "off"
        assert me.get(L + "files") == {"files": [], "most": 5, "kept": len(before)}
        assert me.desk()["files"] == []
        assert "no price list" in give(me, "Website Monitor", "Check the website")["answers"][-1]["body"]
        given = yes(me, f"{path}/setting/options", {"setting": "our_server"})
        ok(me.post(f"{path}/setting", {"setting": "our_server", "credential": given}))
        assert me.get(L + "files")["files"] == before
        assert me.get(f"{path}/search?q=blue lamp")["hits"]


def test_one_file_can_be_taken_out_and_its_clash_goes_with_it() -> None:
    clash = b"item,size,price_aed\nBrass lamp,,999\nCandle set,medium,77\n"
    with desk() as (_, me):
        me.get(L + "folders")
        assert bring(me, "other-prices.csv", clash) == 200
        give(me, "Website Monitor", "Check the website")
        assert "different prices" in str(card(me, "own-website"))
        for n in range(3):
            assert bring(me, f"more-{n}.txt", b"Lamps") == 200
        assert bring(me, "one-too-many.txt", b"Lamps") == 409
        held = me.get(L + "files")
        assert (len(held["files"]), held["most"], held["kept"]) == (5, 5, 0)
        mine = next(one for one in held["files"] if one["name"] == "other-prices.csv")
        assert mine.keys() == {"id", "name", "size", "lines", "prices", "sample"}
        assert mine["sample"] is False
        after = ok(me.post(f"{L}files/{mine['id']}/remove"))
        assert mine["id"] not in {one["id"] for one in after["files"]}
        assert refused(me.post(f"{L}files/{mine['id']}/remove")) == (404, "file.unknown")
        assert bring(me, "one-too-many.txt", b"Lamps") == 200
        give(me, "Website Monitor", "Check the website")
        assert "different prices" not in str(card(me, "own-website"))


def test_an_empty_file_has_a_reason_of_its_own() -> None:
    with desk() as (_, me):
        for text in (b"", b" \n\n"):
            answer = me.http.post("/api/files", params={"name": "empty.csv"}, content=text)
            assert refused(answer) == (422, "file.empty")


def test_the_made_up_shop_asks_for_nothing_that_is_not_there() -> None:
    public = Path(__file__).resolve().parents[2] / "apps" / "dashboard" / "public"
    with desk() as (_, me):
        page, style = me.http.get("/shop/").text, me.http.get("/shop/style.css").text
        assert "url(" not in style
        assert 'href="/favicon.svg"' in page
        assert (public / "favicon.svg").is_file()


def test_the_team_is_told_by_the_names_on_the_pages() -> None:
    with desk() as (world, _):
        me = world.visitor(set_up=False)
        sample = {"source": "sample", "what": "website", "how": "github"}
        assert me.post("setup/by-hand", sample).status_code == 204
        assert me.post("setup/team", {"areas": ["marketing", "customers"]}).status_code == 204
        said = [one["text"] for one in me.desk()["history"]]
        assert "You approved your team: Customer Support, Content Writer." in said


def test_nothing_of_another_desk_is_read_or_taken_out() -> None:
    with desk() as (world, me):
        me.get(L + "folders")
        (mine,) = me.get(L + "files")["files"]
        email, other = me.desk()["emails"][0], world.visitor()
        assert refused(other.post(f"{L}files/{mine['id']}/remove")) == (404, "file.unknown")
        assert me.get(L + "files")["files"] == [mine]
        assert me.get(f"{L}emails/{email['id']}/text") == {"text": email["body"]}
        answer = other.http.get(f"/api/{L}emails/{email['id']}/text")
        assert refused(answer) == (404, "email.unknown")


def test_what_went_to_the_ai_names_the_model_that_answers() -> None:
    with desk() as (_, me):
        give(me, "Website Monitor", "Check the website")
        assert {one["destination"] for one in me.get(L + "left-laptop")["records"]} == {
            me.desk()["model"]["label"]
        }


def test_a_database_from_before_gets_the_new_columns(tmp_path: Path) -> None:
    file = tmp_path / "old.sqlite3"
    Store(file).close()
    old = sqlite3.connect(file)
    old.execute("ALTER TABLE files DROP COLUMN closed")
    old.execute("ALTER TABLE proposals DROP COLUMN made_at")
    old.commit()
    old.close()
    store = Store(file)
    with store.tx() as tx:
        assert tx.number("SELECT COUNT(closed) FROM files") == 0
        assert tx.number("SELECT COUNT(made_at) FROM proposals") == 0
    store.close()


# ---- counts, times and words


def test_new_emails_are_the_ones_that_came_that_day() -> None:
    with desk() as (world, me):
        full_round(me)
        inbox = me.get(L + "summaries")["days"][0]["summary"]["inbox"]
        zone = timedelta(hours=4)
        came = [(datetime.fromisoformat(e["received_at"]) + zone).date() for e in me.desk()["emails"]]
        assert 0 < inbox["new"] == came.count((world.clock() + zone).date()) < 10


def test_a_send_says_to_whom_and_about_what() -> None:
    with desk() as (_, me):
        give(me, "Customer Support", "Read the inbox")
        draft = drafts(me)[0]
        path = f"{L}email-drafts/{draft['id']}/send"
        ok(me.post(path, {"credential": yes(me, f"{path}/options")}))
        says = ok(me.post(L + "email-sends/read"))["sends"][0]["says"]
        assert says.startswith(f"To {draft['email']['sender'].partition(' <')[0]}: “Re: ")


def test_a_result_of_writers_does_not_call_itself_fixed_rules() -> None:
    with desk() as (_, me):
        ids = agents(me)
        body = {"name": "Two", "task": "Work", "steps": [ids["Website Monitor"], ids["Customer Support"]]}
        given = yes(me, L + "chains/options", {"change": "create", "chain": body})
        made = ok(me.post(L + "chains", {**body, "credential": given}))["chains"][-1]["id"]
        ok(me.post(f"{L}chains/{made}/run"))
        found = until(me, L + "chain-results", lambda page: page["results"])["results"]
        assert "fixed rules" not in found[0]["review"]["reason"]
        assert "each draft" in found[0]["review"]["reason"]


def test_the_question_before_a_schedule_says_what_changes() -> None:
    with desk() as (_, me):
        chain = me.get(L + "chains")["chains"][0]["id"]
        wish: Json = {"change": "schedule", "chain_id": chain, "schedule": None}
        says = ok(me.post(L + "chains/options", wish))["options"]["says"]
        assert says == "The chain “The full round” does not start by itself any more?"
        wish["schedule"] = {"time": "09:30", "days": ["monday"]}
        says = ok(me.post(L + "chains/options", wish))["options"]["says"]
        assert says == "The chain “The full round” starts by itself at 09:30, on 1 day a week?"


@pytest.mark.parametrize("path", ["settings", "agents/{id}"])
def test_a_cap_that_is_too_big_is_refused_with_its_own_reason(path: str) -> None:
    with desk() as (_, me):
        at = L + path.format(id=agents(me)["Website Monitor"])
        body = {"enabled": True, "cap_minor": 999_999_900}
        for address in (at, f"{at}/options"):
            assert refused(me.post(address, body)) == (422, "agents.cap_too_big")


def test_a_lesson_set_aside_is_not_logged_as_switched_off() -> None:
    with desk() as (_, me):
        for one in me.desk()["emails"]:
            if one["from"].startswith("Packing Offers"):
                ok(me.post(f"{L}emails/{one['id']}/mark", {"mark": "not_important"}))
        (found,) = ok(me.post(L + "lessons/read"))["lessons"]
        ok(me.post(f"{L}lessons/{found['id']}/set-aside"))
        lines = [one["line"] for one in me.get(L + "activity")["changes"]]
        assert any(line.startswith("You set this lesson aside") for line in lines)
        assert not any("switched this lesson off" in line for line in lines)


def test_the_connected_repository_is_on_the_tech_stack_page() -> None:
    with desk() as (_, me):
        profile = me.get(L + "profile")
        assert (profile["state"], profile["repo"]) == ("ready", "sample-desert-rose/website")
        assert sum(one["share_bp"] for one in profile["languages"]) == 10_000


def test_long_words_are_cut_between_words() -> None:
    assert shortened("one two three four", 12) == "one two …"
    assert shortened("one  two", 12) == "one two"
    assert shortened("x" * 30, 12) == "x" * 10 + " …"
    with desk() as (_, me):
        give(me, "Customer Support", "Read the inbox and tell me " + "what waits " * 20)
        told = me.get("notifications")["items"][0]["task"]
        assert told.endswith(("waits …", "what …"))
        assert len(told) <= 120


# ---- briefings


@pytest.mark.parametrize("others", [False, True])
def test_a_briefing_is_as_old_as_its_newest_line_and_went_to_no_phone(*, others: bool) -> None:
    with desk(others=others) as (world, me):
        world.clock.pass_(hours=1)
        full_round(me)
        shown = me.get("briefings")["briefings"]
        assert datetime.fromisoformat(shown[0]["made_at"]) == world.clock()
        for one in shown:
            assert (one["state"], one["sent_at"], one["reason"]) == ("not_sent", None, "briefing.no_topic")
        assert "to the owner's phone" not in str(me.get("logs?days=30"))


def test_nothing_is_said_to_be_older_than_the_desk() -> None:
    with desk() as (world, me):
        opened = world.clock()
        world.clock.pass_(minutes=5)
        made = me.get("summaries")["workspaces"]["desert-rose"]["made_at"]
        assert datetime.fromisoformat(made) == opened


# ---- the chat's suggested questions


@pytest.mark.parametrize("slug", ["", "desert-rose", "palm-grove", "trailmate", "clearwater", "rosterfern"])
@pytest.mark.parametrize("ran", [False, True])
def test_the_scripted_chat_answers_what_the_page_suggests(slug: str, *, ran: bool) -> None:
    path = f"workspaces/{slug}/chat" if slug else "chat"
    with desk(others=True) as (_, me):
        if ran:
            full_round(me)
        for question in (*SUGGESTED, FIRST):
            said = ask(me, question, path)["answer"]
            assert "I only know a few questions" not in said
            assert "could not find all of it" not in said
            if slug not in {"", "desert-rose"}:  # its own data only
                assert "Desert Rose" not in said


def test_the_board_compares_the_businesses_before_and_after_a_run() -> None:
    with desk(others=True) as (_, me):
        before = ask(me, FIRST, "chat")["answer"]
        assert "have not run yet" in before
        full_round(me)
        after = ask(me, FIRST, "chat")["answer"]
        assert "Waiting for the owner now: " in after
        for said in (before, after):
            assert said.startswith("Desert Rose Trading first")
            assert "Palm Grove Pharmacies, waiting for the owner: 5 in all" in said
            assert "Trailmate" not in said


def test_the_board_knows_the_revenue_of_each_business() -> None:
    with desk(others=True) as (_, me):
        said = ask(me, SUGGESTED[2], "chat")["answer"]
        assert "Stripe (sample), made-up numbers: Paid this week: AED 2,865.00" in said
        assert "Monthly revenue: USD 3,140.00" in said


# ---- the samples and Customize


def test_a_lesson_switched_off_and_on_keeps_its_record() -> None:
    with desk(others=True) as (_, me):
        here = "workspaces/palm-grove/lessons"
        found = next(one for one in ok(me.post(f"{here}/read"))["lessons"] if one["helped"])
        for word in ("switch-off", "switch-on"):
            ok(me.post(f"{here}/{found['id']}/{word}"))
        after = next(one for one in ok(me.post(f"{here}/read"))["lessons"] if one["id"] == found["id"])
        assert after == found


def test_what_the_owner_did_in_a_sample_is_a_change_of_today() -> None:
    with desk(others=True) as (_, me):
        here = "workspaces/palm-grove"
        assert me.get(f"{here}/activity")["changes"] == []
        one = next(p for p in me.get(f"{here}/proposals")["proposals"] if p["status"] == "proposed")
        ok(me.post(f"{here}/proposals/{one['id']}/reject"))
        lines = [change["line"] for change in me.get(f"{here}/activity")["changes"]]
        assert lines == [f"You turned down: {one['tool']}."]


def test_a_connector_switched_off_is_connected_nowhere() -> None:
    def uses(page: Json) -> list[Json]:
        return list(next(one["uses"] for one in page["connectors"] if one["id"] == "stripe"))

    with desk(others=True) as (_, me):
        assert uses(me.get("registry"))
        assert uses(ok(me.post("registry/switch-off", {"kind": "connector", "id": "stripe"}))) == []
        assert uses(me.get("registry")) == []


def test_privacy_names_the_payments_service_that_is_connected() -> None:
    with desk() as (_, me):
        mine = me.get("name-check")["projects"][0]
        assert [one["label"] for one in mine["sources"]] == ["Stripe (sample)"]
        for word in ("refresh", "names"):
            assert refused(me.post(f"{L}name-check/{word}")) == (409, "demo.not_here")


def test_a_sample_never_claims_a_model_that_is_not_there() -> None:
    with desk(others=True) as (_, me):
        for slug in ("palm-grove", "trailmate", "clearwater", "rosterfern"):
            found = me.get(f"workspaces/{slug}/agents")["agents"]
            assert "local-gemma" not in {one["model"] for one in found}
            assert all(one["enabled"] for one in found)  # one that is off has no fresh result
            records = me.get(f"workspaces/{slug}/left-laptop")["records"]
            assert {one["destination"] for one in records} <= {"a private model (made up)"}
        assert all(one["label"].startswith("sample-") for one in me.get("model-hosts")["hosts"])
