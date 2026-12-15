"""An agent's notes about its tasks (ADR-049 slice a): the words, the store's guard, the page's link.

No database here: what each note says, that only an agent's own note can be kept by
``Board.add_work_note``, and that the board route names a note's task. The posting itself
(leak check, turn limit, audit) is in ``tests/integration/test_work_notes.py``.
"""

from __future__ import annotations

import asyncio
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.runner import blocked_text, finished_text, started_text
from agentzaaheen.core.runner.work_posts import MAX_TASK_SHOWN
from agentzaaheen.core.store import Board, BoardKind, BoardMessage
from tests.fixtures.principals import OWNER
from tests.unit.test_board_messages import AGENT, EVA, NOW, TENANT, FakeBoard, client, message


def test_the_started_note_shows_the_tasks_first_line_cut_short() -> None:
    assert (
        started_text("Research", "  Find status pages.\nMore detail.")
        == "Research started: Find status pages."
    )
    assert started_text("Research", "\n\n") == "Research started: a task"
    long = started_text("Research", "word " * 60)
    assert long.endswith("…")
    assert len(long.removeprefix("Research started: ")) == MAX_TASK_SHOWN


def test_the_finished_note_names_its_first_answer() -> None:
    assert finished_text("Research", None, 0) == "Research finished: nothing new found."
    assert finished_text("Research", "Status pages", 1) == "Research finished: Status pages"
    assert finished_text("Research", "Status pages", 3) == "Research finished: Status pages (and 2 more)"
    assert finished_text("Research", None, 1) == "Research finished: 1 answer."
    assert finished_text("Research", None, 2) == "Research finished: 2 answers."


def test_the_blocked_note_says_why_in_plain_words() -> None:
    assert blocked_text("Research", "run.agent_paused") == (
        "Research is blocked: It did not run: this agent is paused. "
        "Resume the agent on the Agents tab, then give the task again."
    )
    assert blocked_text("Research", None).startswith("Research is blocked: Its run broke")
    unknown = blocked_text("Research", "loop.made_up")
    assert "no description" in unknown
    assert unknown.endswith("(code loop.made_up)")  # only an unknown code is named


class _Scope:
    tenant_id = TENANT

    def require_workspace(self) -> UUID:
        return EVA


@pytest.mark.parametrize(
    "change",
    [
        {"author": OWNER.actor, "role": None, "run_id": None},  # a person's message
        {"run_id": None},  # an agent's message names its run
        {"project_id": uuid4()},  # another workspace's
    ],
)
def test_only_an_agents_own_note_in_its_own_workspace_is_kept_here(change: dict[str, object]) -> None:
    note = message("Research started: x.").model_copy(update=change)
    with pytest.raises(ValueError, match=r"kept here|own workspace"):
        asyncio.run(Board(_Scope()).add_work_note(note))  # type: ignore[arg-type]


def test_the_page_names_a_notes_task_so_it_can_open_it() -> None:
    task = uuid4()
    noted = message("Research started: x.").model_copy(update={"task_id": task, "run_id": task})
    plain = message("a note")
    person = BoardMessage(
        id=uuid4(),
        tenant_id=TENANT,
        project_id=EVA,
        author=OWNER.actor,
        kind=BoardKind.DISCUSSION,
        body="from you",
        posted_at=NOW,
        task_id=task,  # never shown for a person's message
    )
    rows = client(FakeBoard([noted, plain, person])).get("/api/workspaces/eva/board").json()["messages"]
    assert [r["task"] for r in rows] == [{"task_id": str(task), "agent_id": str(AGENT)}, None, None]
