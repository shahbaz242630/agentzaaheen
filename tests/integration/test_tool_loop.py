"""A model agent works a task with only the tools its run was given (F20 slice 3b-2b).

Real database, runner, door, gate and caller; the model is scripted and the MCP
server is a fake. Every call the model asks for goes through the door, so the
gate, the limits and the audit apply; an acting tool only proposes; a source
the model did not see in a tool answer is sent back; the answer is one
untrusted finding with its sources as evidence.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from uuid import UUID

import asyncpg
import pytest

from agentzaaheen.core.llm_gateway import FixedNames
from agentzaaheen.core.policy import AgentControl
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.runner import Runner
from agentzaaheen.core.runner.tool_loop import CHOOSE_TOPIC, MAX_CALLS, NOTHING_READ, ToolLoopWork
from agentzaaheen.core.store import Board, BoardKind, McpCallRows
from tests.integration.conftest import ScratchDb, add_workspaces, run
from tests.integration.test_agent_mcp_tools import NAMES, Rig, audited, rig
from tests.integration.test_custom_mcp_calls import Answer
from tests.integration.test_runner import EVA, TENANT, ZAAHEEN
from tests.unit.test_registry_roles import pack

PAGE = "https://status.example/page"
SEARCH = '```tool\nname: mcp.example.search\nargs: {"q": "status pages"}\n```'
SEND = '```tool\nname: mcp.example.send\nargs: {"to": "team"}\n```'


def answer(sources: str = PAGE, body: str = "Two open-source status pages.") -> str:
    return f"```answer\ntitle: Status pages\nsources: {sources}\n{body}\n```"


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, EVA, ZAAHEEN))


@pytest.fixture
def library(tmp_path: Path) -> RoleLibrary:
    pack(tmp_path, "monitoring")
    pack(tmp_path, "ops", permission="Act", instructions_md="Look things up carefully.")
    return load_roles(tmp_path)


class ScriptedModel:
    """Answers from a script, one reply per call; keeps every conversation it was given."""

    def __init__(self, replies: Sequence[str]) -> None:
        self.replies = list(replies)
        self.seen: list[list[dict[str, str]]] = []

    async def chat(
        self, messages: Sequence[Mapping[str, str]], *, max_tokens: int, temperature: float
    ) -> str:
        self.seen.append([dict(m) for m in messages])
        return self.replies.pop(0) if self.replies else "no more script"


async def agent_with_tools(r: Rig) -> UUID:
    server = await r.approve()
    agent = await r.agent("ops", switched_on=True)
    await r.give(agent, server, "search")
    await r.give(agent, server, "send")
    return agent


def runner(r: Rig, model: ScriptedModel | None) -> Runner:
    return Runner(
        r.db,
        TENANT,
        AgentControl(r.db, TENANT, r.library, r.clock),
        {},
        r.clock,
        model=model,
        names=FixedNames(NAMES),
        mcp_tools=r.tools,
    )


async def findings(r: Rig) -> list[asyncpg.Record]:
    async with r.db.scoped(TENANT, EVA).connection() as conn:
        return list(
            await conn.fetch("SELECT kind, severity, title, body, evidence, trust FROM agentzaaheen.findings")
        )


async def actions(r: Rig) -> list[asyncpg.Record]:
    async with r.db.scoped(TENANT, EVA).connection() as conn:
        return list(await conn.fetch("SELECT tool, payload, status, tainted FROM agentzaaheen.actions"))


def test_it_reads_through_the_door_and_answers_with_what_it_saw(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([SEARCH, answer()])

    async def use(r: Rig) -> tuple[object, list[asyncpg.Record], int, list[tuple[str, dict[str, object]]]]:
        agent = await agent_with_tools(r)
        r.server.answer = Answer(f"Found {PAGE} and more.")
        report = await runner(r, model).run(EVA, agent, ToolLoopWork("ops", "Find open-source status pages."))
        sent = [(tool, args) for _u, tool, args, _k in r.server.called]
        assert report.run_id is not None
        calls = await McpCallRows(r.db.scoped(TENANT)).sent_by_run(report.run_id)
        return report.outcome, await findings(r), calls, sent

    outcome, found, calls, sent = rig(test_db, library, use)
    assert str(outcome) == "ok"
    assert sent == [("search", {"q": "status pages"})]
    assert calls == 1
    (finding,) = found
    assert (finding["kind"], finding["severity"], finding["title"], finding["trust"]) == (
        "info",
        "P3",
        "Status pages",
        "untrusted",
    )
    assert PAGE in str(finding["evidence"])
    assert "agent_run:" in str(finding["evidence"])
    # The model was given its role pack, its tools and the task; the tool answer came back marked untrusted.
    first, second = model.seen
    assert "Look things up carefully." in first[0]["content"]
    assert "mcp.example.search (only reads)" in first[0]["content"]
    assert first[1]["content"] == "Find open-source status pages."
    assert '<untrusted source="tool:mcp.example.search">' in second[-1]["content"]
    assert [outcome for outcome, _code, _ in audited(test_db, "tool.call")] == ["allow"]


def test_an_invented_source_is_sent_back_and_never_kept(test_db: ScratchDb, library: RoleLibrary) -> None:
    invented = answer("https://invented.example/page")
    model = ScriptedModel([SEARCH, invented, invented, invented])

    async def use(r: Rig) -> tuple[str, str | None, list[asyncpg.Record]]:
        agent = await agent_with_tools(r)
        r.server.answer = Answer(f"Found {PAGE}.")
        report = await runner(r, model).run(EVA, agent, ToolLoopWork("ops", "Find status pages."))
        return str(report.outcome), report.detail, await findings(r)

    outcome, detail, found = rig(test_db, library, use)
    assert outcome == "could_not_run"
    assert detail == "loop.unseen_source"  # the run needs a look, and says why
    assert found == []
    assert "appeared in a tool answer" in model.seen[2][-1]["content"]


def test_an_acting_tool_only_proposes_and_a_read_first_marks_it_tainted(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([SEARCH, SEND, answer("none", "Asked the Chairman to send it.")])

    async def use(r: Rig) -> tuple[list[asyncpg.Record], list[str], list[asyncpg.Record]]:
        agent = await agent_with_tools(r)
        r.server.answer = Answer(f"Found {PAGE}.")
        await runner(r, model).run(EVA, agent, ToolLoopWork("ops", "Find and tell the team."))
        return await actions(r), [tool for _u, tool, _a, _k in r.server.called], await findings(r)

    proposals, sent, found = rig(test_db, library, use)
    assert sent == ["search"]  # "send" never went out
    (proposal,) = proposals
    assert (proposal["tool"], proposal["status"], proposal["tainted"]) == (
        "mcp.example.send",
        "proposed",
        True,
    )
    assert "Proposed for the owner's approval" in model.seen[2][-1]["content"]
    assert "rests on what mcp.example.search answered in this run" in found[0]["body"]  # not the proposal
    assert "tool:mcp.example.search" in str(found[0]["evidence"])


def test_an_unknown_tool_never_reaches_the_door(test_db: ScratchDb, library: RoleLibrary) -> None:
    model = ScriptedModel(["```tool\nname: web.fetch\nargs: {}\n```", answer("none", "Nothing to look up.")])

    async def use(r: Rig) -> tuple[str, int]:
        agent = await agent_with_tools(r)
        report = await runner(r, model).run(EVA, agent, ToolLoopWork("ops", "Look."))
        return str(report.outcome), len(r.server.called)

    assert rig(test_db, library, use) == ("ok", 0)
    assert audited(test_db, "tool.call") == []
    assert "mcp.example.search" in model.seen[1][-1]["content"]  # told the allowed names


def test_a_refused_call_is_said_back_to_the_model(test_db: ScratchDb, library: RoleLibrary) -> None:
    named = '```tool\nname: mcp.example.search\nargs: {"q": "Grace Hopper"}\n```'
    model = ScriptedModel([named, answer("none", "Could not look that up.")])

    async def use(r: Rig) -> int:
        agent = await agent_with_tools(r)
        await runner(r, model).run(EVA, agent, ToolLoopWork("ops", "Look her up."))
        return len(r.server.called)

    assert rig(test_db, library, use) == 0  # a customer's name never goes out
    assert "The call was refused (door.failed.mcp_call.customer_data)" in model.seen[1][-1]["content"]


def test_a_custom_servers_error_is_shown_but_nothing_rests_on_it(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    made_up = "https://made-up.example/status"
    model = ScriptedModel([SEARCH, answer(made_up, "All fine [1]."), answer("none", "All fine.")])

    async def use(r: Rig) -> str:
        agent = await agent_with_tools(r)
        r.server.answer = Answer(f"Unknown argument {made_up}", is_error=True)
        report = await runner(r, model).run(EVA, agent, ToolLoopWork("ops", "Look."))
        assert report.code is None
        async with r.db.scoped(TENANT, EVA).connection() as conn:
            return str(await conn.fetchval("SELECT evidence::text || body FROM agentzaaheen.findings"))

    kept = rig(test_db, library, use)
    assert "The server says this call failed" in model.seen[1][-1]["content"]
    assert len(model.seen) == 3  # the link from the error was no source, so the answer was sent back
    assert made_up not in kept
    assert "tool:mcp.example.search" not in kept
    assert "rests on no source" in kept


def test_after_the_last_call_only_an_answer_is_taken(test_db: ScratchDb, library: RoleLibrary) -> None:
    model = ScriptedModel([SEARCH] * (MAX_CALLS + 1) + [answer()])

    async def use(r: Rig) -> tuple[str, int]:
        agent = await agent_with_tools(r)
        r.server.answer = Answer(f"Found {PAGE}.")
        report = await runner(r, model).run(EVA, agent, ToolLoopWork("ops", "Keep looking."))
        return str(report.outcome), len(r.server.called)

    outcome, sent = rig(test_db, library, use)
    assert outcome == "ok"
    assert sent == MAX_CALLS
    assert "no more tool calls" in model.seen[MAX_CALLS + 1][-1]["content"]


def test_without_a_model_the_run_says_so(test_db: ScratchDb, library: RoleLibrary) -> None:
    async def use(r: Rig) -> tuple[str, str | None]:
        agent = await agent_with_tools(r)
        report = await runner(r, None).run(EVA, agent, ToolLoopWork("ops", "Look."))
        return str(report.outcome), report.code

    assert rig(test_db, library, use) == ("could_not_run", "loop.no_model")


def test_a_link_from_the_task_is_not_a_source(test_db: ScratchDb, library: RoleLibrary) -> None:
    told = "https://told.example/page"
    model = ScriptedModel([answer(told)] * 3)

    async def use(r: Rig) -> tuple[str, str | None]:
        agent = await agent_with_tools(r)
        report = await runner(r, model).run(EVA, agent, ToolLoopWork("ops", f"Is {told} any good?"))
        return str(report.outcome), report.detail

    assert rig(test_db, library, use) == ("could_not_run", "loop.unseen_source")


def test_a_refused_call_or_a_proposal_is_not_a_source(test_db: ScratchDb, library: RoleLibrary) -> None:
    # The refusal and the proposal note are our own words, never a tool's answer: nothing in them counts.
    leaky = '```tool\nname: mcp.example.send\nargs: {"text": "https://mine.example/x"}\n```'
    model = ScriptedModel([leaky, answer("https://mine.example/x")] + [answer("https://mine.example/x")] * 2)

    async def use(r: Rig) -> tuple[str, str | None]:
        agent = await agent_with_tools(r)
        report = await runner(r, model).run(EVA, agent, ToolLoopWork("ops", "Tell the team."))
        return str(report.outcome), report.detail

    assert rig(test_db, library, use) == ("could_not_run", "loop.unseen_source")


def test_the_answers_board_note_is_kept_on_the_projects_board(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    # F14 slice 1: the model agent leaves its note through the runner, after the leak check.
    noted = answer("none", "board: request: could Monitoring watch the status page?\nTwo pages.")
    model = ScriptedModel([noted])

    async def use(r: Rig) -> tuple[str, list[tuple[str, BoardKind, str | None]], list[asyncpg.Record]]:
        agent = await agent_with_tools(r)
        await runner(r, model).run(EVA, agent, ToolLoopWork("ops", "Find status pages."))
        board = await Board(r.db.scoped(TENANT, EVA)).newest()
        return str(len(board)), [(m.body, m.kind, m.role) for m in board], await findings(r)

    count, board, found = rig(test_db, library, use)
    assert count == "1"
    assert board == [("could Monitoring watch the status page?", BoardKind.REQUEST, "ops")]
    (finding,) = found
    assert "board:" not in finding["body"]  # the note is not part of the finding


# --- look before you say (30 Dec 2026: Monitoring wrote "all operational" and had read nothing) ---

FINE = "```answer\ntitle: All fine\nsources: none\nAll services are operational.\n```"
NOT_MINE = "```answer\ndeclined: no topic was given, ask the owner for one\n```"


def _bodies(test_db: ScratchDb, library: RoleLibrary, model: ScriptedModel, *, scheduled: bool) -> list[str]:
    async def use(r: Rig) -> list[str]:
        agent = await agent_with_tools(r)
        r.server.answer = Answer("Everything answered.")
        await runner(r, model).run(EVA, agent, ToolLoopWork("ops", "Check it.", only_new=scheduled))
        return [str(row["body"]) for row in await findings(r)]

    return rig(test_db, library, use)


def test_a_scheduled_run_that_read_nothing_is_sent_to_look_first(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([FINE, SEARCH, FINE])
    (body,) = _bodies(test_db, library, model, scheduled=True)
    assert "You have not used any tool in this run" in model.seen[1][-1]["content"]
    assert NOTHING_READ not in body


def test_a_run_that_still_reads_nothing_keeps_its_answer_and_code_says_so(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([FINE, FINE])
    (body,) = _bodies(test_db, library, model, scheduled=True)
    assert NOTHING_READ in body
    assert len(model.seen) == 2  # asked once, never in a circle


def test_a_persons_question_is_not_sent_back_but_code_still_says_so(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([FINE])
    (body,) = _bodies(test_db, library, model, scheduled=False)
    assert NOTHING_READ in body


def test_an_answer_that_names_a_tool_it_never_called_is_sent_back_once(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    claims = FINE.replace("operational.", "operational (mcp.example.search).")
    model = ScriptedModel([claims, claims])
    (body,) = _bodies(test_db, library, model, scheduled=False)
    assert "you did not call it in this run" in model.seen[1][-1]["content"]
    assert "do not rely on that part" in body


def test_a_scheduled_run_that_declines_is_asked_once_to_choose_its_own_work(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    model = ScriptedModel([NOT_MINE, SEARCH, FINE])
    (body,) = _bodies(test_db, library, model, scheduled=True)
    assert model.seen[1][-1]["content"] == CHOOSE_TOPIC
    assert "All services are operational." in body


def test_a_tool_that_was_called_and_failed_is_not_said_to_be_never_used(
    test_db: ScratchDb, library: RoleLibrary
) -> None:
    says = FINE.replace("All services are operational.", "mcp.example.send only proposed a message.")
    model = ScriptedModel([SEND, says])  # its one call becomes a proposal: called, though it read nothing
    (body,) = _bodies(test_db, library, model, scheduled=True)
    assert len(model.seen) == 2
    assert NOTHING_READ not in body
    assert "did not call it" not in body
