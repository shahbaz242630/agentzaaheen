"""A model is never offered a read tool with nothing behind it, and a side note never costs an answer."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest

from agentzaaheen.core.policy import AgentPolicy, Budget, ProjectPolicy, RunState
from agentzaaheen.core.runner.door import DoorChecks, ToolDoor
from agentzaaheen.core.sdk import DataClass, ToolLevel, ToolSpec
from tests.unit.test_log_door_lines import lines
from tests.unit.test_source_prices import TeamDoor, run

NOW = datetime(2026, 12, 30, tzinfo=UTC)
ANSWER = "```answer\ntitle: A review\nsources: none\n{board}The change is sound.\n```"


def _spec(name: str, level: ToolLevel = ToolLevel.READ) -> ToolSpec:
    return ToolSpec(
        name=name, level=level, output_data_class=DataClass.INTERNAL, description=f"The {name} tool.",
        target_kind=None if level is ToolLevel.READ else "note",
    )  # fmt: skip


async def _runs(_args: object, _target: object) -> str:
    return "an answer"


def test_the_door_offers_reads_that_run_and_every_draft() -> None:
    names = frozenset({"a.read", "b.read", "c.draft"})
    budget, project = Budget(steps=1, tokens=1, seconds=1), UUID(int=2)
    door = ToolDoor(
        SimpleNamespace(scoped=lambda t: SimpleNamespace(tenant_id=t)),  # type: ignore[arg-type]  # nothing is asked here
        UUID(int=1),
        state=RunState(run_id=UUID(int=3), agent="a", project_id=project, started_at=NOW),
        agent=AgentPolicy(agent="a", tools=names, ceiling=ToolLevel.DRAFT, budget=budget),
        project=ProjectPolicy(project_id=project, ceiling=ToolLevel.DRAFT),
        specs={n: _spec(n, ToolLevel.DRAFT if n.endswith("draft") else ToolLevel.READ) for n in names},
        runs={"b.read": _runs},
        checks=DoorChecks(),
        names=None,
        clock=lambda: NOW,
    )
    assert [t.name for t in door.tools] == ["b.read", "c.draft"]
    assert door.cannot_run == ("a.read",)


class HalfDoor(TeamDoor):
    """A run whose card also names a tool that has nothing behind it here."""

    cannot_run = ("uptime.read",)


def test_a_model_that_asks_for_it_anyway_is_told_and_the_finding_says_it_was_not_checked() -> None:
    call = "```tool\nname: {}\nargs: {{}}\n```"
    done = ANSWER.format(board="")
    result, model = run([call.format("uptime.read"), call.format("findings.read"), done], HalfDoor(), "Look.")
    assert any("uptime.read cannot be used in this run" in said for said in model.told)
    assert "It could not use uptime.read in this run: not checked." in result.findings[0].body


@pytest.mark.parametrize(
    ("board", "posted"),
    [
        ("board: board: the heads should look\n", ["the heads should look"]),
        ("board: reply 9: yes\n", []),
        (f"board: {'x' * 1001}\n", []),
    ],
)
def test_a_finished_answer_is_never_lost_for_its_note(
    board: str, posted: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    """The model writes it once and is never asked again: a second reply would fail this test."""
    result, _ = run(
        ["```tool\nname: findings.read\nargs: {}\n```", ANSWER.format(board=board)], TeamDoor(), "Review it."
    )
    assert result.findings[0].body.startswith("The change is sound.")
    assert [m.body for m in result.messages] == posted
    assert len(lines(capsys, "agent_note_changed")) == 1
