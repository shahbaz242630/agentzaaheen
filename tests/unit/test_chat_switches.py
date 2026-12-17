"""The chat follows the registry switches (ADR-030): only what is on, asked before every question."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import SecretStr

from agentzaaheen.core.llm_gateway import Exchange
from agentzaaheen.core.net import ModelClient
from agentzaaheen.core.policy import PluginSkill, Standing
from agentzaaheen.core.registry import Invocation, Kind, State, load_registry
from agentzaaheen.core.store import StoreError, StoreErrorCode, WorkspaceRow
from tests.unit.test_llm_tools import Script
from tools import chat_tools, dashboard
from tools.dashboard_github_keys import GitHubKeys

PLUGINS = Path(__file__).resolve().parents[2] / "src" / "agentzaaheen" / "plugins"
FAKE_TOKEN = SecretStr("github_pat_" + "x" * 30)  # built here, never a real token
EVA = WorkspaceRow(workspace_id=uuid4(), slug="eva", name="Eva")


async def _saved() -> dict[str, str]:
    return {"eva": "o/r"}


LOGS = chat_tools.BuildLogs(GitHubKeys(FAKE_TOKEN), lambda: [EVA], _saved)
SKILL = "triage-failing-build"
NOW = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)


def clock() -> datetime:
    return NOW


def standing(*, skill: State = State.ON, github: State = State.ON) -> Standing:
    return Standing(
        states={
            (Kind.SKILL, SKILL): skill,
            (Kind.CONNECTOR, "github"): github,
            (Kind.CONNECTOR, "paddle"): State.ON,
        },
        pending=(),
    )


def names(found: Standing | None) -> list[str]:
    tools, _ = chat_tools.tools_for(
        load_registry(PLUGINS),
        PLUGINS,
        LOGS,
        {"eva": "o/r"},
        clock,
        standing=found,
    )
    return [t.name for t in tools]


def test_without_switches_everything_found_is_offered() -> None:
    assert names(None) == ["load_skill", "failed_build_log"]


def test_everything_on_is_offered() -> None:
    assert names(standing()) == ["load_skill", "failed_build_log"]


@pytest.mark.parametrize("state", [State.OFF, State.CHANGED])
def test_a_skill_that_is_not_on_leaves_the_tool_and_the_catalogue(state: State) -> None:
    tools, catalogue = chat_tools.tools_for(
        load_registry(PLUGINS),
        PLUGINS,
        None,
        {},
        clock,
        standing=standing(skill=state),
    )
    assert tools == []
    assert catalogue == ""


def test_github_off_takes_the_log_tool_away() -> None:
    assert names(standing(github=State.OFF)) == ["load_skill"]


class Switches:
    def __init__(self, found: Standing | Exception) -> None:
        self.found = found
        self.asked = 0

    async def standing(self) -> Standing:
        self.asked += 1
        if isinstance(self.found, Exception):
            raise self.found
        return self.found


def chat(switches: Switches, model: Script) -> chat_tools.SwitchedChat:
    def build(found: Standing) -> chat_tools.ToolSet:
        return chat_tools.tools_for(
            load_registry(PLUGINS),
            PLUGINS,
            LOGS,
            {"eva": "o/r"},
            clock,
            standing=found,
        )

    return chat_tools.SwitchedChat(
        model, chat_tools.Switched(build=build, standing=switches.standing), model_id="local-gemma"
    )


def system_prompt(model: Script) -> str:
    return model.sent[-1][0]["content"]


def test_the_switches_are_asked_before_every_question() -> None:
    switches = Switches(standing())
    model = Script("first", "second")
    talk = chat(switches, model)
    assert asyncio.run(talk.ask("q", "facts")).answer == "first"
    assert "load_skill" in system_prompt(model)
    switches.found = standing(skill=State.OFF, github=State.OFF)
    assert asyncio.run(talk.ask("q", "facts")).answer == "second"
    assert "load_skill" not in system_prompt(model)
    assert "failed_build_log" not in system_prompt(model)
    assert switches.asked == 2


def test_unreadable_switches_mean_no_tools_at_all() -> None:
    model = Script("answer")
    reply = asyncio.run(
        chat(Switches(StoreError(StoreErrorCode.UNAVAILABLE, "down")), model).ask("q", "facts")
    )
    assert reply.answer == "answer"
    assert "load_skill" not in system_prompt(model)
    assert "failed_build_log" not in system_prompt(model)


def test_documents_go_to_the_model_with_the_question() -> None:
    model = Script("answer")
    asyncio.run(chat(Switches(standing()), model).ask("q", "facts", "eva", documents="DOCS"))
    assert "DOCS" in model.sent[-1][-1]["content"]


def test_a_follow_up_opens_with_the_facts_the_conversation_opened_with() -> None:
    # One SwitchedChat answers every question: it keeps each conversation's opening facts (chat speed)
    model = Script("first", "second")
    talk = chat(Switches(standing()), model)
    asyncio.run(talk.ask("q1", "Card: Uptime (x)\n  - Slowest: 1", "eva"))
    asyncio.run(talk.ask("q2", "Card: Uptime (x)\n  - Slowest: 2", "eva", (Exchange("q1", "first"),)))
    first, then = model.sent
    assert then[:3] == first[:3]
    assert "Slowest: 2" in then[-1]["content"]


def test_model_chat_follows_the_switches_when_given_them() -> None:
    switched = chat_tools.Switched(build=lambda _s: ([], ""), standing=Switches(standing()).standing)
    chat = chat_tools.model_chat(
        lambda: ModelClient("http://127.0.0.1:8766", model="qwen3:8b"), "office-gpu", switched=switched
    )
    assert isinstance(chat, chat_tools.SwitchedChat)
    assert chat.model_id == "office-gpu"  # the host's label, never its upstream name


def test_the_dashboard_says_how_to_start_the_laptop_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "index.html").write_text("<!doctype html>", encoding="utf-8")

    async def not_running() -> None:
        return None

    code = dashboard.main(["--switches"], static_dir=tmp_path, serve=lambda *_: None, prepare=not_running)
    assert code == 1
    assert "uv run python -m tools.laptop_db up" in capsys.readouterr().out


# ---- skills approved from uploaded plugins (F20 slice 4b)

TIDY = PluginSkill("note-tools", "tidy", "Tidy the notes.", Invocation.AUTO, "# Tidy\n\nSort them by date.")
MANUAL = PluginSkill("note-tools", "sum-up", "Sum up.", Invocation.MANUAL, "Three lines.")


def plugin_chat(model: Script, approved: object) -> chat_tools.SwitchedChat:
    async def plugin_skills() -> list[PluginSkill]:
        if isinstance(approved, StoreError):
            raise approved
        assert isinstance(approved, list)
        return approved

    def build(found: Standing) -> chat_tools.ToolSet:
        return chat_tools.tools_for(load_registry(PLUGINS), PLUGINS, None, {}, clock, standing=found)

    switched = chat_tools.Switched(
        build=build, standing=Switches(standing()).standing, plugin_skills=plugin_skills
    )
    return chat_tools.SwitchedChat(model, switched, model_id="local-gemma")


def test_approved_plugin_skills_are_offered_by_their_plugin_name_and_opened_as_read() -> None:
    model = Script("```tool\nname: load_plugin_skill\narg: note-tools/tidy\n```", "done")
    reply = asyncio.run(plugin_chat(model, [TIDY, MANUAL]).ask("tidy my notes", "facts"))
    assert reply.answer == "done"
    prompt = model.sent[0][0]["content"]
    assert "load_skill" in prompt  # our own skills stay
    assert "Skills from uploaded plugins (open with load_plugin_skill):" in prompt
    assert "- note-tools/tidy: (uploaded plugin, approved) Tidy the notes" in prompt.splitlines()
    assert "note-tools/sum-up" not in prompt  # manual skills are never picked by the model
    opened = model.sent[1][-1]["content"]
    assert "Sort them by date." in opened


def test_no_approved_plugin_skills_change_nothing() -> None:
    model = Script("answer")
    asyncio.run(plugin_chat(model, [MANUAL]).ask("q", "facts"))
    assert "load_plugin_skill" not in model.sent[0][0]["content"]


def test_unreadable_plugin_skills_leave_the_chat_its_own_tools() -> None:
    model = Script("answer")
    reply = asyncio.run(plugin_chat(model, StoreError(StoreErrorCode.UNAVAILABLE, "down")).ask("q", "facts"))
    assert reply.answer == "answer"
    prompt = model.sent[0][0]["content"]
    assert "load_skill" in prompt
    assert "load_plugin_skill" not in prompt


def test_plugin_skills_alone_make_the_catalogue() -> None:
    tool, listed = chat_tools.plugin_skill_tool([TIDY])
    assert tool is not None
    assert (tool.name, tool.choices, tool.trusted) == ("load_plugin_skill", ("note-tools/tidy",), True)
    assert listed.startswith("Skills from uploaded plugins")

    async def opened() -> str:
        return await tool.run("note-tools/tidy")

    assert asyncio.run(opened()) == TIDY.instructions
    assert chat_tools.plugin_skill_tool([]) == (None, "")


def test_an_approved_plugin_skill_is_routed_by_its_own_triggers() -> None:
    sorting = PluginSkill("note-tools", "sort", "Sort.", Invocation.AUTO, "Sort by date.", ("tidy up",))
    assert chat_tools.plugin_skill_tool([TIDY])[0].route is None  # type: ignore[union-attr]
    model = Script("Sorted.")
    reply = asyncio.run(plugin_chat(model, [TIDY, sorting]).ask("please tidy up my notes", "facts"))
    assert reply.used == ("Plugin skill: note-tools/sort",)
    [sent] = model.sent
    assert sent[-2]["content"] == "```tool\nname: load_plugin_skill\narg: note-tools/sort\n```"
    assert "Sort by date." in sent[-1]["content"]


def test_a_skill_switched_off_is_never_routed_in_the_chat() -> None:
    model = Script("I don't know.")
    reply = asyncio.run(chat(Switches(standing(skill=State.OFF)), model).ask("Why did the build fail?", "f"))
    assert reply.used == ()
    assert len(model.sent[0]) == 4  # rules, facts, noted, question: no skill opened
    model = Script("A test broke.")
    reply = asyncio.run(chat(Switches(standing()), model).ask("Why did the build fail?", "f"))
    assert reply.used == (f"Skill: {SKILL}",)
