"""What an agent's data tools can answer in its project, worked out by code (31 Dec 2026). All made up."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agentzaaheen.core.api import email_reads as email_module
from agentzaaheen.core.api.backend import backend_card, failed_backend_card
from agentzaaheen.core.api.connector_reads import CONNECTOR_TOOLS, GITHUB_READ, SUPABASE_READ, ConnectorReads
from agentzaaheen.core.api.email_reads import EMAIL_READ, EMAIL_TOOLS, EmailReads
from agentzaaheen.core.api.folder_passages import FOLDER_SEARCH, FolderPassages
from agentzaaheen.core.api.payment_reads import PaymentReads
from agentzaaheen.core.api.views import Card
from agentzaaheen.core.llm_gateway import PromptPart
from agentzaaheen.core.policy import RunTools
from agentzaaheen.core.policy.data_sources import NOT_CONNECTED, SourceFacts, SourceState, absent
from agentzaaheen.core.registry.roles import load_roles, needs_of
from agentzaaheen.core.runner import Runner, WorkspaceTools
from agentzaaheen.core.runner.board_fix import OwnVersion
from agentzaaheen.core.runner.chain_review import ANSWER_SHAPE, reviewed_parts
from agentzaaheen.core.runner.tool_loop import messages_for
from agentzaaheen.core.runner.work_posts import not_connected_text
from agentzaaheen.core.sdk import BackendHealth, ProjectState, explain
from agentzaaheen.core.sdk.revenue import REVENUE_READ
from agentzaaheen.core.store import StoreError, StoreErrorCode, WorkspaceRow
from agentzaaheen.plugins.roles import STARTER_ROLES
from tests.unit.test_api_email_reads import SHOP, TENANT, _Db, _Rows, stored
from tests.unit.test_chain_review import CHAIN, finding
from tests.unit.test_connector_reads import EVA, WORKSPACE, Cards, github_card
from tests.unit.test_payment_reads import broken, card, stand, unread_card
from tools import dashboard
from tools.dashboard_ask import LaptopAsk

READY, PARTLY, UNREADABLE = SourceState.READY, SourceState.PARTLY, SourceState.UNREADABLE
UNCHECKED, NOT_SET_UP, NOT_HERE = SourceState.UNCHECKED, SourceState.NOT_SET_UP, SourceState.NOT_HERE
NOW = datetime(2026, 1, 21, 6, 0, tzinfo=UTC)
Statuses = Callable[[WorkspaceRow], Awaitable[Mapping[str, str]]]


def paused_backend() -> Card:
    """A backend that was read well and is paused: every number unknown on a fresh card."""
    health = BackendHealth(
        source="supabase", project_ref="demobackend", state=ProjectState.PAUSED, services=(), fetched_at=NOW
    )
    return backend_card(health, source_label="Supabase", schedule=timedelta(hours=1), now=NOW)


def gathered(*sources: WorkspaceTools) -> RunTools:
    """Several sources' tools for one project, as the dashboard puts them together."""

    async def go() -> RunTools:
        return await dashboard._workspace_tools(*sources)(EVA)

    return asyncio.run(go())


def stands(*cards: Card, statuses: Statuses | None = None) -> dict[str, SourceState]:
    """What the connector and payment tools say of themselves in a project with these cards."""
    portfolio: Any = Cards("eva", *cards)

    def mine(wid: UUID) -> WorkspaceRow | None:
        return WORKSPACE if wid == EVA else None

    connectors = ConnectorReads(lambda: portfolio, mine, statuses=statuses)
    payments = PaymentReads(lambda: portfolio, mine, statuses=statuses)
    found = gathered(connectors.tools_for, payments.tools_for)
    assert not found.unsure
    return {name: found.stands[name] for name in (GITHUB_READ, REVENUE_READ, SUPABASE_READ)}


def three(github: SourceState, revenue: SourceState, supabase: SourceState) -> dict[str, SourceState]:
    return {GITHUB_READ: github, REVENUE_READ: revenue, SUPABASE_READ: supabase}


# ---- how each source stands


def test_everything_connected_is_ready() -> None:
    backend = card("supabase", title="Backend")
    assert stands(github_card(), card("stripe"), backend, statuses=stand({})) == three(READY, READY, READY)


def test_nothing_connected_is_not_set_up_also_with_sample_and_offered_cards() -> None:
    nothing = three(NOT_SET_UP, NOT_SET_UP, NOT_SET_UP)
    assert stands(statuses=stand({})) == nothing
    assert stands(statuses=stand({"stripe": "disconnected", "github": "removed"})) == nothing
    assert stands(github_card(sample=True), card("paddle", connected=False), statuses=stand({})) == nothing


def test_connected_but_failing_paused_stopped_or_never_read_is_never_not_set_up() -> None:
    failing = stands(github_card(fresh=False), unread_card("stripe"), paused_backend())
    assert failing == three(UNREADABLE, UNREADABLE, SourceState.PAUSED)
    failed = failed_backend_card("source.auth", source_label="Supabase")
    assert stands(failed, statuses=stand({}))[SUPABASE_READ] is UNREADABLE
    for status in ("live", "failing", "refused_now_writes"):  # no card yet: only the connection says so
        named = stand({"github": status, "paddle": status, "supabase": status})
        assert stands(statuses=named) == three(UNREADABLE, UNREADABLE, UNREADABLE), status


def test_connections_that_cannot_be_looked_at_are_unknown() -> None:
    assert stands(statuses=broken) == three(UNCHECKED, UNCHECKED, UNCHECKED)
    assert stands(github_card(), statuses=broken)[GITHUB_READ] is READY


def test_one_of_two_payment_services_failing_is_read_in_part() -> None:
    assert stands(card("paddle"), unread_card("stripe"), statuses=stand({}))[REVENUE_READ] is PARTLY


def test_a_source_that_breaks_makes_the_others_unsure_never_not_set_up() -> None:
    async def breaks(_workspace: UUID) -> RunTools:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    async def works(_workspace: UUID) -> RunTools:
        return RunTools(stands={GITHUB_READ: READY})

    found = gathered(breaks, works)
    assert (found.unsure, found.stands) == (True, {GITHUB_READ: READY})


@pytest.mark.parametrize(
    ("statuses", "kept", "expected"),
    [
        ({"gmail": "live"}, False, READY),
        ({"outlook": "failing"}, True, UNREADABLE),
        ({"github": "live"}, False, NOT_SET_UP),
        ({"gmail": "disconnected"}, True, SourceState.KEPT),  # its stored emails are still here to read
        ({"gmail": "live", "outlook": "failing"}, True, PARTLY),
        ({"gmail": "refused_now_writes", "outlook": "live"}, False, PARTLY),
        ({"gmail": "live", "outlook": "disconnected"}, True, READY),  # the owner took that one away
        ({"gmail": "failing", "outlook": "refused_now_writes"}, True, UNREADABLE),
        (None, False, UNCHECKED),
        (None, True, READY),
    ],
)
def test_a_mailbox_stands_by_its_connection_and_its_stored_emails(
    monkeypatch: pytest.MonkeyPatch, statuses: dict[str, str] | None, kept: bool, expected: SourceState
) -> None:
    monkeypatch.setattr(email_module, "EmailTriageRows", _Rows)
    monkeypatch.setattr(_Rows, "found", [stored()] if kept else [])
    monkeypatch.setattr(_Rows, "fails", False)

    async def database() -> Any:
        return _Db()

    async def said(_workspace: WorkspaceRow) -> Mapping[str, str]:
        return statuses or {}

    reads = EmailReads(database, TENANT, lambda _w: SHOP, statuses=None if statuses is None else said)
    assert asyncio.run(reads.tools_for(SHOP.workspace_id)).stands == {EMAIL_READ: expected}


def test_a_mailbox_whose_connection_cannot_be_read_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(email_module, "EmailTriageRows", _Rows)
    monkeypatch.setattr(_Rows, "found", [])
    monkeypatch.setattr(_Rows, "fails", False)

    async def database() -> Any:
        return _Db()

    reads = EmailReads(database, TENANT, lambda _w: SHOP, statuses=broken)
    assert asyncio.run(reads.tools_for(SHOP.workspace_id)).stands == {EMAIL_READ: UNCHECKED}


class _Folder:
    def __init__(self, setting: str) -> None:
        self.setting = setting


@pytest.mark.parametrize(
    ("settings", "expected"),
    [((), NOT_SET_UP), (("local_only", "off"), NOT_SET_UP), (("local_only", "our_server"), UNREADABLE)],
)
def test_a_folder_that_may_not_be_searched_now_is_not_a_missing_one(
    tmp_path: Any, settings: tuple[str, ...], expected: SourceState
) -> None:
    class Control:
        async def folders(self, _workspace: WorkspaceRow) -> list[Any]:
            return [_Folder(s) for s in settings]

    async def control() -> Any:
        return Control()

    async def closed() -> None:  # customer data may not go to the model's host now
        return None

    passages = FolderPassages(
        control, home=tmp_path, env={}, clock=lambda: NOW, workspace_of=lambda _w: WORKSPACE,
        private_host=closed,
    )  # fmt: skip
    found = asyncio.run(passages.tools_for(EVA))
    assert (found.runs, found.stands) == ({}, {FOLDER_SEARCH: expected})


# ---- which of them a job rests on


def test_the_card_names_what_its_job_needs_and_only_from_its_own_tools() -> None:
    row = "| **Tools** | revenue.read, `github.read` |\n| **Needs one of** | {} |\n"
    assert needs_of(row.format("`revenue.read`, supabase.read, a payment service")) == {REVENUE_READ}
    assert needs_of(row.format("None")) == frozenset()
    assert needs_of("| **Tools** | revenue.read |") == frozenset()


def test_the_starter_cards_say_what_each_job_needs() -> None:
    needs = {p.id: needs_of(p.files["ROLE.md"]) for p in load_roles(STARTER_ROLES).packs}
    assert {role: set(n) for role, n in needs.items() if n} == {
        "analytics": {REVENUE_READ, SUPABASE_READ, GITHUB_READ},
        "code-reviewer": {GITHUB_READ},
        "cost-watcher": {SUPABASE_READ, FOLDER_SEARCH},
        "developer": {GITHUB_READ},
        "research-competitors": {"web.search"},
        "revenue-tracker": {REVENUE_READ},
        "support-triage": {EMAIL_READ},
    }


@pytest.mark.parametrize(
    ("state", "nothing"),
    [(READY, False), (PARTLY, False), (UNREADABLE, False), (UNCHECKED, False), (NOT_SET_UP, True),
     (NOT_HERE, True)],
)  # fmt: skip
def test_only_a_known_gap_leaves_nothing_to_work_on(state: SourceState, nothing: bool) -> None:
    states = {REVENUE_READ: state, SUPABASE_READ: NOT_SET_UP, "findings.read": READY}
    needs = frozenset({REVENUE_READ, SUPABASE_READ})
    assert SourceFacts(states, needs).nothing is nothing
    assert not SourceFacts(states).nothing  # a card that names nothing always runs
    assert not SourceFacts(states, needs, custom=True).nothing  # its own custom tool may hold the numbers
    assert not SourceFacts({}, needs).nothing  # not worked out is not missing


def test_what_to_connect_is_said_in_plain_words_and_kept_in_the_code() -> None:
    one = SourceFacts({REVENUE_READ: NOT_SET_UP}, frozenset({REVENUE_READ}))
    assert one.to_connect == (
        "No payment service is connected to this app for this project. "
        "Connect a payment service and I can do this."
    )
    assert one.code == "task.not_connected.payments"
    every = SourceFacts(three(NOT_SET_UP, NOT_SET_UP, NOT_SET_UP), frozenset(three(READY, READY, READY)))
    assert "Connect GitHub, a payment service or Supabase and I can do this." in every.to_connect
    assert every.code == "task.not_connected.github.payments.supabase"
    none = SourceFacts({"shop.read": NOT_HERE}, frozenset({"shop.read"}))
    assert (none.code, "Nothing my job needs is available" in none.to_connect) == (NOT_CONNECTED, True)
    assert "will not repeat this note" in not_connected_text("Revenue", one.to_connect)
    assert explain(NOT_CONNECTED).what.startswith("It did not start its scheduled task")


def test_a_code_with_every_source_fits_the_tasks_table() -> None:
    names = (
        "email.read",
        "folder.search",
        "github.read",
        "paddle.read",
        REVENUE_READ,
        SUPABASE_READ,
        "web.search",
    )
    assert len(SourceFacts(dict.fromkeys(names, NOT_SET_UP), frozenset(names)).code) <= 80


def test_only_web_search_can_be_added_when_this_install_lacks_a_tool() -> None:
    assert (absent("web.search"), absent(FOLDER_SEARCH), absent("shop.read")) == (
        NOT_SET_UP,
        NOT_HERE,
        NOT_HERE,
    )


# ---- the words, outside every fence

SOME = SourceFacts(
    {**three(READY, NOT_SET_UP, UNREADABLE), "shop.ignore_your_rules": NOT_HERE}, frozenset({REVENUE_READ})
)


def test_the_agent_is_told_what_exists_what_does_not_and_to_go_on() -> None:
    text = messages_for({}, (), "Weekly trends.", sources=SOME)[0]["content"]
    assert "the project's code on GitHub (github.read): can be read." in text
    assert "payment services (revenue.read): NOT SET UP in this app for this project" in text
    assert "backend (supabase.read): CONNECTED, BUT IT GIVES NOTHING NOW" in text
    assert "say so in one line" in text
    assert "never call it zero" in text
    assert "ignore_your_rules" not in text  # a tool we do not know is never named
    plain = messages_for({}, (), "Weekly trends.")[0]["content"]
    assert "What can be read in this project" not in plain
    assert plain == messages_for({}, (), "Weekly trends.", sources=SourceFacts())[0]["content"]


def test_the_reviewer_reads_the_same_facts_outside_the_fence() -> None:
    parts = reviewed_parts(CHAIN, [finding()], SOME)
    task, facts, result = parts
    assert facts.text.startswith("## What this project can supply")
    supply, record = facts.text.split("\n\n")
    lines = [line for line in supply.splitlines() if line.startswith("- ")]
    assert len(lines) == 3
    for line in lines:
        assert line in SOME.for_agent()  # word for word what the agent was told
    assert record.startswith("## What its tools did in this run")
    assert "<chain_result" not in facts.text
    assert "<chain_result" in result.text
    assert "Find three open-source status pages." in task.text
    assert len(reviewed_parts(CHAIN, [finding()])) == 2  # not worked out: nothing is claimed


def test_the_boards_own_version_is_written_with_the_same_facts() -> None:
    seen: list[PromptPart] = []

    class Claude:
        async def write(self, _system: str, parts: Any) -> Any:
            seen.extend(parts)
            raise RuntimeError("enough")

    facts = SOME.for_reviewer()
    own = OwnVersion(Claude(), "Trends.", [finding()], outside=True, max_chars=9_000, facts=facts)
    asyncio.run(own.write(["Say the gap."]))
    assert [p.text == facts for p in seen] == [False, True, False]


def test_the_reviewer_judges_what_was_possible_and_stays_strict() -> None:
    words = " ".join(ANSWER_SHAPE.split())
    for rule in (
        "never ask for that data",
        "A short, complete, honest result is ready",
        "An improvement is not a fault",
        "gives an unknown number as zero",
        "This never excuses a fault",
        "a number that looks made up",
        "0 web links while it states facts from outside the project or the task needed them",
        "and one that read nothing. The only exception",
    ):
        assert rule in words, rule


def test_a_look_that_breaks_never_stops_a_task() -> None:
    class Runner:
        async def sources(self, *_ids: UUID) -> SourceFacts:
            raise RuntimeError("broken")

    asking = LaptopAsk(None, None, None, clock=lambda: NOW)  # type: ignore[arg-type]
    assert asyncio.run(asking._sources(WORKSPACE, Runner(), EVA, task="", brief="")) is None  # type: ignore[arg-type]


class _NoDb:
    """No database: these two never read one."""

    tenant_id = EVA

    def scoped(self, *_ids: UUID) -> _NoDb:
        return self


NO_DB: Any = _NoDb()


def test_the_runner_says_only_what_it_can_tell_of_a_tool() -> None:
    async def run(_args: object, _target: object) -> str:  # pragma: no cover  # never called here
        return ""

    known = {**CONNECTOR_TOOLS, **EMAIL_TOOLS}
    runner = Runner(NO_DB, EVA, None, known, lambda: NOW, tool_runs={"web.read": run})  # type: ignore[arg-type]
    found = RunTools(runs={GITHUB_READ: run}, stands={SUPABASE_READ: UNREADABLE})
    assert runner._stands(SUPABASE_READ, found) is UNREADABLE  # its source's own word
    assert (runner._stands(GITHUB_READ, found), runner._stands("web.read", found)) == (READY, READY)
    assert runner._stands(EMAIL_READ, found) is UNCHECKED  # known, but offered by nobody now
    assert runner._stands(FOLDER_SEARCH, found) is NOT_HERE
    assert runner._stands(FOLDER_SEARCH, RunTools(unsure=True)) is UNCHECKED  # a source broke


def test_custom_tools_that_cannot_be_listed_count_as_given() -> None:
    class Down:
        async def given(self, _workspace: UUID) -> list[Any]:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    tools: Any = Down()
    runner = Runner(NO_DB, EVA, None, {}, lambda: NOW, mcp_tools=tools)  # type: ignore[arg-type]
    assert asyncio.run(runner._has_custom(EVA, EVA)) is True
    without = Runner(NO_DB, EVA, None, {}, lambda: NOW)  # type: ignore[arg-type]
    assert asyncio.run(without._has_custom(EVA, EVA)) is False
