"""The morning briefing always fits, keeps the most serious lines and says how many more there are."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agentzaaheen.core.api.summary import (
    LINE_BYTES,
    MAX_MESSAGE_BYTES,
    DailySummary,
    briefing,
    short_briefing,
)
from agentzaaheen.core.api.views import Health

NOW = datetime(2026, 12, 31, 5, 0, tzinfo=UTC)


def day(name: str, n: int, health: Health = Health.OK) -> DailySummary:
    return DailySummary(
        workspace=f"p{n}", name=name, day=NOW.date(), made_at=NOW, window_start=NOW, health=health,
        unread=(), sources=(), sample_left_out=(), changes=(),
    )  # fmt: skip


def made(summaries: list[DailySummary], **lines: list[str]) -> tuple[str, ...]:
    _, said = briefing(summaries, day=date(2026, 12, 31), local_time="07:00", late=True, **lines)  # type: ignore[arg-type]
    return said


def size(said: tuple[str, ...]) -> int:
    return len("\n".join(said).encode())


LINES = st.lists(st.sampled_from(["short", "x" * 300, "\u0645" * 900, "\U0001f469 " * 200]), max_size=40)


@given(LINES, LINES, LINES, LINES, st.integers(0, 40), st.sampled_from(["Shop", "\u0645" * 80, "A" * 80]))
def test_it_fits_whatever_there_is_to_say(
    stops: list[str], backends: list[str], keys: list[str], claude: list[str], projects: int, name: str
) -> None:
    board = {f"p{n}": "it decided " + "a lot " * 100 for n in range(projects)}
    _, said = briefing(
        [day(name, n) for n in range(projects)], day=date(2026, 12, 31), local_time="07:00", late=True,
        stops=stops, backends=backends, keys=keys, claude=claude, board=board,
    )  # fmt: skip
    assert size(said) <= MAX_MESSAGE_BYTES
    assert said[-1] == "Details on the dashboard."
    for lines in (stops, backends, keys, claude):
        if lines:  # the first of each kind is always there, whole or cut
            assert any(line[:60] == lines[0].rstrip()[:60] for line in said)


@pytest.mark.parametrize("many", [10, 25, 60])
def test_what_does_not_fit_is_counted_and_the_first_lines_are_kept(many: int) -> None:
    backends = [f"Project number {n}: its Supabase backend is paused {'.' * 150}" for n in range(many)]
    said = made([day("Shop", 1, Health.ALERT)], backends=backends, keys=["Key ends in 3 days"])
    shown = [line for line in said if line.startswith("Project number")]
    assert shown == backends[: len(shown)]
    rest = many - len(shown)
    assert (f"... and {rest} more about backends." in said) is (rest > 0)
    assert "Key ends in 3 days" in said
    assert any(line.startswith("Shop: ") for line in said)


def test_a_line_that_names_very_many_projects_is_cut_not_the_lines_after_it() -> None:
    long = "Switched off by an update: Supabase is not read for " + ", ".join(f"Shop {n}" for n in range(300))
    said = made([], stops=[long, "Stop switch ON: all agents stopped."])
    cut = next(line for line in said if line.startswith("Switched off"))
    assert len(cut.encode()) <= LINE_BYTES
    assert cut.endswith("\u2026")
    assert "Stop switch ON: all agents stopped." in said


def test_the_short_one_says_where_to_read_it() -> None:
    assert short_briefing("Agent Zaaheen briefing, Thu 31 Dec")[-1] == "Read it on the dashboard."
