"""The chat opens a skill itself when the question uses one of its trigger phrases (``Tool.route``).

A small local model never opened a skill on its own in our server's measurements, though it follows one
well once given it. So the chat picks the skill in our own code before the model is first asked, and
runs it through exactly the same checks as a model's call. A scripted stand-in model; no server.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import replace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agentzaaheen.core.llm_gateway import ChatReply, FactChat, Tool, ToolCall
from agentzaaheen.core.llm_gateway.chat import LAST_STEP, routed
from agentzaaheen.core.llm_gateway.tools import call_block, pick_by_triggers, words, wrap_result

TRIGGERS = {
    "triage-failing-build": ("build failed", "build fail", "ci", "ci red"),
    "check-slo": ("slo", "slos", "error budget"),
    "triage-outage": ("down", "outage", "slo burning"),
}


# ---------------------------------------------------------------- matching


@pytest.mark.parametrize(
    ("question", "choice"),
    [
        ("Why did Zaaheen's latest build fail?", "triage-failing-build"),
        ("Is Zaaheen meeting its SLOs?", "check-slo"),
        ("Zaaheen looks down, what's wrong?", "triage-outage"),
        ("Why is CI red?", "triage-failing-build"),
        ("Is the SLO burning?", "triage-outage"),  # its longer phrase beats check-slo's "slo"
        ("How much error-budget is left?", "check-slo"),  # any non-letter splits words
        ("What is our revenue?", None),
        ("", None),
    ],
)
def test_the_question_is_matched_by_whole_phrases(question: str, choice: str | None) -> None:
    assert pick_by_triggers(question, TRIGGERS) == choice


def test_a_tie_between_two_skills_picks_none_so_the_model_decides() -> None:
    assert pick_by_triggers("is it down or is it dead", {"a": ("down",), "b": ("dead",)}) is None
    assert pick_by_triggers("down", {"a": ("down",), "b": ("x", "down")}) is None


def test_a_skill_with_several_phrases_found_scores_its_longest() -> None:
    triggers = {"a": ("ci", "ci red"), "b": ("build",)}
    assert pick_by_triggers("ci red build", triggers) == "a"  # "ci red" (6) beats "build" (5)
    assert pick_by_triggers("ci red build", {**triggers, "a": ("ci",)}) == "b"


def test_no_triggers_and_empty_phrases_match_nothing() -> None:
    assert pick_by_triggers("anything", {}) is None
    assert pick_by_triggers("anything", {"a": ("", "  ")}) is None


def test_words_split_on_anything_but_letters_and_digits() -> None:
    assert words("Zaaheen's CI_red, 500s!") == ("zaaheen", "s", "ci", "red", "500s")


phrase = st.lists(st.from_regex(r"[a-z0-9]{1,8}", fullmatch=True), min_size=1, max_size=3).map(" ".join)


@given(phrase, st.text(max_size=30), st.text(max_size=30))
def test_a_phrase_is_found_whatever_its_case_and_surroundings(said: str, before: str, after: str) -> None:
    question = f"{before} {said.upper()} {after}"
    found = pick_by_triggers(question, {"skill": (said,)})
    assert found == "skill"


@given(phrase, st.from_regex(r"[a-z0-9]{1,5}", fullmatch=True), st.booleans())
def test_a_phrase_is_never_found_inside_a_longer_word(said: str, extra: str, at_end: bool) -> None:
    joined = f"{said}{extra}" if at_end else f"{extra}{said}"  # "slo" + "th": "sloth"
    assert pick_by_triggers(joined, {"skill": (said,)}) is None


@pytest.mark.parametrize("question", ["bui", "builds failed", "sloth", "slow", "downtime", "Cid"])
def test_part_of_a_word_never_matches(question: str) -> None:
    assert pick_by_triggers(question, {"b": ("build failed", "slo", "down", "ci")}) is None


# ---------------------------------------------------------------- the chat


class Script:
    """A stand-in model that replies from a fixed list and records what it was sent."""

    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.sent: list[list[dict[str, str]]] = []

    async def chat(
        self, messages: Sequence[Mapping[str, str]], *, max_tokens: int, temperature: float
    ) -> str:
        self.sent.append([dict(m) for m in messages])
        return self.replies.pop(0)


class Ran:
    def __init__(self, text: str = "Step 1: read the log.") -> None:
        self.text = text
        self.args: list[str] = []

    async def __call__(self, arg: str) -> str:
        self.args.append(arg)
        return self.text


def skills(run: Ran, choices: tuple[str, ...] = tuple(TRIGGERS), **changes: object) -> Tool:
    tool = Tool(
        name="load_skill",
        description="Open a skill's instructions.",
        choices=choices,
        run=run,
        trusted=True,
        label="Skill",
        route=lambda question: pick_by_triggers(question, TRIGGERS),
    )
    return replace(tool, **changes)  # type: ignore[arg-type]


def ask(
    script: Script, *tools: Tool, question: str = "Why did the build fail?", max_steps: int = 4
) -> ChatReply:
    chat = FactChat(
        script, "local-gemma", tools=tools, skills="- triage-failing-build: Why.", max_steps=max_steps
    )
    return asyncio.run(chat.ask(question, "Zaaheen: build failed"))


def test_a_routed_skill_is_in_the_messages_before_the_model_is_first_asked() -> None:
    run = Ran()
    script = Script("A test broke.")
    reply = ask(script, skills(run))
    assert reply == ChatReply("A test broke.", ("Skill: triage-failing-build",))
    assert run.args == ["triage-failing-build"]
    [sent] = script.sent
    assert sent[3] == {"role": "user", "content": "Question: Why did the build fail?"}
    assert sent[4] == {"role": "assistant", "content": call_block("load_skill", "triage-failing-build")}
    assert sent[5] == {
        "role": "user",
        "content": wrap_result("load_skill", "Step 1: read the log.", trusted=True),
    }
    assert len(sent) == 6


def test_after_routing_the_model_may_still_use_tools_within_the_same_step_limit() -> None:
    run, log = Ran(), Ran("##[error] 3 != 4")
    reader = Tool("failed_build_log", "Read a log.", ("zaaheen",), log, trusted=False, label="Build log")
    script = Script(call_block("failed_build_log", "zaaheen"), "A test broke: 3 != 4.")
    reply = ask(script, skills(run), reader, max_steps=2)
    assert reply.used == ("Skill: triage-failing-build", "Build log: zaaheen")
    assert script.sent[-1][-1] == {"role": "user", "content": LAST_STEP}  # routing was step 1 of 2


def test_with_one_step_the_routed_skill_is_the_step_and_the_model_must_answer() -> None:
    script = Script("Answer.")
    reply = ask(script, skills(Ran()), max_steps=1)
    assert reply.used == ("Skill: triage-failing-build",)
    assert script.sent[0][-1] == {"role": "user", "content": LAST_STEP}


def test_with_no_steps_nothing_is_routed() -> None:
    run = Ran()
    script = Script("Answer.")
    assert ask(script, skills(run), max_steps=0) == ChatReply("Answer.")
    assert run.args == []


def test_a_question_that_names_no_skill_is_not_routed() -> None:
    run = Ran()
    script = Script("Revenue is unknown.")
    assert ask(script, skills(run), question="How is revenue?") == ChatReply("Revenue is unknown.")
    assert run.args == []
    assert len(script.sent[0]) == 4


def test_a_refused_route_appends_nothing_and_the_model_goes_on() -> None:
    run = Ran()
    script = Script("Answer.")
    off = skills(run, choices=("check-slo",))  # routes to a skill not on its list
    reply = ask(script, off)
    assert reply == ChatReply("Answer.")
    assert run.args == []
    assert len(script.sent[0]) == 4  # rules, facts, noted, question: nothing routed


def test_an_acting_tool_is_never_routed() -> None:
    run = Ran()
    acting = skills(run, name="switch_agent", acts=True)
    assert routed([acting], "the build failed") is None
    script = Script("Answer.")
    assert ask(script, acting) == ChatReply("Answer.")
    assert run.args == []


def test_two_tools_routing_one_question_route_neither() -> None:
    first = skills(Ran())
    second = skills(Ran(), name="load_plugin_skill")
    assert routed([first, second], "the build failed") is None
    assert routed([first], "the build failed") == ToolCall("load_skill", "triage-failing-build")


def test_a_workspace_chat_routes_only_to_its_own_choices() -> None:
    run = Ran()
    scoped = skills(run, workspace_of=lambda choice: "other" if choice == "triage-failing-build" else "mine")
    script = Script("Answer.")
    chat = FactChat(script, "local-gemma", tools=[scoped])
    assert asyncio.run(chat.ask("Why did the build fail?", "f", "mine")) == ChatReply("Answer.")
    assert run.args == []  # narrowed away before routing, so its own checks refused it
