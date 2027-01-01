"""What code keeps of a run's calls, and what it excuses: a real outage only (31 Dec 2026). All made up.

Each part is a fault an independent review found in the second version of the check before work.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.api.backend import backend_card
from agentzaaheen.core.api.connector_reads import SUPABASE_READ
from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.net.model import SearchResult
from agentzaaheen.core.net.web_read import Page, read_page
from agentzaaheen.core.policy import ToolCall
from agentzaaheen.core.policy.agent_mcp_tools import AgentMcpTools
from agentzaaheen.core.policy.custom_mcp_calls import McpCallVerdict
from agentzaaheen.core.policy.data_sources import (
    NO_OUTAGE,
    OUTAGES,
    RUN_MARKS,
    PartlyRead,
    RunRecord,
    SourceFacts,
    SourceState,
    call_code,
    call_mark,
)
from agentzaaheen.core.registry.roles import load_roles
from agentzaaheen.core.runner.chain_review import (
    ANSWER_SHAPE,
    EXCEPTION,
    NO_SOURCE_POINT,
    RESTATED_POINT,
    OutsideFacts,
    Review,
    capped,
    reviewed_parts,
)
from agentzaaheen.core.runner.door import ToolAnswer, ToolDoor, ToolRun
from agentzaaheen.core.runner.repeats import repeats
from agentzaaheen.core.runner.tool_loop import CANNOT_READ, messages_for
from agentzaaheen.core.sdk import BackendHealth, Evidence, Finding, SourceErrorCode, ToolSpec, get_logger
from agentzaaheen.core.store import ReviewVerdict
from agentzaaheen.core.store.team_findings import _rests_on
from agentzaaheen.plugins.connectors.supabase import FakeSupabaseApi
from agentzaaheen.plugins.connectors.supabase.connect import CONNECTABLE
from agentzaaheen.plugins.roles import STARTER_ROLES
from tests.unit.test_chain_review import CHAIN, finding
from tests.unit.test_connector_reads import Cards
from tests.unit.test_connector_reads import call as read_with
from tests.unit.test_source_troubles import NO_SEARCH, NOW, USAGE, _reads
from tests.unit.test_supabase import REF, healthy_api
from tools.dashboard_web import READ_SPEC, SEARCH_SPEC, web_runs

READY, NOT_SET_UP = SourceState.READY, SourceState.NOT_SET_UP
FINE = Review(ReviewVerdict.READY, "Fine.", (), OutsideFacts.NONE)
DOWN = call_mark(SUPABASE_READ, "source.unavailable")


def made(*marks: str, body: str = "The backend could not be read.") -> Finding:
    evidence = tuple(Evidence(metric_id=m) for m in ("agent_run:x", *marks))
    return finding(body=body).model_copy(update={"evidence": evidence})


def door(runs: Mapping[str, ToolRun]) -> ToolDoor:
    """A door with only what running a call needs: no gate, no database."""
    made_door = object.__new__(ToolDoor)
    made_door._runs = dict(runs)
    made_door._log = get_logger("test")
    made_door._wrong_calls = 0
    made_door._state = SimpleNamespace(run_id="run-1", after_result=lambda *_a, **_k: made_door._state)  # type: ignore[assignment]
    return made_door


def call(runs: Mapping[str, ToolRun], spec: ToolSpec, args: dict[str, object]) -> ToolAnswer:
    asked = ToolCall(run_id=uuid4(), tool=spec.name, args=args)
    return asyncio.run(door(runs)._run(asked, spec))


async def _found(_words: str) -> Sequence[SearchResult]:
    return ()


# ---- 1: only a real outage is one


async def _no_such_name(_host: str) -> Sequence[str]:
    raise OSError


async def _made_up(url: str) -> Page:
    return await read_page(url, resolver=_no_such_name)


@pytest.mark.parametrize(
    ("spec", "args"),
    [
        (SEARCH_SPEC, {"query": "x"}),  # the argument is q
        (READ_SPEC, {"url": "nonsense"}),
        (READ_SPEC, {"url": "https://127.0.0.1/"}),
        (READ_SPEC, {"url": "https://no-such-place.example/"}),
    ],
)
def test_the_agents_own_bad_call_is_never_an_outage(spec: ToolSpec, args: dict[str, object]) -> None:
    said = call(web_runs(_made_up, _found), spec, args)
    assert (said.allowed, said.failed) == (False, NO_OUTAGE)
    result = made(call_mark(spec.name, NO_OUTAGE))
    assert capped(FINE, 2, [result]).points == (RESTATED_POINT,)
    text = reviewed_parts(CHAIN, [result])[1].text
    assert "- had an outage and did not answer: none" in text
    assert f"a call failed for a reason that is no outage we know of: {spec.name}" in text


@pytest.mark.parametrize("code", [NetErrorCode.TIMEOUT, NetErrorCode.SERVER_ERROR])
def test_a_page_or_a_search_that_does_not_answer_in_time_is_one(code: NetErrorCode) -> None:
    async def down(_what: str) -> Any:
        raise NetError(code, "no answer")

    for spec, args in ((READ_SPEC, {"url": "https://a.example/"}), (SEARCH_SPEC, {"q": "x"})):
        assert call(web_runs(down, down), spec, dict(args)).failed == code.value


@pytest.mark.parametrize("words", ["invalid arguments: 'q' is required", "database is down"])
def test_a_custom_servers_error_is_told_as_a_failed_call_and_excuses_nothing(words: str) -> None:
    class Caller:
        async def call(self, *_a: Any, **_k: Any) -> Any:
            return SimpleNamespace(verdict=McpCallVerdict.DONE, is_error=True, text=words)

    caller: Any = Caller()
    said = asyncio.run(_answer(AgentMcpTools._runner(caller, "shop", "find", uuid4())))
    assert isinstance(said, PartlyRead)
    assert said.code == NO_OUTAGE
    assert call_code("mcp.shop.find", "source.unavailable") == NO_OUTAGE
    record = RunRecord.of([call_mark("mcp.shop.find", NO_OUTAGE)])
    assert not record.all_down
    assert "no outage we know of: a custom server's tool" in record.text()
    assert "shop" not in record.text()


async def _answer(run: ToolRun) -> str:
    return await run({}, None)


def test_a_tool_that_failed_first_and_then_answered_counts_as_answered() -> None:
    record = RunRecord.of(["tool:supabase.read", DOWN])
    assert (record.answered, record.all_down) == ((SUPABASE_READ,), False)
    assert "- answered: supabase.read" in record.text()
    assert "- had an outage and did not answer: none" in record.text()
    assert "a try failed or part of it could not be read: supabase.read (source.unavailable)" in record.text()


def test_the_cap_excuses_only_a_run_whose_every_tool_was_down() -> None:
    assert capped(FINE, 2, [made(DOWN)]) is FINE
    for marks in ((), (call_mark("github.read", NO_OUTAGE),), (DOWN, call_mark("github.read", NO_OUTAGE))):
        assert capped(FINE, 2, [made(*marks)]).points == (RESTATED_POINT,)
    retried = made(DOWN, call_mark(SUPABASE_READ, NO_OUTAGE))  # it was down, whatever else was asked of it
    assert capped(FINE, 2, [retried]) is FINE
    web = made("tool:web.read", call_mark("web.search", "net.timeout"))
    assert capped(FINE, 2, [web]).points == (NO_SOURCE_POINT,)


def test_only_codes_on_the_closed_list_are_read_back_as_an_outage() -> None:
    assert len(OUTAGES) < 15
    odd = ["tool_failed:github.read:gate.bad_args", "tool_failed:a b:net.timeout", "tool_failed:x.read", None]
    assert RunRecord.of(odd) == RunRecord()
    assert RunRecord.of([call_mark("mcp." + "x" * 90, NO_OUTAGE)]).others == ("mcp." + "x" * 76,)
    assert max(len(call_mark("y" * 90, code)) for code in OUTAGES) <= 128


def test_how_a_call_went_backs_nothing_in_the_teams_findings() -> None:
    assert _rests_on([{"metric_id": m} for m in (DOWN, call_mark("web.read", NO_OUTAGE))]) == ((), ())
    assert all(call_mark("a.read", c).startswith(RUN_MARKS) for c in (NO_OUTAGE, "net.timeout"))


# ---- 2 and 3: the rule and the code say the same


def test_an_honest_last_step_with_no_tool_that_can_answer_is_not_lowered() -> None:
    honest = made(body=f"Web search is not set up.\n\n({CANNOT_READ})")
    assert capped(FINE, 2, [honest], unable=NO_SEARCH.unable) is FINE
    assert capped(FINE, 2, [honest]).points == (RESTATED_POINT,)  # only when code knows it


def test_a_result_that_opened_a_page_and_cites_nothing_stays_strict_and_no_text_says_otherwise() -> None:
    opened = made("tool:web.read", body="Web search is not set up.")
    assert capped(FINE, 1, [opened], unable=True).points == (NO_SOURCE_POINT,)
    assert "makes no claim about the outside world" not in ANSWER_SHAPE


def test_both_texts_give_the_same_one_exception() -> None:
    pack = load_roles(STARTER_ROLES).get("board-reviewer")
    assert pack is not None
    rules = " ".join(pack.files["instructions.md"].split())
    assert EXCEPTION in ANSWER_SHAPE
    assert EXCEPTION in rules
    assert ANSWER_SHAPE.count("exception") == rules.count("exception") == 1


def test_agent_and_reviewer_read_the_same_of_opening_pages_without_a_search() -> None:
    line = "public web pages (web.read): opens only an address it is given, as there is no search to find one"
    for facts in (NO_SEARCH, SourceFacts(NO_SEARCH.states, NO_SEARCH.needs, address=True)):
        assert line in facts.for_agent()
        assert line in facts.for_reviewer()
    assert "web.read): can be read" in SourceFacts({"web.search": READY, "web.read": READY}).for_agent()


# ---- 4: what one source does not say apart


def test_a_running_backend_whose_usage_gets_no_answer_is_partly_read_and_a_paused_one_is_not() -> None:
    def answer(**api: object) -> str:
        source = FakeSupabaseApi(healthy_api(**api))
        health = asyncio.run(CONNECTABLE.reader(source, {"ref": REF}, NOW))
        assert isinstance(health, BackendHealth)
        shown = backend_card(health, source_label="Supabase", schedule=timedelta(minutes=5), now=NOW)
        return read_with(asyncio.run(_reads(Cards("eva", shown)).tools_for(UUID(EVA_ID))), SUPABASE_READ)

    unread = answer(**{USAGE: SourceErrorCode.UNAVAILABLE})
    assert isinstance(unread, PartlyRead)
    assert unread.code == "source.unavailable"
    assert not isinstance(answer(), PartlyRead)
    paused = {f"/v1/projects/{REF}": {"status": "INACTIVE"}, USAGE: SourceErrorCode.UNAVAILABLE}
    assert not isinstance(answer(**paused), PartlyRead)
    assert "nor what the result says a tool answered, shows it" in " ".join(ANSWER_SHAPE.split())


EVA_ID = "00000000-0000-4000-8000-0000000000c2"


# ---- 6: an address to open is as good as a search


def test_a_given_address_lets_research_run_without_a_search() -> None:
    given = SourceFacts(NO_SEARCH.states, NO_SEARCH.needs, address=True)
    assert (given.nothing, given.unable) == (False, False)
    assert "Use at least one of the tools" in given.for_agent()
    assert "the task or the brief gives one" in given.for_agent()
    assert "neither the task nor the brief gives one" in NO_SEARCH.for_agent()
    no_page = SourceFacts({"web.search": NOT_SET_UP}, frozenset({"web.search"}), address=True)
    assert no_page.nothing  # nothing to open it with
    money = {"revenue.read": NOT_SET_UP, "web.search": NOT_SET_UP, "web.read": READY}
    assert SourceFacts(money, frozenset({"revenue.read"}), address=True).nothing  # an address is no revenue
    assert "call none of them" not in messages_for({}, (), "Read it.", sources=given)[0]["content"]


# ---- 7: a tool whose source is down today is news


def test_the_same_words_are_news_on_the_day_the_source_was_down_and_old_the_day_after() -> None:
    words = "The backend is healthy and its services answer as they should, with nothing for the owner to do."

    def said(*marks: str) -> Finding:
        return made(*marks, body=words).model_copy(update={"title": "Backend is healthy"})

    def before(*marks: str) -> list[Any]:
        return [SimpleNamespace(started_at=NOW, findings=(said(*marks),))]

    later = NOW + timedelta(days=1)
    read = "tool:supabase.read"
    assert repeats(said(read), later, before(read))
    assert not repeats(said(DOWN), later, before(read))
    assert repeats(said(DOWN), later, before(DOWN))  # a repeated outage is said once
