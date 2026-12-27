"""The set-up as its page sees it: every step, the five pillars, one business until more are asked for."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

from agentzaaheen.core.api import chain_results, views
from agentzaaheen.core.api.summary import DailySummary
from desk import abilities, setup
from desk.abilities import PILLARS
from desk.chat import called_fine
from desk.portal.live import crew, journey
from desk.portal.samples import LIVE, SAMPLES
from desk.store import Store
from desk.world import of_app
from tests.customer_desk.live_page import (
    L,
    Scripted,
    agents,
    ask,
    desk,
    drafts,
    full_round,
    give,
    idle,
    ok,
    refused,
    until,
)
from tests.customer_desk.test_desk_chat import say
from tests.customer_desk.test_desk_journey import look
from tests.customer_desk.test_desk_samples import shaped
from tests.customer_desk.world import Claude, Visitor, World, running

type Json = dict[str, Any]
IDS = [pillar.id for pillar in PILLARS]
FIRST = {pillar.id: pillar.options[0].id for pillar in PILLARS}
SAMPLE = {"source": "sample", "what": "website", "how": "github"}
ROUND = {
    "state", "step", "steps", "agent", "chain_id", "emails_read", "replies_waiting", "left_to_you",
    "website_faults", "faults_left", "posts_waiting", "reason", "run", "progress", "next", "recent", "areas",
}  # fmt: skip


def scouted(me: Visitor, body: Json | None = None) -> Json:
    """Start the set-up and wait for the scout."""
    assert me.post("setup/start", body or SAMPLE).status_code == 202
    return dict(until(me, "setup", lambda now: now["scout"]["state"] != "working"))


def connected(now: Json) -> dict[str, str | None]:
    return {pillar["id"]: pillar["connected"] for pillar in now["pillars"]}


def step(me: Visitor, path: str, body: Json | None = None) -> Json:
    answer = me.post(f"setup/{path}", body)
    assert answer.status_code == 204, answer.text
    return dict(me.get("setup"))


# ---- the journey


def test_a_fresh_desk_stands_at_the_welcome_and_nothing_runs() -> None:
    with running(first_page=False) as world:
        me = world.visitor(set_up=False)
        now = me.get("setup")
        assert set(now) == {
            "stage", "brought", "documents", "scout", "team", "suggested", "pillars", "others", "samples",
            "round",
        }  # fmt: skip
        assert (now["stage"], now["brought"], now["others"], now["suggested"]) == ("welcome", None, False, [])
        assert now["scout"] == {"state": "idle", "error": None, "about": None, "dropped": 0}
        assert now["documents"][0] == "about-the-business.md"
        assert [(one["area"], one["agent"], one["on"], one["reason"]) for one in now["team"]] == [
            ("customers", "Customer Support", False, None), ("website", "Website Monitor", False, None),
            ("marketing", "Content Writer", False, None), ("analytics", "Head of Operations", False, None),
        ]  # fmt: skip
        assert set(connected(now).values()) == {None}
        assert set(now["round"]) == ROUND
        assert (now["round"]["state"], now["round"]["steps"]) == ("never", 4)
        support = f"{L}agents/{agents(me)['Customer Support']}/ask"
        for path, body in (
            (support, {"task": "Sort the emails"}), (f"{L}chains/{now['round']['chain_id']}/run", None),
            (L + "scout", None),
        ):  # fmt: skip
            assert refused(me.post(path, body)) == (409, "setup.unfinished")
        assert world.claude.requests == []


def test_no_agent_starts_by_itself_before_the_set_up_is_done() -> None:
    with desk() as (world, _):
        waiting = world.visitor(set_up=False)

        async def due() -> int:
            return int(crew.crew_of(of_app(world.app._app)).start_due())

        world.clock.pass_(hours=20)  # past seven in the morning, when the full round has its time
        waiting.get("workspaces")
        assert waiting.http.portal.call(due) == 0  # type: ignore[union-attr]  # on the app's own loop
        assert waiting.get(L + "agent-status") == {"agents": []}


def test_the_whole_journey_step_by_step() -> None:
    with running(Claude(turns=[look()]), first_page=False) as world:
        me = world.visitor(set_up=False)
        now = scouted(me)
        assert (now["stage"], now["brought"]) == ("team", {"what": "website", "how": "github"})
        assert now["scout"] == {
            "state": "done", "error": None, "about": "You sell things for the home.", "dropped": 0,
        }  # fmt: skip
        assert [one["on"] for one in now["team"]] == [True, True, False, False]
        assert now["team"][0]["quote"] == "many of them from other time zones"
        assert now["team"][0]["file"] in now["documents"]
        assert refused(me.post("setup/finish")) == (409, "setup.no_team")
        assert refused(me.post("setup/pillars", {})) == (409, "setup.no_team")
        now = step(me, "team", {"areas": ["customers", "analytics"]})
        assert (now["stage"], [one["on"] for one in now["team"]]) == (
            "connections", [True, False, False, True],
        )  # fmt: skip
        now = step(me, "pillars/communication", {"option": "outlook"})
        assert connected(now) == {**dict.fromkeys(IDS), "communication": "outlook"}
        assert connected(step(me, "pillars/communication", {"option": "gmail"}))["communication"] == "gmail"
        assert refused(me.post("setup/finish")) == (409, "setup.not_connected")
        assert refused(me.post("setup/others")) == (409, "setup.unfinished")
        assert connected(step(me, "pillars/payments", {"option": "paddle"}))["payments"] == "paddle"
        assert connected(step(me, "pillars", {})) == {**FIRST, "payments": "paddle"}
        now = step(me, "finish")
        assert (now["stage"], now["others"]) == ("workspace", False)
        assert [one["id"] for one in me.get("workspaces")] == [LIVE]
        assert me.get(L + "folders")["folders"], "the price list came with the sample folder"


def test_what_is_not_there_is_refused_and_nothing_is_half_connected() -> None:
    with running(Claude(turns=[look()]), first_page=False) as world:
        me = world.visitor(set_up=False)
        for source in ({"source": "files"}, {"source": "repository", "repository": "a/b"}):
            assert refused(me.post("setup/start", source)) == (422, "request.invalid")
        for wrong in ({"what": "bank"}, {"how": "email"}, {"key": "x"}):
            assert me.post("setup/start", {"source": "sample", **wrong}).status_code == 422
        scouted(me, {"source": "sample"})
        assert me.get("setup")["brought"] == {"what": "business", "how": "folder"}
        step(me, "team", {"areas": ["customers"]})
        for path, option in (("nothing", "gmail"), ("communication", "stripe"), ("content", "")):
            answer = me.post(f"setup/pillars/{path}", {"option": option})
            assert refused(answer) == (404, "connection.unknown")
        assert me.post("setup/pillars/payments", {"option": "stripe", "key": "x"}).status_code == 422
        assert set(connected(me.get("setup")).values()) == {None}


def test_going_back_and_starting_with_something_else_forgets_what_followed() -> None:
    with running(Claude(turns=[look()])) as world:
        me = world.visitor(set_up=False)
        scouted(me)
        step(me, "team", {"areas": ["customers"]})
        step(me, "pillars", {})
        assert me.post("setup/scout").status_code == 202  # only the look again: what is connected stays
        now = until(me, "setup", lambda now: now["scout"]["state"] != "working")
        assert (now["stage"], connected(now)) == ("team", FIRST)
        now = scouted(me, {"source": "sample", "what": "app"})
        assert (now["brought"]["what"], set(connected(now).values())) == ("app", {None})
        switched = {one["id"]: one["on"] for one in me.desk()["setup"]["connections"]}
        assert switched == {"mailbox": False, "website": False, "orders": True, "price_list": True}


def test_skipping_connects_everything_and_a_finished_set_up_is_no_way_round_a_yes() -> None:
    with desk() as (_, me):
        now = me.get("setup")
        assert (now["stage"], now["brought"], connected(now)) == ("workspace", None, FIRST)
        assert all(one["on"] for one in now["team"])
        writer = f"{L}agents/{agents(me)['Content Writer']}"
        ok(me.post(writer, {"enabled": False, "cap_minor": 100}))
        for path, body in (
            ("start", {"source": "sample"}), ("scout", None), ("team", {"areas": ["marketing"]}),
            ("pillars", {}), ("pillars/payments", {"option": "paddle"}),
        ):  # fmt: skip
            assert refused(me.post(f"setup/{path}", body)) == (409, "setup.finished")
        for path in ("skip", "finish"):  # pressed twice: nothing happens
            step(me, path)
        assert [one["on"] for one in me.get("setup")["team"]] == [True, True, False, True]
        assert refused(me.post(f"{writer}/ask", {"task": "Write"})) == (409, "run.agent_off")


@pytest.mark.parametrize(
    ("claude", "limits", "error"),
    [(Claude(turns=["no json"]), {}, "scout.bad_answer"), (Claude(), {"desk_calls": 1}, "scout.limit")],
)
def test_a_look_that_failed_says_why(claude: Claude, limits: Json, error: str) -> None:
    if limits:
        claude.turns = ["no json"]  # the one call there is, and then the limit
    with running(claude, first_page=False, **limits) as world:
        now = scouted(world.visitor(set_up=False))
        assert (now["stage"], now["scout"]["state"], now["scout"]["error"]) == ("scout", "failed", error)


def test_a_look_that_a_restart_ended_can_be_seen_and_tried_again() -> None:
    with running(Claude(turns=[look()], wait=0.3)) as world:
        me = world.visitor(set_up=False)
        assert me.post("setup/start", SAMPLE).status_code == 202
        assert me.get("setup")["scout"]["state"] == "working"
        with of_app(world.app._app).store.tx() as tx:
            row = tx.one("SELECT id FROM desks")
            assert row is not None
        me.http.portal.call(of_app(world.app._app).runner.stop, row["id"])  # type: ignore[union-attr]
        assert me.get("setup")["scout"]["error"] == "scout.interrupted"
        assert me.post("setup/scout").status_code == 202
        assert until(me, "setup", lambda now: now["scout"]["state"] != "working")["stage"] == "team"


def test_an_area_that_does_not_work_here_stands_apart() -> None:
    code = {"text": "Builds fail.", "quote": "keep them in one order book", "file": "D1", "area": "code"}
    with running(Claude(turns=[look(areas=[code])]), first_page=False) as world:
        now = scouted(world.visitor(set_up=False))
        assert now["suggested"] == [{
            "area": "code", "name": "Code", "label": "being_built", "reason": "Builds fail.",
            "quote": "keep them in one order book", "file": "about-the-business.md",
        }]  # fmt: skip
        assert not any(one["on"] for one in now["team"])


def test_an_older_file_gets_the_new_columns(tmp_path: Path) -> None:
    file = tmp_path / "desk.sqlite3"
    Store(file).close()
    old = sqlite3.connect(file)
    for column in ("what", "how", "pillars", "samples"):
        old.execute(f"ALTER TABLE setup DROP COLUMN {column}")
    old.execute("INSERT INTO desks (id, token_hash, created_at, ends_at) VALUES ('d', 'h', '', '')")
    old.execute("INSERT INTO setup (desk_id) VALUES ('d')")
    old.commit()
    old.close()
    store = Store(file)
    with store.tx() as tx:
        assert (setup.pillars_of(tx, "d"), setup.samples_of(tx, "d")) == ({}, ())
    store.close()


def test_the_guides_ask_for_nothing_and_make_no_wrong_claim() -> None:
    for pillar in PILLARS:
        for one in pillar.options:
            assert len(one.guide) == 3
            text = " ".join([pillar.what, one.what, *one.guide])
            assert "—" not in text
            assert "your own install" not in one.guide[0]  # the page's heading over it says so already
            assert not re.search(r"\b(night|sleep|small shop|pdpl|cheaper|pilots?)\b", text, re.IGNORECASE)


# ---- one business, until more are asked for

HIDDEN = re.compile(
    "|".join(
        re.escape(word)
        for one in SAMPLES.values()
        for word in (one.ID, one.about.name, one.about.name.split()[0], one.ID.replace("-", " "))
    )
    + r"|\bpalm\b",
    re.IGNORECASE,
)
STREAM = "/api/events"  # never ends, and holds nothing but the desk's version


def reads(world: World) -> list[tuple[str, str]]:
    """Every address that only reads: each GET, and each POST the page reads names with."""
    found = [
        (method, route.path)
        for route in world.app._app.routes
        for method in getattr(route, "methods", None) or ()
        if (method == "GET" or (method == "POST" and route.path.endswith("/read")))
        and route.path.startswith(("/api/", "/shop"))
        and route.path != STREAM
    ]
    assert len(found) > 80
    return sorted(set(found))


def filled(me: Visitor) -> dict[str, list[str]]:
    """What may stand for each name in an address: real ids of this desk."""
    setup_page = me.get("setup")
    folder = me.get(L + "folders")["folders"]
    learned = ok(me.post(L + "lessons/read"))["lessons"]
    days = {"2026-12-22", "2026-12-23", *me.get("summaries/days")["days"]}
    return {
        "slug": [LIVE], "day": sorted(days), "agent_id": list(agents(me).values()),
        "agent": list(agents(me).values()), "chain_id": [setup_page["round"]["chain_id"]],
        **dict.fromkeys(("folder", "folder_id"), [one["id"] for one in folder] or ["x"]),
        "name": ["gulf-customer-care"],
        "lesson_id": [one["id"] for one in learned] or ["x"], "path": ["", "news"],
    }  # fmt: skip


def walk(world: World, me: Visitor) -> int:
    """Read every address of this desk and find no word of the other three; how many answered."""
    known, answered = filled(me), 0
    for method, path in reads(world):
        addresses = [path]
        for name in re.findall(r"{(\w+)(?::path)?}", path):
            addresses = [
                re.sub(rf"{{{name}(:path)?}}", value, address, count=1)
                for address in addresses
                for value in known.get(name, ["x"])
            ]
        for address in addresses:
            query = {"path": "about-the-business.md", "q": "price"} if "/folders/" in address else {}
            if address.endswith("/logs"):
                query = {"days": "30", "level": "info"}
            answer = me.http.get(address, params=query) if method == "GET" else me.http.post(address, json={})
            assert answer.status_code < 500, address
            text = answer.text
            if address == "/api/setup":  # what may be added is offered there by name, and nothing else
                text = json.dumps({key: value for key, value in answer.json().items() if key != "samples"})
            assert not HIDDEN.search(text), (address, HIDDEN.findall(text)[:3])
            answered += answer.status_code == 200
    return answered


def test_no_read_names_or_counts_the_others_until_they_are_asked_for() -> None:
    claude = Scripted()
    with running(claude, first_page=False, requests_per_minute=100_000) as world:
        me = world.visitor(set_up=False)
        assert walk(world, me) > 60
        me.set_up()
        full_round(me)
        ask(me, "What needs me first?", "chat")
        assert walk(world, me) > 60
        # Counts that would give them away.
        assert me.get("name-check")["codes"] == 14
        assert me.get("briefings")["briefings"][0]["message"].startswith("1 project;")
        assert len(me.get("briefings")["briefings"]) == len(me.get("briefings/days")["days"]) == 1
        assert me.get("briefings/day/2026-12-01")["briefing"] is None
        assert ok(me.post("summaries/make")) == {"made": 1, "failed": 0}
        assert set(me.get("summaries")["workspaces"]) == {LIVE}
        assert me.get("logs?days=30&project=trailmate")["lines"] == []
        for one in SAMPLES:  # their own addresses, whatever is done there
            for route in world.app._app.routes:
                if "{slug}" not in getattr(route, "path", ""):
                    continue
                address = re.sub(r"{\w+(?::path)?}", "x", route.path.replace("{slug}", one))
                for method in route.methods - {"HEAD"}:
                    answer = me.http.request(method, address, json={})
                    assert refused(answer) == (404, "workspace.unknown"), (method, address)


def test_the_others_come_when_asked_for_and_stay_until_the_desk_starts_again() -> None:
    with running(first_page=False) as world:
        me, other = world.visitor(), world.visitor()
        for _ in range(2):
            assert step(me, "others")["others"] is True
        assert {one["id"] for one in me.get("workspaces")} == {LIVE, *SAMPLES}
        assert {one["slug"] for one in me.get("connections")["projects"]} == {LIVE, *SAMPLES}
        assert me.get("name-check")["codes"] == 3157
        assert len(me.get("members")["people"]) == 6
        assert me.get("workspaces/trailmate")["project"]["name"] == "Trailmate"
        assert [one["id"] for one in other.get("workspaces")] == [LIVE]
        assert me.post("desk/reset").status_code == 204
        now = me.get("setup")
        assert (now["stage"], now["others"], set(connected(now).values())) == ("welcome", False, {None})
        assert refused(me.http.get("/api/workspaces/trailmate")) == (404, "workspace.unknown")


def added(me: Visitor) -> list[str]:
    return [one["id"] for one in me.get("setup")["samples"] if one["added"]]


def test_sample_businesses_are_added_one_at_a_time() -> None:
    with running(first_page=False) as world:
        me, other = world.visitor(), world.visitor()
        offered = me.get("setup")["samples"]
        assert [one["id"] for one in offered] == list(SAMPLES)
        assert all(one["name"] and one["kind"] and len(one["team"]) > 1 for one in offered)
        assert added(me) == []
        for n, slug in enumerate(("trailmate", "trailmate", *SAMPLES), start=1):  # twice the same: once
            now = step(me, f"others/{slug}")
            assert now["others"] is (len(added(me)) == len(SAMPLES)), n
        assert added(me) == list(SAMPLES)
        assert [one["id"] for one in me.get("workspaces")][:2] == [LIVE, "trailmate"]  # as they were added
        assert len(me.get("workspaces")) == 4
        assert refused(me.post("setup/others/nobody")) == (404, "workspace.unknown")
        assert refused(me.post(f"setup/others/{LIVE}")) == (404, "workspace.unknown")
        # Another desk has none of it, and a new start goes back to none.
        assert (added(other), [one["id"] for one in other.get("workspaces")]) == ([], [LIVE])
        assert refused(other.http.get("/api/workspaces/trailmate")) == (404, "workspace.unknown")
        assert me.post("desk/reset").status_code == 204
        assert added(me) == []
        assert refused(me.post("setup/others/trailmate")) == (409, "setup.unfinished")


def test_one_added_business_shows_only_itself_and_the_quick_way_adds_the_rest() -> None:
    with running(first_page=False) as world:
        me = world.visitor()
        step(me, "others/trailmate")
        assert me.get("workspaces/trailmate")["project"]["name"] == "Trailmate"
        for slug in set(SAMPLES) - {"trailmate"}:
            assert refused(me.http.get(f"/api/workspaces/{slug}")) == (404, "workspace.unknown")
        assert {one["slug"] for one in me.get("connections")["projects"]} == {LIVE, "trailmate"}
        assert me.get("briefings")["briefings"][0]["message"].startswith("2 projects;")
        assert step(me, "others")["others"] is True
        ids = [one["id"] for one in me.get("workspaces")]
        assert (ids[:2], set(ids)) == ([LIVE, "trailmate"], {LIVE, *SAMPLES})


def test_the_team_can_be_chosen_by_hand_when_the_scout_cannot_run() -> None:
    with running(Claude(turns=["no json"]), first_page=False, desk_calls=1) as world:
        me = world.visitor(set_up=False)
        assert scouted(me)["scout"]["error"] == "scout.limit"
        assert refused(me.post("setup/scout")) == (429, "limit.desk")
        now = step(me, "by-hand", {"source": "sample", "what": "app"})
        assert (now["stage"], now["brought"]["what"], now["suggested"]) == ("team", "app", [])
        assert all(one["on"] and one["reason"] is None for one in now["team"])
        step(me, "team", {"areas": ["customers", "website"]})
        step(me, "pillars", {})
        now = step(me, "finish")
        assert (now["stage"], [one["on"] for one in now["team"]].count(True)) == ("workspace", 2)
        assert refused(me.post("setup/by-hand", {"source": "sample"})) == (409, "setup.finished")
    with running(Claude(turns=[look()], wait=5.0), first_page=False) as world:
        me = world.visitor(set_up=False)
        assert me.post("setup/start", SAMPLE).status_code == 202
        until(me, "setup", lambda now: now["scout"]["state"] == "working")
        assert refused(me.post("setup/by-hand", {"source": "sample"})) == (409, "run.busy")
        assert refused(me.post("setup/by-hand", {"source": "files"})) == (422, "request.invalid")


def test_the_boards_chat_knows_how_many_businesses_there_are() -> None:
    claude = Claude(turns=[say("There is work waiting.", ("businesses",))])
    with desk(claude) as (_, me):
        ask(me, "Which business needs me first?", "chat")
        shown = str(claude.talks[-1][0]["content"])
        assert "The owner has 1 business here: Desert Rose Trading" in shown
        assert not HIDDEN.search(shown)
        step(me, "others/trailmate")
        ask(me, "Which business needs me first?", "chat")
        two = str(claude.talks[-1][0]["content"])
        assert "The owner has 2 businesses here" in two
        assert "The other one is a sample" in two
        assert "Palm Grove" not in two
        step(me, "others")
        ask(me, "Which business needs me first?", "chat")
        assert "The owner has 4 businesses here" in str(claude.talks[-1][0]["content"])


# ---- what is connected, marked as a sample


def test_connected_pillars_are_sample_cards_and_sample_services() -> None:
    with running(Claude(turns=[look()]), first_page=False) as world:
        me = world.visitor(set_up=False)
        scouted(me)
        step(me, "team", {"areas": ["customers"]})
        chosen = {
            "communication": "outlook", "monitoring": "supabase", "code": "github", "content": "website",
            "payments": "revenuecat",
        }  # fmt: skip
        assert not any(card["sample"] for card in me.get(f"workspaces/{LIVE}")["cards"])
        for pillar, option in chosen.items():
            step(me, f"pillars/{pillar}", {"option": option})
        step(me, "finish")
        page = me.get(f"workspaces/{LIVE}")
        shaped(views.ProjectDetail, page)
        samples = {card["id"]: card["source"] for card in page["cards"] if card["sample"]}
        assert samples == {
            "monitoring": "Supabase (sample)", "code": "GitHub (sample)", "payments": "RevenueCat (sample)",
        }  # fmt: skip
        assert next(card for card in page["cards"] if card["id"] == "inbox")["source"] == "Outlook (sample)"
        used = [one["name"] for one in me.get("registry")["connectors"] if one["uses"]]
        assert sorted(used) == [
            "GitHub (sample)", "Outlook (sample)", "RevenueCat (sample)", "Supabase (sample)",
        ]  # fmt: skip
        (mine,) = me.get("connections")["projects"]
        live = {one["connector"]: one for one in mine["services"] if one["status"] == "live"}
        assert set(live) == {"outlook", "supabase", "github", "revenuecat"}
        assert live["outlook"]["mailbox"]["read_today"] == 6  # came today, though no agent has sorted them


@pytest.mark.parametrize("option", [one for pillar in PILLARS for one in pillar.options], ids=lambda o: o.id)
def test_every_option_can_be_chosen_and_its_page_has_the_platforms_shape(option: Any) -> None:
    pillar = next(one for one in PILLARS if option in one.options)
    with running(Claude(turns=[look()]), first_page=False) as world:
        me = world.visitor(set_up=False)
        scouted(me)
        step(me, "team", {"areas": ["customers"]})
        step(me, f"pillars/{pillar.id}", {"option": option.id})
        shaped(views.ProjectDetail, me.get(f"workspaces/{LIVE}"))
        live = [one for one in me.get("connections")["projects"][0]["services"] if one["status"] == "live"]
        assert len(live) == (option.id != "website" and not option.soon)
        cards = {one["id"]: one["source"] for one in me.get(f"workspaces/{LIVE}")["cards"] if one["sample"]}
        assert cards == ({} if pillar.turns_on else {pillar.id: f"{option.name} (sample)"})


def test_what_our_product_cannot_connect_yet_says_so() -> None:
    soon = {one.id for pillar in PILLARS for one in pillar.options if one.soon}
    assert soon == {"aws", "azure", "google_cloud", "vercel"}
    with running(first_page=False) as world:
        shown = world.visitor(set_up=False).get("setup")["pillars"]
        assert {one["id"] for pillar in shown for one in pillar["options"] if one["soon"]} == soon
        planned = {one.id for one in abilities.CONNECTIONS if one.label == "planned"}
        assert soon <= planned


@pytest.mark.parametrize("what", ["business", "website", "shop", "app", "saas"])
def test_each_kind_of_business_can_be_brought(what: str) -> None:
    with running(Claude(turns=[look()]), first_page=False) as world:
        me = world.visitor(set_up=False)
        assert scouted(me, {"source": "sample", "what": what, "how": "folder"})["brought"] == {
            "what": what,
            "how": "folder",
        }


def test_the_daily_summary_leaves_the_samples_out_and_says_so() -> None:
    with desk() as (_, me):
        full_round(me)
        summary = shaped(DailySummary, me.get(L + "summaries")["days"][0]["summary"])
        assert summary.sample_left_out == ("Monitoring", "Code maintenance", "Payments")
        assert [one.card for one in summary.sources] == ["agents", "own-website", "content", "inbox"]


# ---- the first round, and one count of what waits


def test_the_strip_counts_the_newest_full_round_as_the_pages_do() -> None:
    with desk() as (_, me):
        give(me, "Website Monitor", "Check the website")
        assert me.get("setup")["round"]["state"] == "never"  # one agent alone is no round
        chain = me.get("setup")["round"]["chain_id"]
        ok(me.post(f"{L}chains/{chain}/run"))
        seen = set()
        end = time.monotonic() + 20
        while (now := me.get("setup")["round"])["state"] == "working":
            assert time.monotonic() < end
            assert 1 <= now["step"] <= 4
            seen.add(now["agent"])
        assert seen <= set(agents(me))
        assert (now["state"], now["step"], now["agent"]) == ("done", 4, None)
        assert now["emails_read"] == 10
        assert now["replies_waiting"] == len(drafts(me)) > 0
        assert now["left_to_you"] == me.get(L + "emails-waiting")["waiting"] > 0
        fixes = [one for one in me.get(L + "proposals")["proposals"] if one["status"] == "proposed"]
        assert now["posts_waiting"] == sum(one["tool"] == "website.post" for one in fixes) == 1
        assert now["website_faults"] >= len(fixes) - 1 > 0
        post = next(one for one in fixes if one["tool"] == "website.post")
        ok(me.post(f"{L}proposals/{post['id']}/reject"))
        assert me.get("setup")["round"]["posts_waiting"] == 0


def test_a_full_round_that_stopped_or_was_removed_is_said() -> None:
    with desk() as (_, me):
        path = f"{L}chains/{me.get('setup')['round']['chain_id']}"
        with_off = f"{L}agents/{agents(me)['Website Monitor']}"
        ok(me.post(f"{path}/run"))
        ok(me.post(with_off, {"enabled": False, "cap_minor": 100}))
        idle(me)
        now = until(me, "setup", lambda page: page["round"]["state"] != "working")["round"]
        assert now["state"] in {"failed", "done"}
        asked = ok(me.post(L + "chains/options", {"change": "remove", "chain_id": path.rpartition("/")[2]}))
        ok(me.post(f"{path}/remove", {"credential": {"challenge": asked["options"]["challenge"]}}))
        gone = me.get("setup")["round"]
        assert (gone["chain_id"], gone["state"], gone["steps"]) == (None, "never", 4)


def on_the_tab(me: Visitor) -> int:
    """The number on the Proposals tab, added up as the page does it (``ProposalsTab.tsx``)."""
    lessons = ok(me.post(L + "lessons/read"))["lessons"]
    return int(
        sum(one["status"] == "proposed" for one in me.get(L + "proposals")["proposals"])
        + me.get(L + "email-drafts")["waiting"]
        + me.get(L + "chain-results")["undecided"]
        + sum(one["status"] == "candidate" for one in lessons)
    )


def test_what_waits_is_one_number_everywhere() -> None:
    claude = Scripted()
    with desk(claude) as (_, me):
        for row in ok(me.post(L + "emails/needs-you/read"))["rows"]:
            if row["sender"].startswith("Packing Offers"):  # three marks make a lesson that waits
                ok(me.post(f"{L}emails/{row['id']}/mark", {"mark": "not_important"}))
        full_round(me)
        emails, tab = me.get(L + "emails-waiting")["waiting"], on_the_tab(me)
        assert ok(me.post(L + "emails/needs-you/read"))["total"] == emails
        answered = {one["email"]["id"] for one in drafts(me)}
        left = {row["id"] for row in ok(me.post(L + "emails/needs-you/read"))["rows"]}
        assert answered
        assert left
        assert not answered & left  # none is counted twice
        cards = {card["id"]: card for card in me.get(f"workspaces/{LIVE}")["cards"]}
        numbers = {one["label"]: one["value"].get("value") for one in cards["agents"]["metrics"]}
        assert numbers["Waiting for your yes"] == tab
        assert f"{emails + tab} things wait" in me.get("summaries")["workspaces"][LIVE]["line"]
        assert f"{emails + tab} things wait" in me.get("briefings")["briefings"][0]["message"]
        minutes = next(m for m in me.get(L + "board")["messages"] if m["author"] == "secretary")
        assert f"{tab} things wait for the owner on the Proposals tab" in minutes["body"]
        assert me.get(f"workspaces/{LIVE}")["project"]["health"] == "warn"
    listener = Claude(turns=[say("Please look.", ("waiting",))])
    with desk(listener) as (_, me):
        ask(me, "What waits?")
        shown = str(listener.talks[-1][0]["content"])
        total = me.get(L + "emails-waiting")["waiting"] + on_the_tab(me)
        assert f"Waiting for the owner now: {total} in all" in shown
        ask(me, "What waits?", "chat")
        assert f"What waits for the owner there: {total} in all" in str(listener.talks[-1][0]["content"])


def test_nothing_waits_is_said_too() -> None:
    claude = Claude(turns=[say("Nothing waits.", ("waiting",))])
    with desk(claude) as (_, me):
        page = ok(me.post(L + "emails/needs-you/read"))
        for row in page["rows"]:
            ok(me.post(f"{L}emails/{row['id']}/mark", {"mark": "dealt_with"}))
        assert me.get(f"workspaces/{LIVE}")["project"]["health"] == "ok"
        ask(me, "What waits?")
        assert "0 in all. Nothing waits." in str(claude.talks[-1][0]["content"])


LOOK = ("Palm Grove Pharmacies", "Trailmate")


@pytest.mark.parametrize(
    ("text", "wrong"),
    [
        ("Palm Grove looks fine today.", True), ("Palm Grove Pharmacies is all good.", True),
        ("Start with Desert Rose. The other three look fine.", True),
        ("Clearwater, Palm Grove and Trailmate are fine.", True), ("Everything is fine.", True),
        ("Palm Grove needs a look, Clearwater is fine.", False), ("Clearwater is all good.", False),
        ("Palm Grove is not fine: it needs a look.", False),
        ("Palm Grove and Trailmate need a look. The rest are fine.", False),
    ],
)  # fmt: skip
def test_an_answer_that_calls_a_business_fine_when_it_needs_a_look_is_caught(text: str, wrong: bool) -> None:
    assert (called_fine(text, LOOK) is not None) is wrong
    assert called_fine(text, ()) is None


def test_the_chat_does_not_show_such_an_answer() -> None:
    claude = Claude(turns=[say("Desert Rose is fine."), say("Desert Rose needs a look.")])
    with desk(claude) as (_, me):
        answer = ask(me, "How is it going?", "chat")
        assert answer["answer"] == "Desert Rose needs a look."
        assert "its page says that it needs a look" in str(claude.talks[-1][-1]["content"])


# ---- a draft is listed once, and shown whole


def test_a_reply_or_post_is_listed_as_a_proposal_and_not_again_as_a_result() -> None:
    with desk() as (_, me):
        full_round(me)
        page = me.get(L + "chain-results")
        shaped(chain_results.ChainResultsOut, page)
        assert [one["kind"] for one in page["results"]] == ["chain"]
        text = json.dumps(page)
        assert not any(one["body"] in text for one in drafts(me))


def test_a_long_draft_is_whole_in_the_messages() -> None:
    long = " ".join(f"This is sentence number {n} about our candles." for n in range(30)) + " The end."
    with desk() as (world, me):
        full_round(me)
        with of_app(world.app._app).store.tx() as tx:
            tx.run("UPDATE board_reviews SET draft = ?", long)
        bodies = [one["body"] for one in me.get(L + "board")["messages"] if one["channel"] == "board"]
        assert any(body.endswith("The end.") for body in bodies)
        give(me, "Head of Operations", "Please report. " + "Say what waits. " * 40)
        said = [one["body"] for one in me.get(L + "board")["messages"] if one["body"].startswith("Started")]
        assert any(body.endswith("…") and " waits. " in body for body in said)


@pytest.mark.parametrize(
    "areas", [["customers"], ["website", "analytics"], ["customers", "website", "marketing"]]
)
def test_the_round_goes_with_the_team_that_was_approved(areas: list[str]) -> None:
    with running(Scripted(), first_page=False) as world:
        me = world.visitor(set_up=False)
        scouted(me)
        step(me, "team", {"areas": areas})
        step(me, "pillars", {})
        step(me, "finish")
        now = me.get("setup")["round"]
        assert (now["state"], now["steps"]) == ("never", len(areas))
        ok(me.post(f"{L}chains/{now['chain_id']}/run"))
        done = until(me, "setup", lambda told: told["round"]["state"] != "working")["round"]
        assert (done["state"], done["step"], done["steps"]) == ("done", len(areas), len(areas))
        assert me.post("setup/others").status_code == 204


def test_nothing_is_decided_while_the_scout_reads_and_a_late_look_changes_nothing() -> None:
    claude = Claude(turns=[look()], wait=0.0)
    with running(claude, first_page=False) as world:
        me = world.visitor(set_up=False)
        scouted(me)
        step(me, "team", {"areas": ["customers"]})
        step(me, "pillars", {})
        claude.wait = 0.5
        assert me.post("setup/scout").status_code == 202
        for path, body in (("finish", None), ("pillars", {}), ("pillars/code", {"option": "github"})):
            assert refused(me.post(f"setup/{path}", body)) == (409, "run.busy")
        until(me, "setup", lambda now: now["scout"]["state"] != "working")
        step(me, "team", {"areas": ["customers"]})
        step(me, "finish")
        before = me.get("setup")
        with world.store.tx() as tx:
            desk_id = tx.all("SELECT id FROM desks")[0]["id"]
            setup.scouted(tx, desk_id, {}, [], [])
        assert me.get("setup") == before


def test_a_round_whose_tasks_are_forgotten_still_shows_its_numbers(monkeypatch: pytest.MonkeyPatch) -> None:
    with desk() as (world, me):
        full_round(me)
        before = me.get("setup")["round"]
        monkeypatch.setattr(journey, "tasks", lambda *_: [])  # only the newest tasks are kept
        assert me.get("setup")["round"] == before
        with world.store.tx() as tx, pytest.raises(LookupError):
            journey.view(tx, "no-such-desk", of_app(world.app._app))
