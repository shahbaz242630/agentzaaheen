"""A summary of the team's findings: nothing unproven as fact, the finder on each line, no loose names."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest

from agentzaaheen.core.api.findings_reads import findings_text
from agentzaaheen.core.policy.board import SYSTEM_SEAT
from agentzaaheen.core.runner.agent import AgentResult
from agentzaaheen.core.runner.door import ToolAnswer
from agentzaaheen.core.runner.passed_on import as_team, ask, faults, notes, shown_findings, tidy
from agentzaaheen.core.runner.shape import CheckedModel
from agentzaaheen.core.runner.tool_loop import ToolLoopWork
from agentzaaheen.core.sdk.own_notes import NOTES_HEAD
from agentzaaheen.core.store import TeamFinding
from tests.unit.test_agent_quality import _spec
from tests.unit.test_source_prices import Door, Scripted

READ = "findings.read"
NOW = datetime(2027, 1, 2, 9, 0, tzinfo=UTC)
PAGE = ("https://www.keepsafelane.com/pricing",)
UP = "All monitored services are operational."
DISK = "The database disk is 12% full, the same all week"


def finding(
    role: str | None, title: str, body: str, *tools: str, severity: str = "P3", links: tuple[str, ...] = ()
) -> TeamFinding:
    return TeamFinding(
        created_at=NOW - timedelta(hours=3), role=role, kind="info", severity=severity, status="open",
        title=title, body=body, tools=tools, links=links,
    )  # fmt: skip


MONITOR = finding("monitoring", "Monitoring summary", UP)
COST = finding("cost-watcher", "Database disk is 12% full", f"{DISK}.", "supabase.read")
REVIEW = finding(
    "code-reviewer", "Review of pull request 41",
    "It writes the sign-in token to the log. Fix before merging.", "github.read",
)  # fmt: skip
NEWS = finding(
    "research-competitors", "Keepsafe Lane has a family plan", "Keepsafe Lane added a family plan.",
    "web.search", "web.read", links=PAGE,
)  # fmt: skip
TEAM = (MONITOR, COST, REVIEW, NEWS)


def shown(*team: TeamFinding) -> dict[str, str]:
    said = findings_text(list(team or TEAM), since=NOW - timedelta(days=1), days=1, role=None)
    return {READ: f'<untrusted source="{READ}">\n{said}\n</untrusted>'}


def wrong(body: str, *team: TeamFinding, title: str = "Daily summary") -> tuple[list[str], list[str]]:
    found = faults([(title, body)], [READ], shown(*team))
    return [p.text for p in found.unproven], [p.text for p in found.unnamed]


def test_the_findings_are_read_as_the_tool_writes_them() -> None:
    found = shown_findings(shown()[READ])
    assert [(f.role, f.day, f.severity, f.proven, f.outside) for f in found] == [
        ("monitoring", "2027-01-02", "P3", False, False),
        ("cost-watcher", "2027-01-02", "P3", True, False),
        ("code-reviewer", "2027-01-02", "P3", True, False),
        ("research-competitors", "2027-01-02", "P3", True, True),
    ]
    assert shown_findings("Nothing was found.") == ()


@pytest.mark.parametrize(
    "body",
    [
        UP,
        f"Working:\n- {UP}\n\nUnconfirmed:\n- Monitoring status is unconfirmed, its run read nothing.",
        "Working: all services are up.",
        "**Working:**\n- Services operational",
        "- Monitoring: all monitored services are healthy.",
        f"Unconfirmed: the Monday report.\n\n{UP}",
        f"{UP} {DISK} (cost-watcher). Sales are quiet. The monitoring summary is unconfirmed.",
    ],
)
def test_an_unproven_finding_told_as_fact_is_seen(body: str) -> None:
    assert len(wrong(body)[0]) == 1


@pytest.mark.parametrize(
    "body",
    [
        f"Unconfirmed:\n- Monitoring: {UP}",
        "Unconfirmed: monitoring says all monitored services are operational.",
        "Monitoring says that all services are operational, but its run read nothing.",
        f"Monitoring wrote: {UP} This is not confirmed.",
        "It isn't verified that all services are operational (monitoring).",
        "Whether all monitored services are operational is not known (monitoring).",
        "Ask monitoring to check that all services are operational.",
        "Are all monitored services operational?",
        "Decisions:\n- Have monitoring show that all services are operational.",
        "All monitored services are operational (facts, 2027-01-02).",
        "The support service answered 3 questions.",
        "Services we pay for are listed below.",
        "Nothing was reported broken.",
    ],
)
def test_ordinary_lines_are_not_taken_for_an_unproven_finding(body: str) -> None:
    assert wrong(body)[0] == []


def test_the_title_counts_too() -> None:
    assert wrong("Quiet day.", title="All services operational")[0] == ["All services operational"]
    assert wrong("Quiet day.", title="All services operational, unconfirmed")[0] == []


def test_a_proven_finding_that_says_the_same_makes_it_a_fact() -> None:
    proven = finding("monitoring", "Monitoring summary", UP, "uptime.read")
    assert wrong(f"{UP} (monitoring)", MONITOR, proven) == ([], [])


def test_a_summary_of_findings_is_neither_proof_nor_finder() -> None:
    own = finding("head-of-operations", "Daily summary", UP, READ)
    assert wrong(UP, own, MONITOR)[0] == [UP]
    assert wrong(UP, own) == ([], [])


def test_a_declined_task_is_known_from_the_finding_itself() -> None:
    gave_up = finding("content-writer", "Declined: no topic was given", "No topic was given for the article.")
    assert wrong("The content writer declined: no topic was given for the article.", gave_up) == ([], [])


@pytest.mark.parametrize(
    "line",
    [
        f"- {DISK}.",
        f"- {DISK} (Supabase).",
        "Broken: pull request 41 writes the sign-in token to the log.",
        "Keepsafe Lane now offers a family plan.",
    ],
)
def test_a_line_without_its_finder_is_seen(line: str) -> None:
    assert len(wrong(line)[1]) == 1


@pytest.mark.parametrize(
    "body",
    [
        f"- {DISK} (cost-watcher, 2027-01-02).",
        f"- {DISK}. (cost-watcher, 2027-01-02)",
        f"The Cost Watcher says: {DISK}.",
        f"Cost watcher:\n- {DISK}.",
        "Keepsafe Lane added a family plan (Research & Competitors).",
        "The research agent saw that Keepsafe Lane added a family plan.",
        "Decisions:\n- Have the sign-in token taken out of the log in pull request 41.",
        "Fix pull request 41 before merging: it writes the sign-in token to the log.",
        "Should we merge pull request 41 with the token in the log?",
        f"{DISK} (facts, 2027-01-02).",
        "Nothing needs a decision today.",
        "Disk.",
    ],
)
def test_a_line_that_names_its_finder_or_passes_on_nothing_is_fine(body: str) -> None:
    assert wrong(body)[1] == []


def test_a_finding_of_no_agent_has_no_finder_to_name() -> None:
    nobody = finding(None, "Certificate ends", "The certificate of the website ends in 5 days.", "certs.read")
    assert wrong("The certificate of the website ends in 5 days.", nobody) == ([], [])
    bare = finding(None, "Certificate ends", "The certificate of the website ends in 5 days.")
    found = faults([("T", "The certificate of the website ends in 5 days.")], [READ], shown(bare))
    assert "(from a finding of 2027-01-02)" in ask(found)
    assert "no role" not in ask(found)


def test_a_run_with_a_data_tool_of_its_own_is_left_alone() -> None:
    assert ask(faults([("T", UP)], [READ, "uptime.read"], shown())) == ""
    assert ask(faults([("T", UP)], [READ, "folder.search"], shown())) != ""
    assert ask(faults([("T", UP)], [], {})) == ""


def test_both_faults_are_one_question_with_the_exact_lines() -> None:
    body = (
        f"Working:\n- {UP}\n- {DISK} (Supabase).\n- Keepsafe Lane added a family plan.\n\n"
        "Broken:\n- Security: pull request 41 writes the sign-in token to the log."
    )
    found = faults([("Daily summary", body)], [READ], shown())
    assert ask(found) == (
        "Your answer tells as fact what rests on nothing, because the run behind it read nothing: "
        '"All monitored services are operational." (from the monitoring finding of 2027-01-02). Take '
        'it out of there. Say it once, under "Unconfirmed": what was reported, and that the run '
        "behind it read nothing, and end it with the agent and the day, like (monitoring, "
        "2027-01-02). Say who found each thing you pass on: the agent and the day, in brackets at the "
        'end of its line, not the tool it used. So: "The database disk is 12% full, the same all week '
        '(Supabase)." ends with (cost-watcher, 2027-01-02); "Keepsafe Lane added a family plan." ends '
        'with (research-competitors, 2027-01-02); "Security: pull request 41 writes the sign-in token '
        'to the log." ends with (code-reviewer, 2027-01-02, rated P3 there). Do the same for every '
        'other line that passes on a finding. If "Keepsafe Lane added a family plan." is about '
        'another company, it is not our work: put it under "News". Then give the whole answer again '
        "with everything else kept, and no list of tools or agents in it."
    )
    assert notes(found) == (
        'Unconfirmed, because the run behind it read nothing: "All monitored services are operational." '
        "(the monitoring finding of 2027-01-02).",
    )
    assert notes(faults([("T", f"{DISK}.")], [READ], shown())) == ()


def test_a_finder_in_brackets_is_the_team_for_the_number_check() -> None:
    assert as_team(f"{DISK}. (cost-watcher, 2027-01-02)", shown()) == f"{DISK} (the team)"
    assert as_team("It is 12% (cost-watcher).", {}) == "It is 12% (cost-watcher)."


TEXT = f"Working:\n- {DISK} (cost-watcher).\n\nDecisions:\n- Have the log fixed first."


@pytest.mark.parametrize(
    "body",
    [
        f"- \n- github.read\n- supabase.read\n\n{TEXT}",
        f"- {READ} (2027-01-02 04:27)\n- {READ} (2027-01-02 03:27)\n\n{TEXT}",
        f"{TEXT}\n\nSources:\n\n{READ} (2027-01-02 03:27)\n\n{READ}",
        f"{TEXT}\n\nSources: {READ}, github.read",
        f"{TEXT}\n\nresearch-competitors\n\ncode-reviewer\n\ncost-watcher",
        f"{TEXT}\n-",
    ],
)
def test_what_claims_nothing_is_taken_out(body: str) -> None:
    assert tidy("Daily summary", body, shown()) == TEXT


@pytest.mark.parametrize(
    "body",
    [
        TEXT,
        f"Not connected:\n- github.read\n- supabase.read\n\n{TEXT}",
        f"{TEXT}\n\nThese agents wrote nothing today.\n\ncode-reviewer\n\ncost-watcher",
        f"{TEXT}\n\nCould not be read:\n\ngithub.read",
        f"{TEXT}\n- cost-watcher",
        f"{TEXT}\n\nSources:\n- cost-watcher\n- code-reviewer",
        f"{TEXT}\n\nSources: cost-watcher",
        f"{TEXT}\n\nSources of income are unchanged.",
        f"{TEXT}\n\nSources:\n- The contract of 2026",
        f"monitoring\n- {UP}\n\n{TEXT}",
        f"Quiet.\n\ngithub.read\n\n{TEXT}",
        "github.read",
        "github.read\nsupabase.read\n\nBoth were down this morning.",
        "Two need your attention today.\n\n- code-reviewer\n- cost-watcher",
        "- ",
        # A web address, a file or a custom server's tool only looks like a tool of ours.
        "Two sites did not answer this morning.\n\n- app.teapot.com\n- docs.teapot.com",
        "The review found a password in the code.\n\nconfig.py, settings.py",
        "- app.teapot.com\n- docs.teapot.com\n\nBoth were slow.",
        f"{TEXT}\n\nSources: keepsafelane.com, teapot.com",
        f"{TEXT}\n\nSources:\n- keepsafelane.com\n- {READ}",
        f"{TEXT}\n\nSources: mcp.shop.orders",
        # Real names that a sentence before them may speak of.
        "Two did not answer this morning.\n\n- uptime.read\n- certs.read",
        "Silent since Monday.\n\ncode-reviewer",
        "Silent since Monday.\n\ncode-reviewer\n\ncost-watcher",
        "Silent since Monday.\n\nanalytics\n\nmonitoring",
        f"- The API was down for 5 minutes.\n  Source: uptime.read\n\n{TEXT}",
        "- The API was down for 5 minutes.\nSource: uptime.read",
        f"{TEXT}\n\nSources: github.read (2026-12-30)",
        f"1.\n{TEXT}",
        "How many signed up today:\n\n12.",
    ],
)
def test_names_that_may_mean_something_stay(body: str) -> None:
    assert tidy("Daily summary", body, shown()) == body


def test_names_under_a_title_that_gives_them_a_meaning_stay() -> None:
    body = "- github.read\n- supabase.read\n\nAsk the owner."
    assert tidy("Two tools are down", body, shown()) == body
    assert tidy("Not checked today", body, shown()) == body
    assert tidy("Did not answer: 2 January", body, shown()) == body
    assert tidy("Daily Summary - January 02, 2027", body, shown()) == "Ask the owner."
    assert tidy("Daily summary", body, {}) == body  # it read no findings: another kind of answer
    assert tidy("Daily summary", body, shown()) == "Ask the owner."


@pytest.mark.parametrize(
    "piece",
    ["- \n", "a. ", "operational ", "sources:\n\n", "github.read\n\n", "(", "\n", " ", "*", "x: ", "not ",
     "services operational. ", "2027-01-02 ", "(monitoring ", "without ", "Keepsafe Lane family plan. "],
)  # fmt: skip
def test_hostile_text_is_read_fast(piece: str) -> None:
    body = (piece * 20_000)[:20_000]
    began = time.perf_counter()
    found = faults([("T", tidy("T", body, shown()))], [READ], shown())
    ask(found), notes(found), as_team(body, shown())
    assert time.perf_counter() - began < 0.3


CALL = f"```tool\nname: {READ}\nargs: {{}}\n```"


def answer(body: str) -> str:
    return f"```answer\ntitle: Daily summary\nsources: none\n{body}\n```"


class Talking(Scripted):
    """It keeps each whole talk too."""

    def __init__(self, replies: Sequence[str]) -> None:
        super().__init__(replies)
        self.talks: list[list[str]] = []

    async def chat(
        self, messages: Sequence[Mapping[str, str]], *, max_tokens: int, temperature: float
    ) -> str:
        self.talks.append([m["content"] for m in messages])
        return await super().chat(messages, max_tokens=max_tokens, temperature=temperature)


class TeamDoor(Door):
    """A run with the team's findings only."""

    tools = (_spec(READ),)

    async def use(self, tool: str, args: Mapping[str, object], *, target: object = None) -> ToolAnswer:
        return ToolAnswer(allowed=True, text=shown()[READ])


def run(replies: Sequence[str]) -> tuple[AgentResult, Talking]:
    model = Talking(replies)
    ticket = SimpleNamespace(
        model=CheckedModel(model, role="head-of-operations", run_id="r"), door=TeamDoor(), pack={}, board=(),
        seat=SYSTEM_SEAT, lessons=(), past=(), facts=None, started_at=NOW, run_id=UUID(int=1),
    )  # fmt: skip
    work = ToolLoopWork("head-of-operations", "Write the daily summary.", only_new=True)
    return asyncio.run(work.run(ticket)), model  # type: ignore[arg-type]


FIXED = (
    f"Working:\n- {DISK} (cost-watcher, 2027-01-02).\n\n"
    "Unconfirmed:\n- All services are operational, but its run read nothing (monitoring, 2027-01-02)."
)


def test_the_run_is_asked_once_and_its_better_answer_is_kept() -> None:
    result, model = run([CALL, answer(f"- \n\nWorking:\n- {UP}\n- {DISK}."), answer(FIXED)])
    assert "Your answer tells as fact" in model.talks[-1][-1]
    assert "- \n" not in model.talks[-1][-2]  # it is shown its answer without the junk
    assert result.findings[0].body.startswith(FIXED)
    assert "Unconfirmed, because" not in result.findings[0].body


def test_one_that_stays_is_noted_and_never_asked_again() -> None:
    result, model = run([CALL, answer(UP), answer(UP)])
    assert len(model.talks) == 3
    assert "(Unconfirmed, because the run behind it read nothing:" in result.findings[0].body


def test_a_second_finding_is_tidied_and_noted_too() -> None:
    two = f"{DISK} (cost-watcher).\n---\ntitle: Services\nsources: none\n- \n{UP}"
    result, _ = run([CALL, answer(two), answer(two)])
    assert len(result.findings) == 2
    assert result.findings[1].body.startswith(f"{UP}\n\n{NOTES_HEAD}\n(Unconfirmed, because")
    assert "Unconfirmed, because" not in result.findings[0].body


def test_giving_up_after_the_question_keeps_the_first_answer_with_its_note() -> None:
    result, _ = run([CALL, answer(UP), "```answer\ndeclined: I can not do this.\n```"])
    assert not result.declined
    assert "Unconfirmed, because" in result.findings[0].body
