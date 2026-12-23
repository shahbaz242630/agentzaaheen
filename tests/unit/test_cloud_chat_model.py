"""The chat's cloud model: every reply cleared by the model gate, sent through its door, its cost kept.

V1-REVIEW item 7. A fake door stands in for Claude or OpenAI: no network, no key.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime
from typing import cast

import pytest

from agentzaaheen.core.llm_gateway import (
    CLAUDE_CHAT,
    GPT_CHAT,
    ClaudeDoor,
    FactChat,
    FixedNames,
    GatedCloudModel,
    KnownNames,
    MemoryBook,
    ModelGate,
    SpendLedger,
    Use,
    key_in_text,
)
from agentzaaheen.core.net import ClaudeReply
from agentzaaheen.core.sdk import SourceError
from tests.fixtures.name_prints import PRINTER

NO_NAMES = KnownNames.empty()
DEC = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
REPLY = ClaudeReply(
    text="Revenue is steady this week.",
    stop_reason="end_turn",
    input_tokens=2_000,
    output_tokens=300,
    cache_read_tokens=0,
    cache_write_5m_tokens=0,
    cache_write_1h_tokens=0,
)
MESSAGES = (
    {"role": "system", "content": "You are Agent Zaaheen."},
    {"role": "user", "content": "<facts>Project: Demo; MRR USD 100</facts>"},
    {"role": "assistant", "content": "Noted."},
    {"role": "user", "content": "Question: how is revenue?"},
)


class FakeDoor:
    def __init__(self, reply: ClaudeReply = REPLY) -> None:
        self.reply = reply
        self.calls: list[dict[str, object]] = []
        self.opened = 0

    async def message(  # mirrors the door
        self,
        *,
        model: str,
        system: Sequence[str],
        messages: Sequence[Mapping[str, str]],
        max_tokens: int,
        effort: str | None = None,
    ) -> ClaudeReply:
        self.calls.append(
            {"model": model, "system": list(system), "messages": list(messages), "max_tokens": max_tokens,
             "effort": effort}
        )  # fmt: skip
        return self.reply

    def opener(self) -> AbstractAsyncContextManager[ClaudeDoor]:
        @asynccontextmanager
        async def opened() -> AsyncIterator[ClaudeDoor]:
            self.opened += 1
            yield self

        return opened()


def gate_of(names: KnownNames | None, ledger: SpendLedger) -> ModelGate:
    return ModelGate(ledger, None if names is None else FixedNames(names))


def model(
    door: FakeDoor,
    names: KnownNames | None = NO_NAMES,
    *,
    caps: dict[Use, int] | None = None,
) -> tuple[GatedCloudModel, MemoryBook]:
    book = MemoryBook()
    ledger = SpendLedger(book, caps_usd=caps, clock=lambda: DEC)

    async def gate() -> ModelGate:
        return gate_of(names, ledger)

    return GatedCloudModel(gate, door.opener, CLAUDE_CHAT, effort="low"), book


def reply(chat: GatedCloudModel, messages: Sequence[Mapping[str, str]] = MESSAGES) -> str:
    return asyncio.run(chat.chat(messages, max_tokens=1500, temperature=0.2))


def test_a_cleared_reply_goes_through_the_door_with_the_rules_apart_and_its_cost_kept() -> None:
    door = FakeDoor()
    chat, book = model(door)
    assert reply(chat) == "Revenue is steady this week."
    call = door.calls[0]
    assert call["model"] == CLAUDE_CHAT.model_id
    assert call["system"] == ["You are Agent Zaaheen."]
    sent = cast("list[dict[str, str]]", call["messages"])
    assert [m["role"] for m in sent] == ["user", "assistant", "user"]
    assert call["effort"] == "low"
    assert door.opened == 1
    spent = asyncio.run(book.spent(Use.BOARD_CHAT, "2026-12"))
    assert spent > 0  # counted against the Board chat's monthly cap


def test_with_no_customer_name_list_nothing_goes_to_the_cloud() -> None:
    door = FakeDoor()
    chat, _ = model(door, names=None)
    with pytest.raises(SourceError) as caught:
        reply(chat)
    assert caught.value.reason_code == "model.customer_data"
    assert door.calls == []


def test_a_customers_name_or_email_in_the_prompt_refuses_the_call() -> None:
    door = FakeDoor()
    chat, _ = model(door, names=KnownNames.of(["Layla Haddad"], PRINTER))
    named = (*MESSAGES[:-1], {"role": "user", "content": "Question: what did Layla Haddad pay?"})
    with pytest.raises(SourceError) as caught:
        reply(chat, named)
    assert caught.value.reason_code == "model.customer_data"
    emailed = (*MESSAGES[:-1], {"role": "user", "content": "Question: who is someone@example.com?"})
    with pytest.raises(SourceError):
        reply(chat, emailed)
    assert door.calls == []


def test_a_secret_in_the_conversation_refuses_the_call() -> None:
    door = FakeDoor()
    chat, _ = model(door)
    leaked = (*MESSAGES[:-1], {"role": "user", "content": "Question: is sk-ant-" + "x" * 30 + " valid?"})
    with pytest.raises(SourceError) as caught:
        reply(chat, leaked)
    assert caught.value.reason_code == "model.secret"
    assert door.calls == []


def test_the_monthly_cap_refuses_a_reply_that_would_not_fit() -> None:
    door = FakeDoor()
    chat, _ = model(door, caps={Use.HEADS: 1, Use.CODE_REVIEW: 1, Use.COMPUTER_USE: 1, Use.BOARD_CHAT: 0})
    with pytest.raises(SourceError) as caught:
        reply(chat)
    assert caught.value.reason_code == "model.use_cap_reached"
    assert door.calls == []


def test_a_declined_answer_is_said_and_still_counted() -> None:
    door = FakeDoor(
        ClaudeReply(text="", stop_reason="refusal", input_tokens=10, output_tokens=1, cache_read_tokens=0,
                    cache_write_5m_tokens=0, cache_write_1h_tokens=0)
    )  # fmt: skip
    chat, book = model(door)
    with pytest.raises(SourceError) as caught:
        reply(chat)
    assert caught.value.reason_code == "model.declined"
    assert asyncio.run(book.spent(Use.BOARD_CHAT, "2026-12")) > 0


def test_the_dashboard_chat_runs_on_it_unchanged() -> None:
    door = FakeDoor()
    chat, _ = model(door)
    asking = FactChat(chat, "cloud-claude", max_tokens=1500)
    answered = asyncio.run(asking.ask("How is revenue?", "Project: Demo"))
    assert answered.answer == "Revenue is steady this week."


def test_gpt_is_priced_so_its_spend_is_counted() -> None:
    assert GPT_CHAT.cloud
    assert GPT_CHAT.price is not None
    assert CLAUDE_CHAT.cloud


@pytest.mark.parametrize(
    "text",
    [
        "sk-ant-api03-" + "k" * 30,
        "my key is sk-proj-" + "q" * 30,
        "sk-" + "a1" * 10,
        "token ghp_" + "b" * 36,
        "AKIA" + "A" * 16,
        "RevenueCat's sk" + "_" + "z" * 24,
        "-----BEGIN PRIVATE KEY-----",
    ],
)
def test_keys_in_a_question_are_found(text: str) -> None:
    assert key_in_text(text)


@pytest.mark.parametrize(
    "text",
    [
        "How is revenue this week?",
        "risk-assessment-for-the-quarter",
        "ask-me-anything",
        "sk-short",
        "the task_id_of_a_long_running_job",
        "Give me a basic overview of this week",
        "Bearer bonds and other instruments",
    ],
)
def test_ordinary_questions_are_not_mistaken_for_keys(text: str) -> None:
    assert not key_in_text(text)
