"""A local model's answer says what it used, and a run counts it (agent quality review, 21 Dec 2026).

Runs on the local model showed 0 tokens and no model. The model client now reads the counts an
OpenAI-compatible server sends (the last streamed piece, or the one JSON answer) and passes them to
whoever listens in that task; the checked model adds them up for its run. No real network.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence

import httpx

from agentzaaheen.core.net import ModelClient
from agentzaaheen.core.runner import CheckedModel, ShapeRefusal
from agentzaaheen.core.sdk import ModelUsage, usage_of, usage_to, used
from tests.unit.test_net_streamed_answers import SSE, TASK, _chunk

USAGE = {"prompt_tokens": 812, "completion_tokens": 64, "total_tokens": 876}


class Tally:
    def __init__(self) -> None:
        self.counted: list[ModelUsage] = []

    def count(self, usage: ModelUsage) -> None:
        self.counted.append(usage)


def _ask(handler: httpx.MockTransport, tally: Tally | None) -> str:
    async def run() -> str:
        async with ModelClient("http://127.0.0.1:8080", model="gemma", transport=handler) as client:
            if tally is None:
                return await client.chat(TASK, max_tokens=50, temperature=0.2)
            with usage_to(tally):
                return await client.chat(TASK, max_tokens=50, temperature=0.2)

    return asyncio.run(run())


def _stream(*, usage: object = USAGE, model: str = "gemma-4-26b") -> bytes:
    last = {"choices": [], "model": model, "usage": usage}
    return (
        _chunk("Fine.")
        + _chunk(finish="stop")
        + f"data: {json.dumps(last)}\n\n".encode()
        + b"data: [DONE]\n\n"
    )


def test_a_streamed_answer_says_its_tokens_and_model_to_whoever_listens() -> None:
    tally = Tally()
    stream = _stream()
    answer = _ask(httpx.MockTransport(lambda _r: httpx.Response(200, content=stream, headers=SSE)), tally)
    assert answer == "Fine."
    assert tally.counted == [ModelUsage(812, 64, "gemma-4-26b")]


def test_a_stream_without_counts_or_with_nobody_listening_counts_nothing() -> None:
    plain = _chunk("Fine.") + b"data: [DONE]\n\n"
    tally = Tally()
    _ask(httpx.MockTransport(lambda _r: httpx.Response(200, content=plain, headers=SSE)), tally)
    assert tally.counted == []
    # Counts sent but nobody listening: nothing breaks.
    stream = _stream()
    assert (
        _ask(httpx.MockTransport(lambda _r: httpx.Response(200, content=stream, headers=SSE)), None)
        == "Fine."
    )


def test_a_stream_ended_without_its_last_line_break_still_counts() -> None:
    last = {"choices": [], "usage": USAGE}
    stream = _chunk("Fine.") + f"data: {json.dumps(last)}\n\n".encode() + b"data: [DONE]"
    tally = Tally()
    _ask(httpx.MockTransport(lambda _r: httpx.Response(200, content=stream, headers=SSE)), tally)
    assert tally.counted == [ModelUsage(812, 64, None)]


def test_one_json_answer_counts_too() -> None:
    whole = {"choices": [{"message": {"content": "One go."}}], "usage": USAGE, "model": "  local\nmodel "}
    tally = Tally()
    assert _ask(httpx.MockTransport(lambda _r: httpx.Response(200, json=whole)), tally) == "One go."
    assert tally.counted == [ModelUsage(812, 64, "local model")]


def test_odd_counts_are_read_as_none() -> None:
    assert usage_of(["not", "an", "object"]) is None
    assert usage_of({"usage": "lots"}) is None
    assert usage_of({"usage": {"prompt_tokens": -1, "completion_tokens": 3}}) is None
    assert usage_of({"usage": {"prompt_tokens": True, "completion_tokens": 3}}) is None
    assert usage_of({"usage": {"prompt_tokens": 3}}) is None
    assert usage_of({"usage": {"prompt_tokens": 3, "completion_tokens": 0}, "model": 7}) == ModelUsage(3, 0)
    long = usage_of({"usage": {"prompt_tokens": 1, "completion_tokens": 1}, "model": "m" * 500})
    assert long is not None
    assert long.model == "m" * 128


def test_used_with_nobody_listening_does_nothing_and_the_listener_belongs_to_its_block() -> None:
    used(ModelUsage(1, 1))
    tally = Tally()
    with usage_to(tally):
        used(ModelUsage(2, 3, "a"))
    used(ModelUsage(5, 5))
    assert tally.counted == [ModelUsage(2, 3, "a")]


class CountingModel:
    """A model that says its counts for each answer, as the local client does."""

    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)

    async def chat(
        self, messages: Sequence[Mapping[str, str]], *, max_tokens: int, temperature: float
    ) -> str:
        used(ModelUsage(100, 10, "gemma-4-26b" if len(self.replies) > 1 else None))
        return self.replies.pop(0)


class Number:
    def check(self, answer: str) -> int:
        if not answer.isdigit():
            raise ShapeRefusal("test.not_a_number", "a number.")
        return int(answer)


def test_the_checked_model_adds_up_every_try_and_keeps_the_name_it_was_last_told() -> None:
    checked = CheckedModel(CountingModel("seven", "7"), role="tester", run_id="run-1")
    assert asyncio.run(checked.answer(TASK, Number(), max_tokens=10, temperature=0.0)) == 7
    assert (checked.tokens_in, checked.tokens_out, checked.model_name) == (200, 20, "gemma-4-26b")
