"""A tool that acts is never run by the chat: it only records what the model wants (ADR-SEC-019).

The person is asked afterwards, on our own page; nothing the model writes can answer.
"""

from __future__ import annotations

import asyncio

from agentzaaheen.core.llm_gateway import FactChat, Tool, ToolCall
from agentzaaheen.core.llm_gateway.chat import ASKED, MAX_WANTS, TOO_MANY
from agentzaaheen.core.llm_gateway.tools import ASKS_FIRST, tools_prompt
from tests.unit.test_llm_tools import Ran, Script, block, tool


def acting(run: Ran, choices: tuple[str, ...] = ("first", "second", "third", "fourth")) -> Tool:
    return Tool(
        name="test_note",
        description="Write a test note.",
        choices=choices,
        run=run,
        trusted=True,
        label="test.note",
        acts=True,
    )


def test_an_acting_tool_is_never_run_and_the_reply_lists_what_was_wanted() -> None:
    ran = Ran()
    script = Script(block("test_note", "first"), block("test_note", "first"), "I asked you.")
    reply = asyncio.run(FactChat(script, "local", tools=(acting(ran),)).ask("Note it", "facts"))
    assert ran.args == []  # never run here
    assert reply.answer == "I asked you."
    assert reply.wants == (ToolCall("test_note", "first"),)  # once, even when asked twice
    assert reply.used == ()
    told = script.sent[1][-1]["content"]
    assert ASKED in told
    assert 'trust="trusted"' in told


def test_a_choice_not_on_the_list_is_refused_and_not_wanted() -> None:
    script = Script(block("test_note", "everything"), "Fine.")
    reply = asyncio.run(FactChat(script, "local", tools=(acting(Ran()),)).ask("Note it", "facts"))
    assert reply.wants == ()


def test_one_answer_asks_about_at_most_three_actions() -> None:
    calls = [block("test_note", c) for c in ("first", "second", "third", "fourth")]
    script = Script(*calls, "Asked.")
    chat = FactChat(script, "local", tools=(acting(Ran()),), max_steps=5)
    reply = asyncio.run(chat.ask("Note them all", "facts"))
    assert len(reply.wants) == MAX_WANTS
    assert TOO_MANY in script.sent[4][-1]["content"]


def test_the_prompt_marks_acting_tools_and_says_using_one_does_not_do_it() -> None:
    read = tool("read_it", ("a",), Ran(), trusted=True)
    with_acts = tools_prompt([read, acting(Ran())], "")
    assert f"- test_note{ASKS_FIRST}:" in with_acts
    assert "Using one does NOT do it" in with_acts
    assert "Every other tool only reads." in with_acts
    reads_only = tools_prompt([read], "")
    assert "Every tool only reads. When you have what you need" in reads_only
    assert ASKS_FIRST not in reads_only
