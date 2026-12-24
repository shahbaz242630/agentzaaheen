"""Checkpoint 3: an answer in the wrong shape goes back with the reason, at most twice (F11 slice 2)."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence

import pytest

from agentzaaheen.core.runner import (
    MAX_RETRIES,
    NEEDS_A_LOOK,
    AgentFailedError,
    CheckedModel,
    NeedsALookError,
    ShapeRefusal,
)
from agentzaaheen.core.runner.shape import CUT_OFF, refusal_words
from agentzaaheen.core.sdk import ModelUsage, used


class Model:
    """Answers in turn from ``replies`` (the last one again when they run out); keeps what it was sent."""

    def __init__(self, *replies: str) -> None:
        self.replies = replies
        self.sent: list[list[dict[str, str]]] = []

    async def chat(
        self, messages: Sequence[Mapping[str, str]], *, max_tokens: int, temperature: float
    ) -> str:
        self.sent.append([dict(m) for m in messages])
        return self.replies[min(len(self.sent), len(self.replies)) - 1]


class Number:
    """A shape: a whole number, or refused."""

    def check(self, answer: str) -> int:
        if not answer.strip().isdigit():
            raise ShapeRefusal("test.not_a_number", "it must be a whole number and nothing else.")
        return int(answer)


ASK = [{"role": "system", "content": "Count."}, {"role": "user", "content": "How many?"}]


def answer(model: Model, checked: CheckedModel | None = None) -> int:
    door = checked or CheckedModel(model, role="tester", run_id="run-1")
    return asyncio.run(door.answer(ASK, Number(), max_tokens=10, temperature=0.0))


def test_a_good_first_answer_is_one_try() -> None:
    model = Model("7")
    door = CheckedModel(model, role="tester", run_id="run-1")
    assert answer(model, door) == 7
    assert door.attempts == 1
    assert model.sent == [ASK]


class JsonNumber(Number):
    """The same shape, with a schema a server can be held to."""

    schema: Mapping[str, object] = {"type": "integer"}  # never changed


class SchemaModel(Model):
    """A model whose server can be held to a schema."""

    def __init__(self, *replies: str) -> None:
        super().__init__(*replies)
        self.held_to: list[Mapping[str, object]] = []

    async def chat_json(
        self,
        messages: Sequence[Mapping[str, str]],
        schema: Mapping[str, object],
        *,
        max_tokens: int,
        temperature: float,
    ) -> str:
        self.held_to.append(schema)
        return await self.chat(messages, max_tokens=max_tokens, temperature=temperature)


@pytest.mark.parametrize(
    ("model", "shape", "held"),
    [
        (SchemaModel("no", "7"), JsonNumber(), 2),  # each try, and code still checks the answer
        (SchemaModel("no", "7"), Number(), 0),
        (Model("no", "7"), JsonNumber(), 0),
    ],
)
def test_a_server_is_held_to_a_shapes_schema_where_both_have_one(
    model: Model, shape: Number, held: int
) -> None:
    door = CheckedModel(model, role="tester", run_id="run-1")
    assert asyncio.run(door.answer(ASK, shape, max_tokens=10, temperature=0.0)) == 7
    assert len(getattr(model, "held_to", [])) == held
    assert door.attempts == 2


def test_a_refused_answer_goes_back_with_its_reason_and_the_next_is_kept() -> None:
    model = Model("seven", "7")
    door = CheckedModel(model, role="tester", run_id="run-1")
    assert answer(model, door) == 7
    assert door.attempts == 2
    again = model.sent[1]
    assert again[:2] == ASK  # the same rules and task, never shortened
    assert again[2] == {"role": "assistant", "content": "seven"}
    assert again[3]["role"] == "user"
    assert "it must be a whole number and nothing else." in again[3]["content"]


def test_after_two_more_refusals_it_needs_a_look_and_nothing_is_guessed() -> None:
    model = Model("seven")
    door = CheckedModel(model, role="tester", run_id="run-1")
    with pytest.raises(NeedsALookError) as caught:
        answer(model, door)
    assert len(model.sent) == door.attempts == 1 + MAX_RETRIES == 3
    assert (caught.value.code, caught.value.last) == (NEEDS_A_LOOK, "test.not_a_number")
    assert isinstance(caught.value, AgentFailedError)  # the runner saves its code on the run


def test_a_refusal_code_that_is_not_a_code_is_never_stored_as_one() -> None:
    assert ShapeRefusal("Not A Code!", "x").code == "shape.refused"
    assert ShapeRefusal("a" * 70, "x").code == "shape.refused"
    assert ShapeRefusal("scout.not_json", "x").code == "scout.not_json"


class CountingModel(Model):
    """A model whose server says how many tokens each answer took."""

    def __init__(self, *replies: str, tokens: Sequence[int]) -> None:
        super().__init__(*replies)
        self.tokens = tokens

    async def chat(
        self, messages: Sequence[Mapping[str, str]], *, max_tokens: int, temperature: float
    ) -> str:
        text = await super().chat(messages, max_tokens=max_tokens, temperature=temperature)
        used(ModelUsage(tokens_in=5, tokens_out=self.tokens[len(self.sent) - 1], model=None))
        return text


def test_an_answer_cut_off_at_its_limit_is_told_so_and_not_sent_back_whole() -> None:
    model = CountingModel("x" * 5_000, "seven", "7", tokens=(10, 3, 1))  # the limit is 10
    door = CheckedModel(model, role="tester", run_id="run-1")
    assert answer(model, door) == 7
    half, told = model.sent[1][2:]
    assert half["content"].startswith("xxx")
    assert len(half["content"]) < 500
    assert "too long" in told["content"]
    assert "whole number" not in told["content"]
    assert "whole number" in model.sent[2][-1]["content"]  # each try is judged by its own length
    assert door.last_refusal == "test.not_a_number"


def test_a_run_that_only_wrote_cut_off_answers_says_so() -> None:
    model = CountingModel("seven", tokens=(10, 10, 10))
    door = CheckedModel(model, role="tester", run_id="run-1")
    with pytest.raises(NeedsALookError) as caught:
        answer(model, door)
    assert caught.value.last == CUT_OFF
    assert refusal_words(CUT_OFF) == "it was too long and its end was cut off"


def test_a_good_answer_that_just_fits_is_kept() -> None:
    assert answer(CountingModel("7", tokens=(10,))) == 7
