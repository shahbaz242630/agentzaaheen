"""A tool that acts is never run by the chat: it only records what the model wants (ADR-SEC-019).

The person is asked afterwards, on our own page; nothing the model writes can answer.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

from agentzaaheen.core.llm_gateway import FactChat, Tool, ToolCall
from agentzaaheen.core.llm_gateway.chat import ASKED, MAX_WANTS, TOO_MANY, offered
from agentzaaheen.core.llm_gateway.tools import ASKS_FIRST, NO_SECRETS, tools_prompt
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


# ---- the setup helper's tools (ADR-SEC-021): offered per question, typed names, no secrets ---------------


def test_the_prompt_says_never_to_take_secrets_whenever_a_tool_acts() -> None:
    read = tool("read_it", ("a",), Ran(), trusted=True)
    assert NO_SECRETS in tools_prompt([read, acting(Ran())], "")
    assert NO_SECRETS not in tools_prompt([read], "")


def test_a_typed_value_is_taken_only_when_its_check_says_so() -> None:
    named = replace(acting(Ran(), ()), accepts=lambda arg: arg.isalpha(), hint="a name in letters")
    assert named.allows("Shop")
    assert not named.allows("Shop 2")
    assert named.allowed_words() == "a name in letters"
    assert "Allowed arg: a name in letters" in tools_prompt([named], "")
    script = Script(block("test_note", "Shop 2"), block("test_note", "Shop"), "Asked.")
    reply = asyncio.run(FactChat(script, "local", tools=(named,)).ask("Make it", "facts"))
    assert reply.wants == (ToolCall("test_note", "Shop"),)
    assert "Allowed: a name in letters" in script.sent[1][-1]["content"]


def test_an_offer_narrows_the_tool_for_this_chat_or_hides_it() -> None:
    seen: list[str | None] = []

    async def offer(chat: str | None) -> Tool | None:
        seen.append(chat)
        return replace(acting(Ran()), choices=("shop",)) if chat == "shop" else None

    offered_tool = replace(acting(Ran(), ()), offer=offer)
    script = Script(block("test_note", "shop"), "Asked.")
    reply = asyncio.run(FactChat(script, "local", tools=(offered_tool,)).ask("Do it", "facts", "shop"))
    assert reply.wants == (ToolCall("test_note", "shop"),)
    assert "Allowed arg: shop" in script.sent[0][0]["content"]
    hidden = Script("Nothing to do.")
    asyncio.run(FactChat(hidden, "local", tools=(offered_tool,)).ask("Do it", "facts"))
    assert "test_note" not in hidden.sent[0][0]["content"]
    assert seen == ["shop", None]


def test_an_offer_that_fails_leaves_the_other_tools() -> None:
    async def broken(_chat: str | None) -> Tool | None:
        raise RuntimeError("the database is away")

    read = tool("read_it", ("a",), Ran(), trusted=True)
    kept = asyncio.run(offered({"test_note": replace(acting(Ran()), offer=broken), "read_it": read}, None))
    assert list(kept) == ["read_it"]


def test_a_tool_may_say_what_the_model_is_told_instead_of_the_ask() -> None:
    link = replace(acting(Ran()), asked="Nothing was done. A card opens the screen.")
    script = Script(block("test_note", "first"), "Use the card.")
    reply = asyncio.run(FactChat(script, "local", tools=(link,)).ask("Connect it", "facts"))
    assert reply.wants == (ToolCall("test_note", "first"),)
    told = script.sent[1][-1]["content"]
    assert "A card opens the screen." in told
    assert ASKED not in told


def test_the_models_words_are_resolved_to_one_choice_or_refused_in_plain_words() -> None:
    def resolve(words: str) -> tuple[str | None, str]:
        return (
            ("first", "")
            if words.casefold() == "the first"
            else (None, "I couldn't find it. Nothing was asked.")
        )

    words = replace(acting(Ran()), resolve=resolve)
    script = Script(block("test_note", "nowhere"), block("test_note", "The First"), "Asked.")
    reply = asyncio.run(FactChat(script, "local", tools=(words,)).ask("Note it", "facts"))
    assert reply.wants == (ToolCall("test_note", "first"),)  # the exact choice, never the model's words
    assert "I couldn't find it. Nothing was asked." in script.sent[1][-1]["content"]
