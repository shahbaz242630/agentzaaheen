"""A task the Board sent back is the agent's own: it is never declined, nor is a tool said to be missing.

31 Dec 2026, with the real local model: 4 of 5 first answers to a result sent back were "declined: I have no
access to the repository", while the code tool was ready. All made up.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest

from agentzaaheen.core.policy.board import SYSTEM_SEAT
from agentzaaheen.core.policy.data_sources import OWN_TOOLS, SourceFacts, SourceState
from agentzaaheen.core.runner.agent import AgentResult
from agentzaaheen.core.runner.door import ToolAnswer
from agentzaaheen.core.runner.shape import AgentFailedError, CheckedModel, NeedsALookError
from agentzaaheen.core.runner.tool_loop import (
    CHOOSE_TOPIC,
    DECLINED_AGAIN,
    MAX_CALLS,
    Handed,
    SentBack,
    StepShape,
    ToolLoopWork,
    claims_no_access,
    messages_for,
)
from tests.unit.test_agent_quality import _spec
from tests.unit.test_dashboard_reread import lines
from tests.unit.test_source_prices import Door, Scripted
from tools.dashboard import agent_tools

READY, MISSING = SourceState.READY, SourceState.NOT_SET_UP
CODE = SourceFacts({"github.read": READY, "supabase.read": MISSING}, frozenset({"github.read"}))
NOTHING = SourceFacts({"github.read": MISSING}, frozenset({"github.read"}))
BACK = Handed("", customer_side=False, sent_back=SentBack("All fine.", ("Name the file.",)), step=False)

NO_ACCESS = "```answer\ndeclined: I have no access to the repository; the owner must set up github.read.\n```"
NOT_MINE = "```answer\ndeclined: Writing emails is not my job; the content writer should do it.\n```"
CALL = "```tool\nname: github.read\nargs: {}\n```"
DONE = "```answer\ntitle: One fault\nsources: none\nThe file a.py has no test (GitHub).\n```"


class CodeDoor(Door):
    """A run with the code tool only."""

    tools = (_spec("github.read"),)

    async def use(self, tool: str, args: Mapping[str, object], *, target: object = None) -> ToolAnswer:
        return ToolAnswer(allowed=True, text="a.py has no test")


def run(
    replies: Sequence[str],
    *,
    handed: Handed | None = None,
    scheduled: bool = False,
    facts: SourceFacts | None = CODE,
    brief: str = "",
) -> tuple[AgentResult, Scripted]:
    model = Scripted(replies)
    ticket = SimpleNamespace(
        model=CheckedModel(model, role="code-reviewer", run_id="r"), door=CodeDoor(), pack={}, board=(),
        seat=SYSTEM_SEAT, lessons=(), past=(), facts=None, started_at=datetime(2026, 12, 31, tzinfo=UTC),
        run_id=UUID(int=1),
    )  # fmt: skip
    work = ToolLoopWork(
        "code-reviewer", "Review it.", handed=handed, only_new=scheduled, sources=facts, brief=brief
    )
    return asyncio.run(work.run(ticket)), model  # type: ignore[arg-type]


def system(facts: SourceFacts | None = CODE, handed: Handed | None = BACK) -> str:
    return messages_for({}, [_spec("github.read")], "Review it.", handed=handed, sources=facts)[0]["content"]


# ---- a result sent back


def test_a_sent_back_run_is_told_it_is_its_own_job_and_not_how_to_decline() -> None:
    said = system()
    assert "It is your own job and you did it before, so never decline it" in said
    assert "Start by calling a tool that can answer" in said
    assert "declined: <why" not in said
    assert "declined: <why" in system(handed=None)


def test_a_sent_back_run_with_nothing_to_read_is_not_told_to_call_a_tool() -> None:
    said = system(NOTHING)
    assert "never decline it" in said
    assert "Start by calling a tool" not in said


def test_a_sent_back_run_that_declines_is_told_once_which_tools_can_be_read_and_goes_on() -> None:
    result, model = run([NO_ACCESS, CALL, DONE], handed=BACK)
    assert not result.declined
    assert result.findings[0].title == "One fault"
    told = model.told[1]
    assert "github.read" in told
    assert "supabase.read" not in told  # not set up here
    assert "no set-up" in told


@pytest.mark.parametrize("facts", [CODE, NOTHING, None])
@pytest.mark.parametrize("reason", [NO_ACCESS, NOT_MINE])
def test_a_sent_back_run_that_declines_twice_failed_and_did_not_decline(
    reason: str, facts: SourceFacts | None
) -> None:
    with pytest.raises(AgentFailedError) as failed:
        run([reason, reason], handed=BACK, facts=facts)
    assert failed.value.code == DECLINED_AGAIN


def test_it_is_refused_also_when_no_call_is_left() -> None:
    result, model = run([*[CALL] * MAX_CALLS, NO_ACCESS, DONE], handed=BACK)
    assert not result.declined
    assert "no more tool calls" in model.told[-1]


def test_an_answer_it_gave_before_declining_is_kept() -> None:
    result, _ = run([DONE, NO_ACCESS, NO_ACCESS], handed=BACK)  # sent back once for reading nothing
    assert (result.declined, result.findings[0].title) == (False, "One fault")


def test_a_decline_is_never_what_is_kept_when_the_later_tries_are_refused() -> None:
    with pytest.raises(NeedsALookError):
        run([NO_ACCESS, "x", "x", "x"], handed=BACK)


# ---- a first round


def test_a_scheduled_run_that_says_a_ready_tool_is_missing_is_told_once() -> None:
    result, model = run([NO_ACCESS, CALL, DONE], scheduled=True)
    assert not result.declined
    assert "github.read" in model.told[1]
    assert model.told[1] != CHOOSE_TOPIC


def test_a_scheduled_run_may_still_decline_what_is_not_its_job() -> None:
    result, model = run([NOT_MINE, NOT_MINE], scheduled=True)
    assert result.declined
    assert model.told[1] == CHOOSE_TOPIC


def test_a_tool_that_code_knows_is_missing_is_no_false_claim() -> None:
    result, model = run([NO_ACCESS, NO_ACCESS], scheduled=True, facts=NOTHING)
    assert result.declined
    assert model.told[1] == CHOOSE_TOPIC


def test_a_persons_own_task_is_declined_at_once_as_before() -> None:
    for reason in (NO_ACCESS, NOT_MINE):
        result, model = run([reason])
        assert result.declined
        assert len(model.told) == 1


@pytest.mark.parametrize(
    ("said", "claims"),
    [
        ("I have no access to the repository.", True),
        ("I need the github.read tool to be configured.", True),
        ("The github.read tool is not available.", True),
        ("GitHub isn\u2019t connected.", True),
        ("I cannot access the code.", True),
        ("No project name was given, so please connect it.", False),
        ("Writing emails is not my job; the content writer should do it.", False),
    ],
)
def test_what_counts_as_saying_that_access_is_missing(said: str, claims: bool) -> None:
    assert claims_no_access(said, ("github.read",)) is claims


# ---- the facts


def test_the_agent_reads_that_a_ready_tool_needs_nothing_and_the_reviewer_does_not() -> None:
    ready = "(github.read): can be read."
    more = "It already reads this project's own source: it needs no set-up and no name from you."
    said = CODE.for_agent()
    assert f"{ready} {more}" in said
    assert said.count(more) == 1  # never of the one that is not set up
    assert more not in CODE.for_reviewer()
    web = SourceFacts({"web.search": READY, "web.read": READY}).for_agent()
    assert more not in web  # the web is not the project's own
    assert web.count("It needs no set-up.") == 2


# ---- the log


@pytest.mark.parametrize(
    ("asked", "shown"),
    [
        ("name: supabase.read", "supabase.read"),
        ("name: Farida Example", "unknown name of 14 characters"),
        ("name: mcp.example.search", "unknown name of 18 characters"),
        ("I look at the code first.", "no name"),
    ],
)
def test_the_log_says_which_tool_was_asked_for_and_never_a_strangers_word(
    capsys: pytest.CaptureFixture[str], asked: str, shown: str
) -> None:
    shape = StepShape({"github.read": _spec("github.read")}, "", calls_left=3)
    model = CheckedModel(Scripted([f"```tool\n{asked}\nargs: {{}}\n```"] * 3), role="r", run_id="r")
    with pytest.raises(NeedsALookError):
        asyncio.run(model.answer([{"role": "user", "content": "Go."}], shape, max_tokens=9, temperature=0))
    said = lines(capsys, "agent_asked_unknown_tool")
    assert [line["tool"] for line in said] == [shown] * 3


def test_every_tool_of_ours_is_known_by_name() -> None:
    assert set(agent_tools(search=True)) <= OWN_TOOLS
