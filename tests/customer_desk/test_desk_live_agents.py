"""Desert Rose on the Agents tab: the scout, tasks, chains, times, caps, and the pages built from them."""

from __future__ import annotations

from typing import Any

import pytest

from desk.portal import live
from desk.portal.live.crew import crew_of
from desk.portal.live.roles import ROLES, WORKERS
from desk.world import of_app
from tests.customer_desk.live_page import (
    L,
    agents,
    desk,
    full_round,
    give,
    idle,
    ok,
    refused,
    until,
    yes,
)
from tests.customer_desk.world import Claude, World, running

SETUP = {"documents": [], "agents": [], "cap_minor": 500, "board": True}


def crew(world: World) -> Any:
    return crew_of(of_app(world.app._app))


def test_the_agents_are_the_engines_four_areas_with_roles_of_the_library() -> None:
    with desk() as (_, me):
        page, known = me.get(L + "agents"), {role["id"]: role for role in me.get("roles")}
        assert [agent["title"] for agent in page["agents"]] == [worker.title for worker in WORKERS]
        assert {agent["role_id"] for agent in page["agents"]} <= set(known)
        assert all(agent["enabled"] and agent["spent_minor"] == 0 for agent in page["agents"])
        assert "board-reviewer" not in known  # the system's own, never offered
        assert all(len(role["mission"]) <= 200 for role in ROLES)
        times = me.get(L + "agent-schedules")
        assert [one["time"] for one in times["schedules"]] == ["07:00", "07:10", "07:20", "07:30"]
        assert me.get(L + "agent-status") == {"agents": []}


def test_a_task_really_does_the_agents_job_and_answers_with_sources() -> None:
    with desk() as (_, me):
        task = give(me, "Customer Support", "Sort the new emails")
        assert (task["state"], task["outcome"], task["seen"]) == ("finished", "done", False)
        assert [one["title"] for one in task["answers"]] == [
            "Answer", "The inbox is sorted", "What the Board said",
        ]  # fmt: skip
        whole = task["answers"][1]
        assert "Our new bank details" in whole["body"]
        assert "A reply waits for your yes on Proposals" in whole["body"]
        assert any(source.startswith("Order DR-1042") for source in whole["sources"])
        assert {email["state"] for email in me.desk()["emails"]}.isdisjoint({"new", "working"})
        assert me.desk()["outbox"] == []  # nothing left
        bell = me.get("notifications")
        assert bell["items"] == [] or bell["items"][0]["task_id"] == task["task_id"]
        assert ok(me.post(L + "tasks/seen", {"task_ids": [task["task_id"]]})) == {"marked": 1}
        assert ok(me.post(L + "tasks/seen")) == {"marked": 0}


def test_a_question_starts_no_work() -> None:
    with desk() as (_, me):
        task = give(me, "Customer Support", "What did the work cost?")
        assert [one["title"] for one in task["answers"]] == ["Answer"]
        assert {email["state"] for email in me.desk()["emails"]} == {"new"}


def test_the_website_is_compared_with_the_price_list_in_the_folder() -> None:
    with desk() as (_, me):
        body = give(me, "Website Monitor", "Check the website")["answers"][1]["body"]
        assert "the website says 102" in body
        folder = me.get(L + "folders")["folders"][0]
        assert folder["setting"] == "our_server"
        off = ok(me.post(f"{L}folders/{folder['id']}/setting", {"setting": "off"}))
        assert off["folders"][0]["setting"] == "off"
        assert me.desk()["files"] == []
        assert refused(me.post(f"{L}folders/{folder['id']}/setting", {"setting": "our_server"})) == (
            403,
            "yes.needs_passkey",
        )
        assert "no price list" in give(me, "Website Monitor", "Check the website")["answers"][1]["body"]


def test_a_chain_hands_over_from_agent_to_agent_and_leaves_a_result_to_decide() -> None:
    with desk() as (_, me):
        assert full_round(me) | {"at": ""} == {"state": "finished", "step": 4, "at": ""}
        found = me.get(L + "chain-results")
        assert found["undecided"] == 1
        result = next(one for one in found["results"] if one["kind"] == "chain")
        assert result["answers"][0]["title"] == "The report"
        path = f"{L}chain-results/{result['id']}/decide"
        assert ok(me.post(path, {"decision": "accepted"}))["undecided"] == 0
        assert refused(me.post(path, {"decision": "set_aside"})) == (409, "chain_result.decided")
        bodies = [message["body"] for message in me.get(L + "board")["messages"]]
        assert sum(body.startswith("Finished") for body in bodies) == 4
        assert me.get(L + "summaries")["days"][0]["line"].startswith("Read 10 emails")


def test_the_board_sent_a_post_back_and_only_the_owner_decides_about_it() -> None:
    with desk() as (_, me):
        full_round(me)
        post = next(one for one in me.get(L + "proposals")["proposals"] if one["tool"] == "website.post")
        assert post["status"] == "proposed"  # the Board's "ready" decided nothing
        path = f"{L}chain-results/{post['id']}/decide"  # no way round the yes to the proposal itself
        assert refused(me.post(path, {"decision": "accepted"})) == (404, "chain_result.unknown")
        talk = [m for m in me.get(L + "board")["messages"] if m["channel"] == "board"]
        back = next(m for m in talk if m["role"] == "board-reviewer" and m["body"].startswith("**Sent back"))
        assert "\n- " in back["body"]  # with its points
        thread = [m["body"] for m in reversed(talk) if m["thread_id"] == back["thread_id"]]
        assert [body.split(" for ")[0].split(".")[0] for body in thread] == [
            "I made a draft", "**Sent back", "I tried again", "**Ready",
        ]  # fmt: skip
        minutes = next(m["body"] for m in talk if m["author"] == "secretary")
        assert "sent 1 back, and 1 of them came back ready" in minutes
        week = ok(me.post(L + "board-approvals/read"))
        assert (week["accepted_today"], week["week"]["by_board"], week["week"]["waiting"]) == (1, 0, 9)


def test_a_chain_is_made_changed_and_removed_only_with_a_yes() -> None:
    with desk() as (_, me):
        ids = agents(me)
        mine = {"name": "Two", "task": "Look", "steps": [ids["Website Monitor"], ids["Head of Operations"]]}
        assert refused(me.post(L + "chains", mine)) == (403, "yes.needs_passkey")
        given = yes(me, L + "chains/options", {"change": "create", "chain": mine})
        other = {**mine, "task": "Something else"}  # the yes is for exactly the chain that was shown
        assert refused(me.post(L + "chains", {**other, "credential": given})) == (403, "chain.passkey_failed")
        chain = ok(me.post(L + "chains", {**mine, "credential": given}))["chains"][1]
        assert refused(me.post(L + "chains", {**mine, "credential": given})) == (403, "chain.passkey_failed")
        path = f"{L}chains/{chain['id']}"
        ok(me.post(f"{path}/pause"))
        assert refused(me.post(f"{path}/run")) == (409, "chain.not_on")
        given = yes(me, L + "chains/options", {"change": "remove", "chain_id": chain["id"]})
        assert len(ok(me.post(f"{path}/remove", {"credential": given}))["chains"]) == 1
        wrong = {**mine, "steps": [ids["Website Monitor"]]}
        assert refused(me.post(L + "chains", wrong)) == (422, "chain.bad_steps")


def test_the_scout_looks_for_real_and_changes_nothing_until_the_setup_is_approved() -> None:
    with desk() as (_, me):
        before = me.desk()["setup"]
        assert ok(me.post(L + "scout"))["state"] == "running"
        view = until(me, L + "scout", lambda found: found["state"] != "running")
        assert (view["state"], view["reason"]) == ("done", None)
        assert all(role["recommend"] and role["files"] for role in view["report"]["roles"])
        after = me.desk()["setup"]
        assert (after["stage"], after["team"]) == (before["stage"], before["team"])
        body = {"setup": {**SETUP, "brief": view["report"]["brief"]}}
        assert refused(me.http.put(f"/api/{L}setup", json=body)) == (403, "yes.needs_passkey")
        given = yes(me, L + "setup/options", body)
        changed = {"setup": {**body["setup"], "cap_minor": 9_000}, "credential": given}
        assert refused(me.http.put(f"/api/{L}setup", json=changed)) == (403, "setup.passkey_failed")
        done = ok(me.http.put(f"/api/{L}setup", json={**body, "credential": given}))
        assert done["approved"]["brief"] == view["report"]["brief"]
        assert me.get(L + "agents")["cap_minor"] == 500


def test_more_needs_a_yes_and_less_does_not() -> None:
    with desk() as (_, me):
        path = f"{L}agents/{agents(me)['Customer Support']}"
        ok(me.post(path, {"enabled": False, "cap_minor": 100}))
        assert refused(me.post(f"{path}/ask", {"task": "Sort"})) == (409, "run.agent_off")
        on = {"enabled": True, "cap_minor": 100}
        assert refused(me.post(path, on)) == (403, "yes.needs_passkey")
        given = yes(me, f"{path}/options", on)
        more = {"enabled": True, "cap_minor": 999, "credential": given}
        assert refused(me.post(path, more)) == (403, "agents.passkey_failed")
        ok(me.post(path, {**on, "credential": given}))
        ok(me.post(L + "settings", {"enabled": False, "cap_minor": 300}))
        assert refused(me.post(f"{path}/ask", {"task": "Sort"})) == (409, "run.workspace_off")


def test_caps_answer_in_codes_the_page_has_words_for() -> None:
    with desk() as (_, me):
        path = f"{L}agents/{agents(me)['Content Writer']}"
        ok(me.post(path, {"enabled": True, "cap_minor": None}))
        assert refused(me.post(f"{path}/ask", {"task": "Write a post"})) == (409, "run.no_agent_cap")
    with desk(desk_calls=1) as (_, me):
        give(me, "Customer Support", "What did the work cost?")  # the one call there was
        path = f"{L}agents/{agents(me)['Customer Support']}"
        assert refused(me.post(f"{path}/ask", {"task": "Sort"})) == (429, "run.workspace_cap_used")
        assert refused(me.post(L + "scout")) == (429, "scout.limit")
        assert give(me, "Website Monitor", "Check the website")["state"] == "finished"  # needs no AI


def test_an_agent_takes_five_tasks_at_most() -> None:
    with desk(Claude(wait=0.2)) as (_, me):
        path = f"{L}agents/{agents(me)['Customer Support']}/ask"
        answers = [me.post(path, {"task": f"Sort {number}"}) for number in range(6)]
        assert [answer.status_code for answer in answers] == [200] * 5 + [409]
        assert refused(answers[-1]) == (409, "ask.busy")


def test_an_agent_starts_by_itself_at_its_time_once_while_somebody_is_here() -> None:
    with desk() as (world, me):
        path = f"{L}agents/{agents(me)['Website Monitor']}/schedule"
        times = {"time": "12:30", "days": ["wednesday"], "task": "Check the website", "on": True}
        given = yes(me, f"{path}/options", {"schedule": times})
        ok(me.http.put(f"/api/{path}", json={"schedule": times, "credential": given}))
        start = me.http.portal.call  # type: ignore[union-attr]  # on the app's own loop

        async def due() -> int:
            return int(crew(world).start_due())

        assert start(due) == 0  # noon: not yet
        world.clock.pass_(minutes=31)
        me.get(L + "agents")  # somebody uses the desk
        assert start(due) == 1
        assert start(due) == 0
        idle(me)
        page = me.get(L + "chain-results")
        assert [(one["kind"], one["chain_name"]) for one in page["results"]] == [("agent", "Website Monitor")]
        world.clock.pass_(days=0.9)
        assert start(due) == 0  # nobody is here, so nothing starts and nothing is spent


def test_home_gets_its_part_in_the_dashboards_shapes() -> None:
    with desk() as (world, me):
        full_round(me)
        store = of_app(world.app._app).store
        with store.tx() as tx:
            row = tx.one("SELECT id FROM desks")
            assert row is not None
            items = live.home_items(tx, row["id"], world.clock())
        assert (items["severe"], items["proposals"]) == (1, 9)
        assert {one["agent_title"] for one in items["notifications"]} == {w.title for w in WORKERS}
        assert items["spent_minor"] > 0
        assert items["summary"]["line"].startswith("Read 10 emails")
        assert items["activity"]
        assert items["waiting"] == me.get(L + "emails-waiting")["waiting"]


def test_another_desks_ids_find_nothing() -> None:
    with running() as world:
        me, other = world.visitor(), world.visitor()
        theirs, chain = agents(other), other.get(L + "chains")["chains"][0]["id"]
        folder = other.get(L + "folders")["folders"][0]["id"]
        for agent in theirs.values():
            assert me.http.get(f"/api/{L}agents/{agent}/tasks").status_code == 404
            assert refused(me.post(f"{L}agents/{agent}/ask", {"task": "x"})) == (404, "run.no_agent")
            assert me.post(f"{L}agents/{agent}", {"enabled": False, "cap_minor": 0}).status_code == 404
        assert refused(me.post(f"{L}chains/{chain}/run")) == (404, "chain.unknown")
        assert me.http.get(f"/api/{L}folders/{folder}/list").status_code == 404


def test_ending_or_restarting_a_desk_stops_its_agents() -> None:
    with desk(Claude(wait=0.05)) as (world, me):
        ok(me.post(f"{L}agents/{agents(me)['Customer Support']}/ask", {"task": "Sort the emails"}))
        assert me.post("desk/reset").status_code == 204
        with of_app(world.app._app).store.tx() as tx:
            row = tx.one("SELECT id FROM desks")
            assert row is not None
        assert not crew(world).busy(row["id"])
        assert me.get(f"{L}agent-status") == {"agents": []}
        world.clock.pass_(hours=2)


@pytest.mark.parametrize("path", ["agents", "scout", "chains", "folders", "summaries", "activity", "pulse"])
def test_nobody_reads_it_without_signing_in(path: str) -> None:
    with running() as world:
        assert world.visitor(signed_in=False).http.get(f"/api/{L}{path}").status_code == 401


def test_the_pulse_moves_when_an_agent_got_further_and_not_for_the_owners_own_clicks() -> None:
    with desk() as (_, me):
        first = me.get(L + "pulse")["mark"]
        rows = ok(me.post(L + "emails/needs-you/read"))["rows"]
        ok(me.post(f"{L}emails/{rows[0]['id']}/mark", {"mark": "dealt_with"}))
        assert me.get(L + "pulse")["mark"] == first
        give(me, "Website Monitor", "Check the website")
        assert me.get(L + "pulse")["mark"] != first


def test_a_time_that_passed_before_the_desk_opened_is_not_made_up_for() -> None:
    with desk() as (world, me):
        world.clock.pass_(minutes=5)
        me.get(L + "agents")

        async def due() -> int:
            return int(crew(world).start_due())

        assert me.http.portal.call(due) == 0  # type: ignore[union-attr]


def test_the_headline_is_the_agents_before_and_after_their_first_job() -> None:
    with desk() as (_, me):

        def first() -> tuple[str, str, int]:
            card = me.get("workspaces/desert-rose")["cards"][0]
            return card["id"], card["metrics"][0]["label"], card["metrics"][0]["value"]["value"]

        assert first() == ("agents", "Agents ready", 4)
        full_round(me)
        assert first() == ("agents", "Jobs done", 4)
        cards = me.get("workspaces/desert-rose")["cards"]
        assert [card["id"] for card in cards if not card["sample"]] == [
            "agents", "own-website", "content", "inbox",
        ]  # fmt: skip
        assert [card["id"] for card in cards[4:]] == ["monitoring", "code", "payments"]


def test_the_full_round_starts_by_itself_and_its_agents_do_not_start_twice() -> None:
    with desk() as (world, me):
        chain = me.get(L + "chains")["chains"][0]
        assert (chain["schedule"]["time"], len(chain["schedule"]["days"])) == ("07:00", 7)
        assert not any(one["on"] for one in me.get(L + "agent-schedules")["schedules"])
        world.clock.pass_(hours=19, minutes=5)  # 07:05 the next day
        me.get(L + "agents")

        async def due() -> int:
            return int(crew(world).start_due())

        assert me.http.portal.call(due) == 1  # type: ignore[union-attr]
        found = until(
            me, L + "chains", lambda p: (p["chains"][0]["last_run"] or {}).get("state") == "finished"
        )
        assert found["chains"][0]["last_run"]["step"] == 4


def test_the_pulse_tells_the_owners_steps_apart_from_the_agents() -> None:
    with desk(others=True) as (_, me):

        def moved(step: Any) -> tuple[bool, bool]:
            before = me.get(L + "pulse")
            step()
            after = me.get(L + "pulse")
            return before["mark"] != after["mark"], before["yours"] != after["yours"]

        assert moved(lambda: give(me, "Website Monitor", "Check the website")) == (True, False)
        fix = me.get(L + "proposals")["proposals"][0]["id"]
        given = yes(me, f"{L}proposals/{fix}/options")
        assert moved(lambda: me.post(f"{L}proposals/{fix}/approve", {"credential": given})) == (False, True)
        fix = me.get(L + "proposals")["proposals"][0]["id"]
        assert moved(lambda: me.post(f"{L}proposals/{fix}/reject", {})) == (False, True)
        chain = me.get(L + "chains")["chains"][0]["id"]
        assert moved(lambda: me.post(f"{L}chains/{chain}/pause")) == (False, True)
        assert moved(lambda: me.get(L + "folders")) == (False, False)
        lesson = me.get("workspaces")[1]["id"]
        off = {"enabled": False, "cap_minor": 100}
        assert moved(lambda: ok(me.post(f"workspaces/{lesson}/settings", off))) == (False, True)


def test_the_overview_is_right_after_the_owners_yes_and_no() -> None:
    with desk() as (_, me):
        full_round(me)

        def shown() -> dict[tuple[str, str], int]:
            return {
                (card["id"], one["label"]): one["value"].get("value", 0)
                for card in me.get("workspaces/desert-rose")["cards"]
                for one in card["metrics"]
            }

        before = shown()
        price = next(p for p in me.get(L + "proposals")["proposals"] if p["server_tool"] == "Change a price")
        path = f"{L}proposals/{price['id']}"
        ok(me.post(f"{path}/approve", {"credential": yes(me, f"{path}/options")}))
        after = shown()
        for key, change in (
            (("own-website", "To put right"), -1), (("own-website", "Put right"), 1),
            (("agents", "Waiting for your yes"), -1),
        ):  # fmt: skip
            assert after[key] - before[key] == change, key


def test_the_logs_tell_desert_roses_story_in_plain_words() -> None:
    with desk() as (_, me):
        full_round(me)
        path = "logs?level=info&days=1&project=desert-rose"
        lines = me.get(path)["lines"]
        said = " ".join(line["what"] for line in lines)
        for part in (
            "Customer Support started",
            "Head of Operations finished",
            "The Board sent",
            "The Board read",
        ):
            assert part in said
        assert all(
            line["what"] and line["why"] and line["fields"]["project"] == "desert-rose" for line in lines
        )
        price = next(p for p in me.get(L + "proposals")["proposals"] if p["server_tool"] == "Change a price")
        way = f"{L}proposals/{price['id']}"
        ok(me.post(f"{way}/approve", {"credential": yes(me, f"{way}/options")}))
        assert "You approved exactly this" in " ".join(line["what"] for line in me.get(path)["lines"])
        subjects = [email["subject"] for email in me.desk()["emails"]]
        assert not any(subject in line["what"] for subject in subjects for line in me.get(path)["lines"])


def test_the_bell_starts_calm() -> None:
    with desk(others=True) as (_, me):
        assert len(me.get("notifications")["items"]) == 3


def test_what_the_board_sent_back_stands_first_and_the_price_leads_the_proposals() -> None:
    with desk() as (_, me):
        full_round(me)
        first = me.get(L + "board")["messages"][0]["thread_id"]
        talk = [one for one in me.get(L + "board")["messages"] if one["thread_id"] == first]
        assert any(one["body"].startswith("**Sent back") for one in talk)
        names = [one["server_tool"] for one in me.get(L + "proposals")["proposals"]]
        assert names == ["Change a price", "Repair a link", "Publish a post"]
