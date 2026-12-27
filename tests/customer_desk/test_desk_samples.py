"""The sample businesses: every answer in the platform's own shape, one set of numbers, every step once."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import TypeAdapter

from agentzaaheen.core.api import (
    agent_ask,
    agent_chains,
    agent_schedules,
    agents,
    board,
    chain_results,
    folders,
    lessons,
    logs,
    profile,
    project_setup,
    proposals,
    publishing,
    scout,
    summaries,
    timeline,
    views,
)  # fmt: skip
from agentzaaheen.core.api.emails_waiting import EmailsWaitingOut
from agentzaaheen.core.api.summary import MAX_METRICS, DailySummary, first_line
from agentzaaheen.core.registry.roles import load_roles
from desk.portal import live
from desk.portal.chat import sample_facts
from desk.portal.samples import LIVE, SAMPLES, Sample
from desk.portal.samples import views as sample_views
from desk.portal.samples.parts import Business
from desk.portal.samples.roles import ROLES, SHARED
from desk.portal.samples.story import QUIET_RUNS, Story
from tests.customer_desk.world import NOON, Claude, Clock, Visitor, World, running

SLUGS = tuple(SAMPLES)
READS: dict[str, Any] = {
    "agents": agents.WorkspaceAgentsOut,
    "agent-status": agent_ask.AgentStatusesOut,
    "proposals": proposals.ProposalsOut,
    "board": board.BoardOut,
    "board/email-reports": board.BoardOut,
    "chains": agent_chains.ChainsOut,
    "chain-results": chain_results.ChainResultsOut,
    "agent-schedules": agent_schedules.AgentSchedulesOut,
    "scout": scout.ScoutView,
    "setup": project_setup.SetupOut,
    "profile": profile.ProfileOut,
    "folders": folders.FoldersOut,
    "left-laptop": folders.LeftLaptopOut,
    "emails-waiting": EmailsWaitingOut,
    "summaries": summaries.WorkspaceSummariesOut,
    "summaries/days": summaries.DaysOut,
    "activity": timeline.ActivityOut,
    "agent-tools": tuple[agents.ToolChoiceOut, ...],
}
HOME: dict[str, Any] = {
    "workspaces": tuple[views.ProjectSummary, ...],
    "roles": tuple[agents.RoleChoice, ...],
    "notifications": agent_ask.NotificationsOut,
    "summaries": summaries.BoardSummariesOut,
    "summaries/days": summaries.DaysOut,
    "briefings": summaries.BriefingsOut,
    "briefings/days": summaries.DaysOut,
    "activity": timeline.BoardActivityOut,
    "logs?level=info&days=30": logs.LogsOut,
}
# A quiet afternoon, before the summaries are made, the first minutes of a month, a Monday, a leap day.
MOMENTS = (
    datetime(2026, 12, 23, 8, 0, tzinfo=UTC), datetime(2027, 1, 4, 0, 30, tzinfo=UTC),
    datetime(2026, 12, 31, 20, 5, tzinfo=UTC), datetime(2027, 1, 11, 2, 0, tzinfo=UTC),
    datetime(2028, 2, 29, 19, 59, tzinfo=UTC),
)  # fmt: skip
BANNED = re.compile(
    r"\b(night|tonight|overnight|good morning|while you sleep|small shop|clean|professional|chairman|"
    r"tender|advert\w*|lorem)\b",
    re.IGNORECASE,
)


def shaped(model: Any, answer: Any) -> Any:
    """The answer in the platform's own shape, or an error. As JSON, so types are as strict as on the wire."""
    return TypeAdapter(model).validate_json(json.dumps(answer))


@pytest.fixture(scope="module")
def world() -> Iterator[World]:
    with running(visitor_desks=500, requests_per_minute=100_000) as one:
        yield one


@pytest.fixture
def me(world: World) -> Visitor:
    return world.visitor(others=True)


def path(slug: str, rest: str) -> str:
    return f"workspaces/{slug}/{rest}"


def test_roles_say_what_the_platform_says() -> None:
    library = load_roles(Path("src/agentzaaheen/plugins/roles"))
    real = {r.id: r.model_dump(mode="json") for r in agents.DashboardAgents.roles_of(library)}
    ours = {role["id"]: {**role, "tools": list(role["tools"])} for role in ROLES}
    assert set(SHARED) == set(real)
    assert {key: ours[key] for key in SHARED} == real
    assert {agent.role for one in SAMPLES.values() for agent in one.about.agents} <= set(ours)


@pytest.mark.parametrize("moment", MOMENTS, ids=lambda m: f"{m:%m-%d-%H%M}")
def test_every_answer_has_the_platforms_shape(moment: datetime) -> None:
    clock = Clock()
    clock.now = moment
    with running(clock=clock, requests_per_minute=100_000) as world:
        me = world.visitor(others=True)
        for name, model in HOME.items():
            shaped(model, me.get(name))
        for slug in SLUGS:
            shaped(views.ProjectDetail, me.get(f"workspaces/{slug}"))
            for name, model in READS.items():
                shaped(model, me.get(path(slug, name)))
            shaped(lessons.LessonsOut, me.post(path(slug, "lessons/read")).json())
            shaped(publishing.PublishingOut, me.post(path(slug, "publishing/read")).json())
            for agent in me.get(path(slug, "agents"))["agents"]:
                shaped(agent_ask.AgentTasksOut, me.get(path(slug, f"agents/{agent['id']}/tasks")))
                shaped(agent_ask.AgentAnswersOut, me.get(path(slug, f"agents/{agent['id']}/answers")))
            for day in me.get(path(slug, "summaries/days"))["days"]:
                shaped(summaries.SummaryDayOut, me.get(path(slug, f"summaries/day/{day}")))
                shaped(timeline.ActivityOut, me.get(path(slug, f"activity?day={day}")))
        for day in me.get("briefings/days")["days"]:
            shaped(summaries.BriefingDayOut, me.get(f"briefings/day/{day}"))
            shaped(summaries.BoardSummariesOut, me.get(f"summaries/day/{day}"))
            shaped(timeline.BoardActivityOut, me.get(f"activity?day={day}"))


@pytest.mark.parametrize("slug", SLUGS)
def test_the_chat_names_every_task_it_counts_and_every_business_without_payments(slug: str) -> None:
    with running(Claude(), first_page=False) as world:
        me = world.visitor()
        assert me.post("setup/others").status_code == 204
        with world.store.tx() as tx:
            (desk_id,) = (row["id"] for row in tx.all("SELECT id FROM desks"))
            facts = {one.id: one.text for one in sample_facts(tx, desk_id, slug, NOON)}
    said = facts[f"{slug}:yesterday"]
    counted = re.search(r"finished (\d+) task", said)
    assert counted is None or said.partition("task")[2].count(": ") >= int(counted[1])
    assert ("no payments connected" in facts[f"{slug}:revenue"]) == (slug == "clearwater")


@pytest.mark.parametrize("moment", MOMENTS, ids=lambda m: f"{m:%m-%d-%H%M}")
@pytest.mark.parametrize("slug", SLUGS)
def test_a_story_holds_together(slug: str, moment: datetime) -> None:
    about: Business = SAMPLES[slug].about
    told = Story(about, moment, moment)
    assert all(task.started < task.finished <= moment for task in told.tasks)
    assert len({task.id for task in told.tasks}) == len(told.tasks)
    assert all(result.at <= moment for result in told.results)
    for chain in about.chains:
        assert 2 <= len(chain.steps) <= 5
        assert {0} <= {work.back for work in chain.works}
        assert all(len(work.answers) == len(chain.steps) for work in chain.works)
    for agent in about.agents:
        assert agent.every is None or 0 in {work.back for work in agent.works}
        assert told.spent(agent.role) <= agent.cap
        assert any(task.role == agent.role for task in told.tasks), agent.role
    assert told.spent_in_all() <= about.cap
    # Even in the longest month nothing goes over a cap: the page would show agents that should have stopped.
    end = datetime(2026, 12, 31, 19, 59, tzinfo=UTC)
    late = Story(about, end, end)
    assert all(late.spent(agent.role) <= agent.cap for agent in about.agents)
    assert late.spent_in_all() <= about.cap
    messages = sample_views.board(told)
    assert all(datetime.fromisoformat(m["posted_at"]) <= moment for m in messages)
    assert len({m["id"] for m in messages}) == len(messages)


@pytest.mark.parametrize("slug", SLUGS)
def test_summaries_are_worded_and_judged_as_the_platform_does(me: Visitor, slug: str) -> None:
    for day in me.get(path(slug, "summaries"))["days"]:
        summary = shaped(DailySummary, day["summary"])
        assert day["line"] == first_line(summary)
        assert all(len(source.metrics) <= MAX_METRICS for source in summary.sources)


def waits_for_owner(me: Visitor, slug: str) -> int:
    """What the project's own head adds up: proposals, results, lessons and the agents' questions."""
    learned = me.post(path(slug, "lessons/read")).json()["lessons"]
    last: dict[str, dict[str, Any]] = {}
    for one in me.get(path(slug, "board"))["messages"]:  # the newest first
        last.setdefault(one["thread_id"], one)
    asks = [one for one in last.values() if one["author"] == "agent" and one["kind"] == "request"]
    candidates = [one for one in learned if one["status"] == "candidate"]
    results = int(me.get(path(slug, "chain-results"))["undecided"])
    return len(waiting(me, slug)) + results + len(candidates) + len(asks)


def test_every_page_says_the_same_numbers(me: Visitor) -> None:
    home = {one["id"]: one for one in me.get("workspaces")}
    bell = Counter(one["workspace"] for one in me.get("notifications")["items"])
    lines = me.get("summaries")["workspaces"]
    assert set(home) == set(lines) == {LIVE, *SLUGS}
    for slug in SLUGS:
        detail = me.get(f"workspaces/{slug}")
        assert detail["project"] == home[slug]
        found = me.get(path(slug, "agents"))
        assert found["spent_minor"] == sum(one["spent_minor"] for one in found["agents"])
        results = me.get(path(slug, "chain-results"))
        waiting = [r for r in results["results"] if r["review"]["decision"] is None]
        assert results["undecided"] == len(waiting)
        the_board = next(card for card in detail["cards"] if card["id"] == "board")
        numbers = {m["label"]: m["value"]["value"] for m in the_board["metrics"]}
        assert numbers["Waiting for you"] == waits_for_owner(me, slug)
        tasks = [
            task
            for one in found["agents"]
            for task in me.get(path(slug, f"agents/{one['id']}/tasks"))["tasks"]
        ]
        assert bell[slug] == sum(1 for task in tasks if not task["seen"]) > 0
        newest = me.get(path(slug, "summaries"))["days"][0]
        assert newest["line"] == lines[slug]["line"]
        assert newest["summary"]["health"] == lines[slug]["health"]
        # The numbers of the newest summary are the ones on the Overview.
        cards = {card["id"]: card["metrics"] for card in detail["cards"]}
        for source in newest["summary"]["sources"]:
            if source["card"] != "uptime":
                assert source["metrics"] == cards[source["card"]]
        # A chain's last review is the newest result of that chain.
        for chain in me.get(path(slug, "chains"))["chains"]:
            result = next(r for r in results["results"] if r["chain_id"] == chain["id"])
            assert chain["last_review"] == result["review"]
    newest = me.get("briefings")["briefings"][0]["message"]
    look = sum(1 for one in lines.values() if one["health"] in {"warn", "alert"})
    assert newest.startswith(f"{len(home)} projects; {look} need")
    assert all(line["line"] in newest for line in lines.values())


def test_the_harness_is_there_to_see() -> None:
    for one in SAMPLES.values():
        about = one.about
        works = [w for a in about.agents for w in a.works] + [w for c in about.chains for w in c.works]
        assert 5 <= len(about.agents) <= 9
        assert any(work.earlier for work in works), "the Board sent something back"
        assert all(sent.review.points for work in works for sent in work.earlier)
        assert any(work.decision == "board" for work in works)
        assert all(not work.review.points for work in works if work.decision == "board"), "as the real rule"
        assert {lesson.status for lesson in about.lessons} >= {"candidate", "active"}
        times = [a.every.time for a in about.agents if a.every] + [c.every.time for c in about.chains]
        assert len(set(times)) == len(times)
    listed = [every for one in SAMPLES.values() for every in one.about.agents if every.every is not None]
    hours = {int(agent.every.time[:2]) for agent in listed if agent.every is not None}
    assert min(hours) < 5
    assert max(hours) > 20


def test_words_are_plain_and_make_no_wrong_claim(me: Visitor) -> None:
    pages = [me.get(name) for name in HOME if name != "roles"]
    for slug in SLUGS:
        pages.append(me.get(f"workspaces/{slug}"))
        pages += [me.get(path(slug, name)) for name in READS]
        pages.append(me.post(path(slug, "lessons/read")).json())
        for agent in me.get(path(slug, "agents"))["agents"]:
            pages.append(me.get(path(slug, f"agents/{agent['id']}/tasks")))
    text = json.dumps(pages, ensure_ascii=False)
    text = text.replace('"author": "chairman"', "").replace('"chairman": ', "")  # the platform's own field
    assert BANNED.findall(text) == []
    # Nothing points at a real page: only names that can never exist.
    hosts = set(re.findall(r"https?://([a-z0-9.-]+)", text))
    assert hosts
    assert all(host.endswith(".example") for host in hosts)


def test_home_is_quick_to_read(me: Visitor) -> None:
    for slug in SLUGS:
        found = me.get(path(slug, "proposals"))["proposals"]
        results = me.get(path(slug, "chain-results"))
        assert 1 <= len(waiting(me, slug)) + results["undecided"] <= 2
        assert not any(p["held"] for p in found[:2])
        # A business person reads these: words, not names of machines, and a few lines.
        for one in found:
            assert "_" not in one["server_tool"] + "".join(one["arguments"])
            assert len(one["arguments"]) <= 4
            assert all(isinstance(value, str) for value in one["arguments"].values())
        assert all("scout" not in day["line"] for day in me.get(path(slug, "summaries"))["days"])
    words = [one["task"] for one in me.get("notifications")["items"]]
    assert not any(task.startswith(("Do it again", "Step ")) for task in words)


@pytest.mark.parametrize("slug", SLUGS)
@pytest.mark.parametrize("weekday", range(7))
def test_the_minutes_say_what_was_sent_back_and_why(slug: str, weekday: int) -> None:
    for hour in (1, 9, 19):
        now = datetime(2027, 1, 4 + weekday, hour, 30, tzinfo=UTC)
        told = Story(SAMPLES[slug].about, now, now)
        minutes = next(m["body"] for m in sample_views.board(told) if m["author"] == "secretary")
        assert "It sent back “" in minutes
        assert "0 times" not in minutes


def test_lessons_rest_on_what_they_say(me: Visitor) -> None:
    for slug in SLUGS:
        for one in me.post(path(slug, "lessons/read")).json()["lessons"]:
            if one["kind"] == "person.taught":
                continue
            answer = me.post(path(slug, f"lessons/{one['id']}/evidence/read"))
            found = shaped(lessons.EvidenceOut, answer.json())
            assert len(found.items) == one["evidence"] >= 2
            assert len({item.work.at.date() for item in found.items if item.work}) == one["days"]
            assert one["helped"] + one["contradicted"] <= one["runs"] or one["status"] == "candidate"


def signed(me: Visitor, asked: str, step: str, body: dict[str, Any] | None = None) -> Any:
    """Ask, say yes in the page's dialog, and do it."""
    options = me.post(asked, body)
    assert options.status_code == 200, options.text
    credential = {"demo": True, "challenge": options.json()["options"]["challenge"]}
    return me.post(step, {**(body or {}), "credential": credential})


def waiting(me: Visitor, slug: str) -> list[dict[str, Any]]:
    return [p for p in me.get(path(slug, "proposals"))["proposals"] if p["status"] == "proposed"]


@pytest.mark.parametrize("slug", ["palm-grove", "clearwater"])
def test_a_proposal_goes_once_and_only_with_a_yes(me: Visitor, slug: str) -> None:
    one = next(p for p in waiting(me, slug) if not p["held"])
    at = path(slug, f"proposals/{one['id']}")
    refused = me.post(f"{at}/approve", {"credential": None})
    assert (refused.status_code, refused.json()["detail"]) == (403, "proposal.needs_passkey")
    before = len(waiting(me, slug))
    done = signed(me, f"{at}/options", f"{at}/approve")
    assert done.status_code == 200
    told = shaped(proposals.DecidedOut, done.json())
    assert told.verdict == "proposal.sent"
    assert len(waiting(me, slug)) == before - 1
    again = me.post(f"{at}/options")
    assert (again.status_code, again.json()["detail"]) == (409, "proposal.already_decided")
    assert any("sent once" in line["what"] for line in me.get("logs?level=info&days=1")["lines"])


def test_a_yes_is_for_one_thing_and_one_time(me: Visitor) -> None:
    mine = next(p for p in waiting(me, "palm-grove") if not p["held"])
    other = next(p for p in waiting(me, "clearwater") if not p["held"])
    asked = me.post(path("palm-grove", f"proposals/{mine['id']}/options")).json()["options"]
    yes = {"credential": {"demo": True, "challenge": asked["challenge"]}}
    wrong = me.post(path("clearwater", f"proposals/{other['id']}/approve"), yes)
    assert (wrong.status_code, wrong.json()["detail"]) == (403, "yes.refused")
    agent = me.get(path("palm-grove", "agents"))["agents"][0]
    more = {"enabled": True, "cap_minor": 99_999, **yes}
    assert me.post(path("palm-grove", f"agents/{agent['id']}"), more).json()["detail"] == "yes.refused"
    assert me.post(path("palm-grove", f"proposals/{mine['id']}/approve"), yes).status_code == 200
    assert me.post(path("palm-grove", f"proposals/{mine['id']}/approve"), yes).status_code == 409


def test_a_held_proposal_can_only_be_rejected(me: Visitor, monkeypatch: pytest.MonkeyPatch) -> None:
    about = SAMPLES["palm-grove"].about
    open_ = tuple(replace(p, status="proposed") if p.held else p for p in about.proposals)
    monkeypatch.setitem(SAMPLES, "palm-grove", Sample(replace(about, proposals=open_)))
    held = next(p for p in waiting(me, "palm-grove") if p["held"])
    at = path("palm-grove", f"proposals/{held['id']}")
    assert me.post(f"{at}/options").json()["detail"] == "proposal.held"
    assert me.post(f"{at}/approve", {"credential": {"challenge": "x"}}).json()["detail"] == "proposal.held"
    assert me.post(f"{at}/reject").json()["verdict"] == "proposal.rejected"
    assert held["id"] not in {p["id"] for p in waiting(me, "palm-grove")}


def test_one_that_failed_can_be_proposed_again(me: Visitor) -> None:
    found = me.get(path("palm-grove", "proposals"))["proposals"]
    failed = next(p for p in found if p["status"] == "failed")
    at = path("palm-grove", f"proposals/{failed['id']}")
    assert me.post(f"{at}/again").json()["verdict"] == "proposal.proposed_again"
    assert me.post(f"{at}/again").json()["detail"] == "proposal.not_failed"
    assert failed["id"] in {p["id"] for p in waiting(me, "palm-grove")}


@pytest.mark.parametrize("slug", ["palm-grove", "trailmate"])
@pytest.mark.parametrize("decision", ["accepted", "set_aside"])
def test_a_result_is_decided_once_and_the_counts_follow(me: Visitor, slug: str, decision: str) -> None:
    found = me.get(path(slug, "chain-results"))
    one = next(r for r in found["results"] if r["review"]["decision"] is None)
    at = path(slug, f"chain-results/{one['id']}/decide")
    told = shaped(chain_results.ChainResultsOut, me.post(at, {"decision": decision}).json())
    assert told.undecided == found["undecided"] - 1
    assert me.post(at, {"decision": decision}).json()["detail"] == "chain_result.decided"
    card = next(c for c in me.get(f"workspaces/{slug}")["cards"] if c["id"] == "board")
    assert card["metrics"][2]["value"]["value"] == waits_for_owner(me, slug)


@pytest.mark.parametrize("slug", SLUGS)
def test_lessons_are_accepted_switched_and_forgotten(me: Visitor, slug: str) -> None:
    def every() -> dict[str, dict[str, Any]]:
        return {one["id"]: one for one in me.post(path(slug, "lessons/read")).json()["lessons"]}

    one = next(x for x in every().values() if x["status"] == "candidate" and x["trust"] == "untrusted")
    at = path(slug, f"lessons/{one['id']}")
    assert me.post(f"{at}/accept", {"text": None}).json()["detail"] == "lesson.needs_passkey"
    # The yes is for exactly these words.
    asked = me.post(f"{at}/accept/options", {"text": "Say how many."}).json()["options"]
    yes = {"credential": {"challenge": asked["challenge"]}}
    assert me.post(f"{at}/accept", {"text": "Say something else.", **yes}).json()["detail"] == "yes.refused"
    done = shaped(lessons.LessonOut, me.post(f"{at}/accept", {"text": "Say how many.", **yes}).json())
    assert (done.status, done.text, done.runs) == ("active", "Say how many.", 0)
    assert me.post(f"{at}/switch-off").json()["status"] == "off"
    assert me.post(f"{at}/switch-off").json()["detail"] == "lesson.changed"
    assert me.post(f"{at}/switch-on").json()["status"] == "active"
    assert me.post(f"{at}/delete").json() == {"deleted": True}
    assert one["id"] not in every()
    assert me.post(f"{at}/switch-on").json()["detail"] == "lesson.unknown"


def test_a_trusted_lesson_needs_no_passkey_and_can_be_set_aside(me: Visitor, world: World) -> None:
    def candidate(who: Visitor) -> str:
        found = who.post(path("palm-grove", "lessons/read")).json()["lessons"]
        return str(next(x["id"] for x in found if x["status"] == "candidate" and x["trust"] == "trusted"))

    at = path("palm-grove", f"lessons/{candidate(me)}")
    assert me.post(f"{at}/accept", {"text": None}).json()["status"] == "active"
    other = world.visitor(others=True)
    at = path("palm-grove", f"lessons/{candidate(other)}")
    assert other.post(f"{at}/set-aside").json()["status"] == "set_aside"


def test_the_owner_teaches_an_agent(me: Visitor) -> None:
    at = path("clearwater", "lessons/teach")
    role = "role:content-writer"
    made = shaped(lessons.LessonOut, me.post(at, {"applies_to": role, "text": " Use  short words. "}).json())
    assert (made.text, made.status, made.runs, made.helped) == ("Use short words.", "active", 0, 0)
    for text, code in (
        ("", "too_short"), ("x " * 151, "too_long"), ("See https://a.example now", "link"),
        ("Always promise 50 dirhams", "price"),
    ):  # fmt: skip
        assert me.post(at, {"applies_to": role, "text": text}).json()["detail"] == f"lesson.{code}"
    for who in ("role:stock-watcher", "task:email_reply", "content-writer"):
        assert me.post(at, {"applies_to": who, "text": "Hello"}).json()["detail"] == "lesson.unknown_role"
    assert me.post(path("clearwater", f"lessons/{made.id}/switch-off")).json()["status"] == "off"
    export = me.post(path("clearwater", "lessons/export"))
    assert "attachment" in export.headers["content-disposition"]
    assert str(made.id) in export.text
    assert me.post(path("clearwater", f"lessons/{made.id}/delete")).json() == {"deleted": True}
    refused = 0
    for _ in range(120):
        refused += me.post(at, {"applies_to": role, "text": " ".join(["ي" * 98] * 3)}).status_code == 409
    assert refused, "a desk keeps only so much"


def test_the_bell_empties(me: Visitor) -> None:
    items = me.get("notifications")["items"]
    first = next(one for one in items if one["workspace"] == "trailmate")
    seen = me.post(path("trailmate", "tasks/seen"), {"task_ids": [first["task_id"], "not-a-task"]})
    assert seen.json() == {"marked": 1}
    assert me.post(path("trailmate", "tasks/seen"), {"task_ids": [first["task_id"]]}).json() == {"marked": 0}
    left = [one for one in me.get("notifications")["items"] if one["workspace"] == "trailmate"]
    assert me.post(path("trailmate", "tasks/seen")).json() == {"marked": len(left)}
    now = me.get("notifications")["items"]
    assert [one for one in now if one["workspace"] == "trailmate"] == []
    assert [one for one in now if one["workspace"] == "clearwater"]


def asking(messages: list[dict[str, Any]]) -> set[str]:
    """The conversations whose last word is an agent's question to the owner, as the page counts them."""
    last: dict[str, dict[str, Any]] = {}
    for one in messages:  # the newest first
        last.setdefault(one["thread_id"], one)
    asks = {thread for thread, one in last.items() if one["author"] == "agent" and one["kind"] == "request"}
    return {thread for thread in asks if last[thread]["channel"] in {"project", "help", "board"}}


@pytest.mark.parametrize("slug", SLUGS)
def test_the_owner_answers_an_agent(me: Visitor, slug: str) -> None:
    waits = asking(me.get(path(slug, "board"))["messages"])
    assert len(waits) == 1
    thread = waits.pop()
    body = {"channel": "help", "kind": "discussion", "body": "Yes, please.", "reply_to": thread}
    answer = me.post(path(slug, "board"), body)
    kept = shaped(board.PostOut, answer.json()).message
    assert answer.status_code == 201
    assert (kept.author, kept.body, str(kept.thread_id), kept.answers) == (
        "chairman",
        "Yes, please.",
        thread,
        True,
    )
    messages = me.get(path(slug, "board"))["messages"]
    shaped(board.BoardOut, {"messages": messages})
    assert str(kept.id) in {m["id"] for m in messages}
    assert asking(messages) == set()
    assert len({m["channel"] for m in messages if m["thread_id"] == thread}) == 1
    missing = me.post(path(slug, "board"), {**body, "reply_to": "nothing"})
    assert missing.json()["detail"] == "board.no_such_message"


def test_agents_and_chains_pause_with_a_click_and_go_on_with_a_yes(me: Visitor) -> None:
    slug = "palm-grove"
    agent = me.get(path(slug, "agents"))["agents"][0]
    at, off = path(slug, f"agents/{agent['id']}"), {"enabled": False, "cap_minor": agent["cap_minor"]}
    assert shaped(agents.WorkspaceAgentsOut, me.post(at, off).json()).agents[0].enabled is False
    on = {**off, "enabled": True}
    assert me.post(at, on).json()["detail"] == "agents.needs_passkey"
    assert signed(me, f"{at}/options", at, on).json()["agents"][0]["enabled"] is True
    higher = {"enabled": True, "cap_minor": agent["cap_minor"] + 1}
    assert me.post(at, higher).json()["detail"] == "agents.needs_passkey"
    assert me.post(at, {"enabled": True, "cap_minor": 5}).json()["agents"][0]["cap_minor"] == 5
    settings = path(slug, "settings")
    assert me.post(settings, {"enabled": False, "cap_minor": None}).json()["enabled"] is False
    assert signed(me, f"{settings}/options", settings, {"enabled": True, "cap_minor": 6_000}).json()[
        "enabled"
    ]

    chain = me.get(path(slug, "chains"))["chains"][0]
    at = path(slug, f"chains/{chain['id']}")
    assert me.post(f"{at}/pause").json()["chains"][0]["state"] == "paused"
    assert me.post(f"{at}/pause").json()["detail"] == "chain.not_on"
    assert me.post(f"{at}/resume", {"credential": None}).json()["detail"] == "chain.needs_passkey"
    asked = me.post(path(slug, "chains/options"), {"change": "resume", "chain_id": chain["id"]}).json()
    yes = {"credential": {"challenge": asked["options"]["challenge"]}}
    assert me.post(f"{at}/resume", yes).json()["chains"][0]["state"] == "on"
    assert me.post(f"{at}/resume", yes).status_code == 409


def test_folders_open_but_never_a_blocked_file(me: Visitor) -> None:
    for slug in SLUGS:
        for one in me.get(path(slug, "folders"))["folders"]:
            at = path(slug, f"folders/{one['id']}")

            def walk(where: str, at: str = at) -> Iterator[tuple[str, dict[str, Any]]]:
                listing = me.get(f"{at}/list?path={where}")
                shaped(folders.ListingOut, listing)
                for entry in listing["entries"]:
                    name = f"{where}/{entry['name']}".strip("/")
                    if entry["kind"] == "folder":
                        yield from walk(name)
                    else:
                        yield name, entry

            files = dict(walk(""))
            assert sum(1 for e in files.values() if e["refused"] is None) == one["status"]["indexed"]
            for name, entry in files.items():
                answer = me.http.get(f"/api/{at}/read?path={name}")
                assert answer.status_code == (403 if entry["refused"] else 200)
                if not entry["refused"]:
                    shaped(folders.TextOut, answer.json())
    grove = me.get(path("palm-grove", "folders"))["folders"][0]["id"]
    at = path("palm-grove", f"folders/{grove}")
    hits = shaped(folders.SearchOut, me.get(f"{at}/search?q=insulin frozen")).hits
    assert [hit.name for hit in hits] == ["policies/cold-chain.md"]
    assert me.get(f"{at}/search?q=")["detail"] == "bridge.bad_query"
    assert me.get(f"{at}/list?path=../..")["detail"] == "bridge.not_found"
    assert me.get(f"{at}/read?path=../secrets")["detail"] == "bridge.not_found"


def test_sources_in_folders_are_really_there() -> None:
    for one in SAMPLES.values():
        about = one.about
        files = {name for folder in about.folders for name in folder.files}
        works = [w for a in about.agents for w in a.works] + [w for c in about.chains for w in c.works]
        answers = [a for w in works for a in (*w.answers, *(sent.answer for sent in w.earlier))]
        answers += [asked.answer for agent in about.agents for asked in agent.asked if asked.answer]
        named = {s.removeprefix("folder: ") for a in answers for s in a.sources if s.startswith("folder: ")}
        assert {name for name in named if "(" not in name} <= files, about.id
        for answer in answers:
            marks = {int(n) for n in re.findall(r"\[(\d)\]", answer.body)}
            assert marks <= set(range(1, len(answer.sources) + 1)), answer.title


def test_logs_follow_their_filters(me: Visitor) -> None:
    every = me.get("logs?level=info&days=30")
    assert every["more"] is True
    today = me.get("logs?level=warning&days=7")["lines"]
    assert today
    assert {line["level"] for line in today} <= {"warning", "error"}
    errors = me.get("logs?level=error&days=30")["lines"]
    assert errors
    assert {line["level"] for line in errors} == {"error"}
    mine = me.get("logs?level=info&days=7&project=trailmate")["lines"]
    assert mine
    assert {line["fields"]["project"] for line in mine} == {"trailmate"}
    trace = next(line["trace_id"] for line in mine if line["trace_id"])
    one = me.get(f"logs?level=info&days=30&trace={trace}")["lines"]
    assert one
    assert {line["trace_id"] for line in one} == {trace}
    stamps = [line["timestamp"] for line in every["lines"]]
    assert sorted(stamps, key=datetime.fromisoformat, reverse=True) == stamps
    assert me.http.get("/api/logs?days=31").status_code == 422
    assert me.http.get("/api/logs?trace=xyz").status_code == 422
    assert all(line["what"] and line["why"] for line in every["lines"])


def test_what_a_sample_cannot_do_is_refused_in_words(me: Visitor) -> None:
    agent = me.get(path("trailmate", "agents"))["agents"][0]["id"]
    chain = me.get(path("trailmate", "chains"))["chains"][0]["id"]
    words = Path("apps/customer-desk/ui/src/demoWords.ts").read_text(encoding="utf-8")
    http = me.http
    base = "/api/workspaces/trailmate"
    tries = [
        http.post(f"{base}/agents/{agent}/ask", json={"task": "Hello"}),
        http.post(f"{base}/chains/{chain}/run", json={}),
        http.post(f"{base}/chains/{chain}/remove", json={}),
        http.post(f"{base}/chains", json={"name": "x", "task": "y", "steps": []}),
        http.patch(f"{base}/chains/{chain}", json={}),
        http.put(f"{base}/chains/{chain}/schedule", json={}),
        http.put(f"{base}/agents/{agent}/schedule", json={}),
        http.put(f"{base}/setup", json={}),
        http.post(f"{base}/agents", json={"role_id": "developer"}),
        http.post(f"{base}/archive", json={}),
        http.post(f"{base}/folders", json={"path": "C:\\", "setting": "off"}),
        http.delete(f"{base}/folders/x"),
        http.post(f"{base}/scout", json={}),
        http.post("/api/workspaces", json={"name": "Mine", "repo": None}),
    ]
    for answer in tries:
        assert answer.status_code == 403
        assert f'"{answer.json()["detail"]}"' in words
    assert http.post("/api/workspaces/nobody/archive", json={}).status_code == 404
    assert http.post(f"/api/workspaces/{LIVE}/no-such-step", json={}).status_code == 404


def test_desks_stay_apart(world: World) -> None:
    one, two = world.visitor(others=True), world.visitor(others=True)
    before = {
        name: two.get(path("palm-grove", name)) for name in ("proposals", "board", "chain-results", "agents")
    }
    for proposal in waiting(one, "palm-grove"):
        one.post(path("palm-grove", f"proposals/{proposal['id']}/reject"))
    one.post(path("palm-grove", "board"), {"body": "Only on my desk"})
    one.post(path("palm-grove", "tasks/seen"))
    agent = one.get(path("palm-grove", "agents"))["agents"][0]
    one.post(path("palm-grove", f"agents/{agent['id']}"), {"enabled": False, "cap_minor": None})
    assert {name: two.get(path("palm-grove", name)) for name in before} == before
    assert "Only on my desk" not in json.dumps(two.get(path("palm-grove", "board")))
    # A yes asked on one desk is worth nothing on another.
    there = next(p for p in waiting(two, "palm-grove") if not p["held"])
    at = path("palm-grove", f"proposals/{there['id']}")
    three = world.visitor(others=True)
    asked = three.post(f"{at}/options").json()["options"]
    assert two.post(f"{at}/approve", {"credential": {"challenge": asked["challenge"]}}).status_code == 403


def test_the_door_is_shut_without_a_desk(world: World) -> None:
    stranger = world.visitor(signed_in=False)
    for name in (*HOME, *(path("palm-grove", read) for read in READS)):
        assert stranger.http.get(f"/api/{name}").status_code == 401
    assert stranger.post(path("palm-grove", "lessons/read")).status_code == 401


def test_nothing_unknown_and_nothing_long_is_taken(me: Visitor) -> None:
    at = path("palm-grove", "board")
    assert me.post(at, {"body": "x" * 1_001}).status_code == 422
    assert me.post(at, {"body": "x", "extra": 1}).status_code == 422
    assert me.post(at, {"body": "x", "channel": "nowhere"}).status_code == 422
    assert me.post(at, {"body": "   "}).status_code == 422
    assert me.post(path("palm-grove", "tasks/seen"), {"task_ids": ["x"] * 51}).status_code == 422


def test_the_past_stays_put_while_a_visitor_looks(world: World) -> None:
    clock = Clock()
    with running(clock=clock, requests_per_minute=100_000) as other:
        me = other.visitor(others=True)
        before = me.get(path("palm-grove", "chain-results"))
        clock.pass_(hours=9)
        assert me.get(path("palm-grove", "chain-results")) == before


def test_quiet_runs_say_so() -> None:
    now = MOMENTS[0]
    told = Story(SAMPLES["trailmate"].about, now, now)
    quiet = [task for task in told.tasks if task.code == "run.nothing_new"]
    assert quiet
    assert all(not task.failed and not task.answers for task in quiet)
    per_role = Counter(task.role for task in quiet)
    assert max(per_role.values()) < QUIET_RUNS


def test_the_owners_settings_move_the_clock(me: Visitor) -> None:
    kept = me.get("settings")
    names = (
        "time_zone",
        "briefing_gather_time",
        "briefing_send_time",
        "weekly_meeting_day",
        "owner_display_name",
        "product_name",
    )
    wish = {name: kept[name] for name in names}
    wish |= {"time_zone": "Asia/Karachi", "briefing_gather_time": "06:30", "weekly_meeting_day": "sunday"}
    assert signed(me, "settings/options", "settings", wish).status_code == 200
    newest = me.get(path("trailmate", "summaries"))["days"][0]
    made = datetime.fromisoformat(newest["made_at"])
    assert f"{made:%H:%M %z}" == "06:30 +0500"
    assert me.get(path("trailmate", "agent-schedules"))["zone"] == "Asia/Karachi"
    minutes = next(m for m in me.get(path("trailmate", "board"))["messages"] if m["author"] == "secretary")
    assert datetime.fromisoformat(minutes["posted_at"]).strftime("%A") == "Sunday"


@pytest.mark.parametrize("slug", SLUGS)
def test_customize_tells_the_same_story(me: Visitor, slug: str) -> None:
    def approvals() -> dict[str, Any]:
        week: dict[str, Any] = me.post(path(slug, "board-approvals/read")).json()["week"]
        return week

    card = next(c for c in me.get(f"workspaces/{slug}")["cards"] if c["id"] == "board")
    before = approvals()
    assert before["by_board"] == card["metrics"][0]["value"]["value"] > 0
    assert before["waiting"] == me.get(path(slug, "chain-results"))["undecided"]
    one = me.get(path(slug, "chain-results"))["results"][0]
    if before["waiting"]:  # what waits comes first
        me.post(path(slug, f"chain-results/{one['id']}/decide"), {"decision": "accepted"})
        after = approvals()
        assert (after["by_people"], after["waiting"]) == (before["by_people"] + 1, before["waiting"] - 1)

    built = me.get(path(slug, "profile"))
    mine = next(p for p in me.get("connections")["projects"] if p["slug"] == slug)
    services = {s["connector"]: s for s in mine["services"] if s["status"] == "live"}
    offered = {s["connector"] for s in mine["services"]}
    assert services["github"]["settings"]["repo"] == built["repo"]
    assert {p["id"] for p in built["providers"]} & offered == set(services) - {"uptime"}
    assert not any(s.get("mailbox") for s in services.values()), "no Email tab without emails"


def test_the_live_share_is_used_when_there_is_one(me: Visitor, monkeypatch: pytest.MonkeyPatch) -> None:
    now = MOMENTS[0]
    line = {
        "day": "2026-12-23",
        "made_at": now.isoformat(),
        "health": "warn",
        "line": "Told by the live one.",
    }
    bell = {
        "workspace": LIVE, "workspace_name": "Desert Rose Trading", "agent_id": str(uuid4()),
        "agent_title": "Customers", "task_id": str(uuid4()), "task": "Read the inbox",
        "state": "finished", "finished_at": (now - timedelta(minutes=1)).isoformat(),
    }  # fmt: skip
    share = {"summary": line, "notifications": [bell], "activity": None, "logs": "not a list"}
    monkeypatch.setattr(live, "home_items", lambda tx, desk_id, now: share, raising=False)
    assert me.get("summaries")["workspaces"][LIVE] == line
    assert "Told by the live one." in me.get("briefings")["briefings"][0]["message"]
    assert me.get("notifications")["items"][0]["workspace"] == LIVE
    assert LIVE not in me.get("activity")["workspaces"]
    assert me.get("logs?days=1")["kept"] is True
    monkeypatch.setattr(live, "home_items", lambda tx, desk_id, now: None, raising=False)
    assert LIVE in me.get("summaries")["workspaces"]


def test_making_the_summaries_now_waits_for_their_time_and_then_counts_every_business() -> None:
    clock = Clock()
    with running(clock=clock) as world:
        clock.now = datetime(2026, 12, 23, 20, 30, tzinfo=UTC)  # half past midnight in Dubai: none is due yet
        me = world.visitor(others=True)
        early = me.post("summaries/make")
        assert (early.status_code, early.json()) == (409, {"detail": "demo.not_yet"})
        clock.now = datetime(2026, 12, 24, 8, 0, tzinfo=UTC)
        made = me.post("summaries/make")
        assert (made.status_code, made.json()) == (200, {"made": len(SLUGS) + 1, "failed": 0})
        assert set(me.get("summaries")["workspaces"]) == {LIVE, *SLUGS}
        assert me.post("summaries/make", {"day": "2026-12-01"}).status_code == 422
        # An older day has a line for the samples, but none for the desk that was opened today.
        assert set(me.get("summaries/day/2026-12-23")["workspaces"]) == set(SLUGS)


def test_no_project_can_be_added_here(me: Visitor) -> None:
    before = me.get("workspaces")
    answer = me.post("workspaces", {"name": "Mine", "repo": "someone/something"})
    assert (answer.status_code, answer.json()) == (403, {"detail": "demo.no_new_projects"})
    assert me.get("workspaces") == before


def test_a_business_or_folder_that_is_not_there_is_not_found(me: Visitor) -> None:
    slug = SLUGS[0]
    for wrong in ("workspaces/nobody", "workspaces/nobody/agents", "workspaces/nobody/activity"):
        assert me.get(wrong) == {"detail": "workspace.unknown"}, wrong
    assert me.get(path(slug, "folders/nothing/list")) == {"detail": "folders.no_such_folder"}


@pytest.mark.parametrize("change", ["create", "edit", "remove", "schedule", "resume"])
def test_a_samples_chain_can_only_go_on(me: Visitor, change: str) -> None:
    slug = SLUGS[0]
    before = me.get(path(slug, "chains"))
    answer = me.post(path(slug, "chains/options"), {"change": change})  # "resume" names no chain
    assert (answer.status_code, answer.json()) == (403, {"detail": "demo.sample_only"})
    assert me.get(path(slug, "chains")) == before
