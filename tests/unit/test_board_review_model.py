"""The Board reviewer's Claude call: cleared by the model gate, sent through its door, its cost kept.

ADR-049 slice d. A fake door stands in for Claude: no network, no key.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from agentzaaheen.core.llm_gateway import (
    ClaudeDoor,
    FixedNames,
    KnownNames,
    MemoryBook,
    ModelGate,
    PromptPart,
    SpendLedger,
    Use,
)
from agentzaaheen.core.llm_gateway.board_review import (
    MAX_FIX_TOKENS,
    MAX_REVIEW_TOKENS,
    REVIEWER,
    GatedReviewModel,
    ReviewRefused,
    ReviewSkip,
)
from agentzaaheen.core.llm_gateway.model_map import ModelEntry
from agentzaaheen.core.net import ClaudeReply, NetError, NetErrorCode
from agentzaaheen.core.sdk import DataClass, ModelLevel
from agentzaaheen.core.store.chain_reviews import MAX_POINT, MAX_POINTS, MAX_SUMMARY
from tests.fixtures.name_prints import PRINTER

DEC = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
ANSWER = '{"verdict": "ready", "summary": "It answers the task.", "points": [], "outside_facts": "none"}'
REPLY = ClaudeReply(
    text=ANSWER,
    stop_reason="end_turn",
    input_tokens=3_000,
    output_tokens=120,
    cache_read_tokens=0,
    cache_write_5m_tokens=0,
    cache_write_1h_tokens=0,
)
RULES = "You are the Board reviewer."
PARTS = (
    PromptPart("## The owner's task\nFind three open-source status pages.", DataClass.INTERNAL),
    PromptPart(
        '<chain_result trust="untrusted">\nStatus pages\nA list.\n</chain_result>', DataClass.INTERNAL
    ),
)


class FakeDoor:
    def __init__(self, reply: ClaudeReply = REPLY, *, fail: bool = False) -> None:
        self.reply = reply
        self.fail = fail
        self.calls: list[dict[str, object]] = []

    async def message(  # mirrors the door
        self,
        *,
        model: str,
        system: Sequence[str],
        messages: Sequence[Mapping[str, str]],
        max_tokens: int,
        effort: str | None = None,
    ) -> ClaudeReply:
        if self.fail:
            raise NetError(NetErrorCode.TIMEOUT, "no answer")
        self.calls.append(
            {"model": model, "system": list(system), "messages": list(messages), "max_tokens": max_tokens,
             "effort": effort}
        )  # fmt: skip
        return self.reply

    def opener(self) -> AbstractAsyncContextManager[ClaudeDoor]:
        @asynccontextmanager
        async def opened() -> AsyncIterator[ClaudeDoor]:
            yield self

        return opened()


def reviewer(
    door: FakeDoor,
    names: KnownNames | None = None,
    *,
    caps: dict[Use, int] | None = None,
    entry: ModelEntry = REVIEWER,
) -> tuple[GatedReviewModel, MemoryBook]:
    book = MemoryBook()
    ledger = SpendLedger(book, caps_usd=caps, clock=lambda: DEC)
    known = KnownNames.empty() if names is None else names

    async def gate() -> ModelGate:
        return ModelGate(ledger, FixedNames(known))

    return GatedReviewModel(gate, door.opener, entry), book


def refused(model: GatedReviewModel, parts: Sequence[PromptPart] = PARTS) -> str:
    with pytest.raises(ReviewRefused) as caught:
        asyncio.run(model.ask(RULES, parts))
    return caught.value.code


def test_a_cleared_review_goes_through_the_door_once_capped_and_is_counted_as_board_review() -> None:
    door = FakeDoor()
    model, book = reviewer(door)
    reply = asyncio.run(model.ask(RULES, PARTS))
    assert (reply.text, reply.model, reply.declined) == (ANSWER, REVIEWER.model_id, False)
    assert reply.cost_micro > 0
    [call] = door.calls
    assert call["system"] == [RULES]
    assert call["max_tokens"] == MAX_REVIEW_TOKENS
    assert call["effort"] == "low"
    assert call["messages"] == [{"role": "user", "content": "\n\n".join(p.text for p in PARTS)}]
    assert asyncio.run(book.spent(Use.BOARD_REVIEW, "2026-12")) == reply.cost_micro
    assert asyncio.run(book.spent(Use.BOARD_CHAT, "2026-12")) == 0


def test_an_answer_stopped_at_the_output_cap_says_so() -> None:
    cut = replace(REPLY, text='{"verdict": "ready", "summ', stop_reason="max_tokens")
    for reply, expected in ((cut, True), (REPLY, False)):
        model, _ = reviewer(FakeDoor(reply))
        assert asyncio.run(model.ask(RULES, PARTS)).cut_off is expected


def test_the_output_cap_leaves_room_to_think_beside_the_longest_answer() -> None:
    longest = json.dumps(
        {"verdict": "needs_changes", "summary": "s" * MAX_SUMMARY, "points": ["p" * MAX_POINT] * MAX_POINTS}
    )
    assert len(longest) + 1_000 <= MAX_REVIEW_TOKENS  # even at one token a character


def test_a_customers_name_or_customer_data_never_goes_to_claude() -> None:
    door = FakeDoor()
    model, _ = reviewer(door, KnownNames.of(["Layla Haddad"], PRINTER))
    named = (*PARTS, PromptPart("Layla Haddad asked for a refund.", DataClass.INTERNAL))
    assert refused(model, named) == ReviewSkip.CUSTOMER_DATA
    tagged = (PromptPart("A customer's message.", DataClass.CUSTOMER_PII),)
    assert refused(model, tagged) == ReviewSkip.CUSTOMER_DATA
    assert door.calls == []


def test_with_no_customer_name_list_nothing_goes_to_claude() -> None:
    door = FakeDoor()
    book = MemoryBook()
    ledger = SpendLedger(book, clock=lambda: DEC)

    async def gate() -> ModelGate:
        return ModelGate(ledger, None)

    assert refused(GatedReviewModel(gate, door.opener)) == ReviewSkip.CUSTOMER_DATA
    assert door.calls == []


def test_a_secret_in_the_result_is_never_sent() -> None:
    door = FakeDoor()
    model, _ = reviewer(door)
    leaked = (*PARTS, PromptPart("The key is sk-ant-" + "x" * 30, DataClass.INTERNAL))
    assert refused(model, leaked) == ReviewSkip.SECRET
    assert door.calls == []


def test_the_board_reviews_cap_or_the_total_says_no_budget() -> None:
    door = FakeDoor()
    caps = {Use.HEADS: 1, Use.CODE_REVIEW: 1, Use.COMPUTER_USE: 1, Use.BOARD_CHAT: 1, Use.BOARD_REVIEW: 0}
    model, _ = reviewer(door, caps=caps)
    assert refused(model) == ReviewSkip.NO_BUDGET
    total = dict.fromkeys(caps, 100)
    book = MemoryBook()
    ledger = SpendLedger(book, caps_usd=total, total_usd=0, clock=lambda: DEC)

    async def gate() -> ModelGate:
        return ModelGate(ledger, FixedNames(KnownNames.empty()))

    assert refused(GatedReviewModel(gate, door.opener)) == ReviewSkip.NO_BUDGET
    assert door.calls == []


def test_a_model_the_gate_will_not_price_says_no_model() -> None:
    door = FakeDoor()
    unpriced = ModelEntry(ModelLevel.SONNET, "claude-unpriced", cloud=True, price=None)
    model, _ = reviewer(door, entry=unpriced)
    assert refused(model) == ReviewSkip.NO_MODEL
    assert door.calls == []


def test_claude_out_of_reach_is_unreachable_and_nothing_is_counted() -> None:
    door = FakeDoor(fail=True)
    model, book = reviewer(door)
    assert refused(model) == ReviewSkip.UNREACHABLE
    assert asyncio.run(book.spent(Use.BOARD_REVIEW, "2026-12")) == 0


def test_a_declined_answer_says_so_and_is_still_counted() -> None:
    door = FakeDoor(
        ClaudeReply(text="", stop_reason="refusal", input_tokens=10, output_tokens=1, cache_read_tokens=0,
                    cache_write_5m_tokens=0, cache_write_1h_tokens=0)
    )  # fmt: skip
    model, book = reviewer(door)
    reply = asyncio.run(model.ask(RULES, PARTS))
    assert reply.declined
    assert asyncio.run(book.spent(Use.BOARD_REVIEW, "2026-12")) > 0


def test_the_boards_own_version_goes_through_the_same_gate_only_with_a_longer_answer() -> None:
    door = FakeDoor()
    model, _ = reviewer(door)
    assert asyncio.run(model.write(RULES, PARTS)).cost_micro > 0
    [call] = door.calls
    assert call["max_tokens"] == MAX_FIX_TOKENS
    assert call["effort"] == "low"
    secret = [*PARTS, PromptPart("A customer's words.", DataClass.CUSTOMER_PII)]
    with pytest.raises(ReviewRefused):
        asyncio.run(model.write(RULES, secret))
    capped, _ = reviewer(door, caps={Use.BOARD_REVIEW: 0})
    with pytest.raises(ReviewRefused):
        asyncio.run(capped.write(RULES, PARTS))
    assert len(door.calls) == 1  # neither left
