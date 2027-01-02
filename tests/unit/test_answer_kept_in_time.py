"""Asking for more never costs a run the answer it had: not by failures, not by time (2 Jan 2027)."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest

from agentzaaheen.core.policy import Budget
from agentzaaheen.core.policy.board import SYSTEM_SEAT
from agentzaaheen.core.runner import tool_loop
from agentzaaheen.core.runner.agent import AgentResult
from agentzaaheen.core.runner.shape import AgentFailedError, CheckedModel
from agentzaaheen.core.runner.tool_loop import MAX_ADDS, ONLY_ADDS, ToolLoopWork
from agentzaaheen.core.sdk import SourceError, SourceErrorCode
from tests.unit.test_sent_back_not_declined import CALL, CodeDoor

LEFT = (
    "```answer\ntitle: One read\nsources: none\nI read one change (GitHub). I have not reviewed the other "
    "changes.\n```"
)


class Model:
    """Says its replies in turn; after them it fails, or takes ``slow`` seconds."""

    def __init__(self, replies: Sequence[str], *, slow: float = 0) -> None:
        self.replies, self.slow, self.asked = list(replies), slow, 0

    async def chat(
        self, messages: Sequence[Mapping[str, str]], *, max_tokens: int, temperature: float
    ) -> str:
        del messages, max_tokens, temperature
        self.asked += 1
        if self.replies:
            return self.replies.pop(0)
        if self.slow:
            await asyncio.sleep(self.slow)
        raise SourceError(SourceErrorCode.UNAVAILABLE, "the model is gone")


def run(model: Model, *, seconds: int = 60) -> AgentResult:
    ticket = SimpleNamespace(
        model=CheckedModel(model, role="code-reviewer", run_id="r"), door=CodeDoor(), pack={}, board=(),
        seat=SYSTEM_SEAT, lessons=(), past=(), facts=None, started_at=datetime(2026, 12, 31, tzinfo=UTC),
        run_id=UUID(int=1),
    )  # fmt: skip
    work = ToolLoopWork(
        "code-reviewer", "Review it.", only_new=True, budget=Budget(steps=6, tokens=1, seconds=seconds)
    )

    async def timed() -> AgentResult:
        async with asyncio.timeout(seconds):
            return await work.run(ticket)  # type: ignore[arg-type]

    return asyncio.run(timed())


def test_a_slow_model_after_a_question_ends_with_the_answer_it_gave() -> None:
    model = Model([CALL, LEFT], slow=30)
    assert run(model, seconds=1).findings[0].title == "One read"


def test_a_model_that_fails_after_a_question_is_not_asked_again() -> None:
    model = Model([CALL, LEFT])
    assert run(model).findings[0].title == "One read"
    assert model.asked == 3


def test_a_kept_answer_rests_only_on_what_was_read_before_it() -> None:
    unread = "```answer\ntitle: No read\nsources: none\nAll changes are fine.\n```"
    found = run(Model([unread, CALL])).findings[0]
    assert found.title == "No read"
    assert "rests on what github.read" not in found.body


def test_a_run_with_no_answer_still_fails() -> None:
    with pytest.raises(AgentFailedError):
        run(Model([CALL]))


def test_an_answer_that_comes_late_is_taken_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tool_loop, "ASK_UNTIL", -1.0)
    model = Model([CALL, LEFT])
    assert run(model).findings[0].title == "One read"
    assert model.asked == 2


def test_at_most_two_questions_only_add_something() -> None:
    assert MAX_ADDS == 2
    assert {"left_out", "change", "passed_on", "one_voice", "numbers"} < ONLY_ADDS
