"""A line that names the agent that found it says what the team found: nothing more is asked (2 Jan 2027)."""

from __future__ import annotations

import pytest

from agentzaaheen.core.runner.tool_loop import FINDINGS_READ, Answer, ToolLoopWork
from tests.unit.test_passed_on import DISK, TEXT, shown

TASK = "Check the team's findings are true and complete."


@pytest.mark.parametrize("body", [TEXT, f"- {DISK} (cost-watcher, 2027-01-02)."])
def test_a_named_finder_is_enough(body: str) -> None:
    work = ToolLoopWork("head-of-operations", TASK)
    answers = [_answer(body)]
    assert not work._team_untold(answers, [FINDINGS_READ], shown())
    assert work._team_untold([_answer(f"- {DISK} (someone-else, 2027-01-02).")], [FINDINGS_READ], shown())


def _answer(body: str) -> Answer:
    return Answer("Daily summary", (), body)
