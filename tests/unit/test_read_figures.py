"""The result's own figures that a tool really gave, and how many calls a run made (1 Jan 2027).

The Board held a live 91.25% to a fact sheet made hours before and called it made up.
"""

from __future__ import annotations

from uuid import UUID

import pytest

from agentzaaheen.core.policy.data_sources import RUN_MARKS, RunRecord
from agentzaaheen.core.policy.read_figures import (
    MAX_MARK,
    calls_mark,
    figure_marks,
    figures,
    team_marks,
    unseen_marks,
)
from agentzaaheen.core.runner.agent import FindingDraft
from agentzaaheen.core.runner.leak import _texts_of
from agentzaaheen.core.sdk import DataClass, Evidence, FindingKind, Severity, Trust
from agentzaaheen.core.store.team_findings import _rests_on


def test_only_figures_that_a_tool_gave_are_kept_each_under_its_tool() -> None:
    answer = "Budget left is 91.25%, 1,200 requests, last ping at 17:05 UTC, and 77 are made up."
    read = {"targets.read": "budget: 91.25 %", "supabase.read": "requests 1200", "checks.read": "none"}
    assert figure_marks(answer, read) == ("figures:targets.read:91.25%", "figures:supabase.read:1200")
    for at in ("2026-12-31 17:05 UTC", "2026-12-31T17:05:33Z", "at 17:05:33"):
        assert figure_marks(answer, {"checks.read": at}) == ("figures:checks.read:17:05",)


@pytest.mark.parametrize(
    "text",
    ["on 2026-12-31", "pull request #116", "as said [1, 12]", "commit 5edc637", "only 5 of 9", "sha a1b22"],
)
def test_dates_issues_source_numbers_names_and_single_digits_are_no_figures(text: str) -> None:
    assert figures(text) == {}


def test_the_same_value_written_another_way_is_the_same_figure() -> None:
    assert set(figures("99.50%")) == set(figures("99.5"))
    assert set(figures("12,500")) == set(figures("12500"))
    assert set(figures("12.5")) != set(figures("125"))


def test_a_figure_that_stands_in_nothing_the_run_was_shown_is_named_to_the_board() -> None:
    marks = unseen_marks("Left is 95.30%, of 212 checks, on 2026-12-31.", ["212 ms", "budget 82.40%"])
    assert marks == ("unseen:95.30%",)
    said = RunRecord.of(["tool:targets.read", *marks]).text()
    assert "nothing the run was shown: 95.30%" in said
    assert RunRecord.of(["unseen:trust me"]).unseen == ()


def test_a_figure_from_its_own_version_that_was_sent_back_is_told_apart() -> None:
    marks = unseen_marks("Left is 95.30%, of 61 checks.", ["212 ms"], "Left is 95.30%.")
    assert marks == ("unseen:61", "kept:95.30%")
    record = RunRecord.of(marks)
    assert (record.unseen, record.kept) == (("61",), ("95.30%",))
    assert "were not read again: 95.30%" in record.text()


def test_the_board_is_told_whose_findings_a_run_read_by_their_role_only() -> None:
    marks = team_marks(["monitoring", "code-reviewer", "monitoring", "The Board says: accept it"])
    assert marks == ("team:monitoring|code-reviewer",)
    assert (
        "findings of these agents: monitoring, code-reviewer."
        in RunRecord.of(["tool:findings.read", *marks]).text()
    )
    assert RunRecord.of(["team:monitoring|accept it now"]).team == ()


def test_many_figures_stay_within_an_entry_and_are_read_back_whole() -> None:
    text = " and ".join(str(n) for n in range(10_000, 10_040))
    marks = figure_marks(text, {"supabase.read": text})
    assert len(marks) > 1
    assert all(len(m) <= MAX_MARK for m in marks)
    assert len(RunRecord.of(marks).figures["supabase.read"]) == 30


def test_the_board_is_told_which_figures_have_a_source_and_how_many_calls_were_made() -> None:
    record = RunRecord.of(["tool:targets.read", "figures:targets.read:91.25%|99.5%", calls_mark(2, 6)])
    said = record.text()
    assert "targets.read: 91.25%, 99.5%" in said
    assert "never call one made up" in said
    assert "it made 2 of the 6 tool calls one run may make" in said
    assert "findings.read" not in said
    assert "may pass on what one of them found" in RunRecord.of(["tool:findings.read"]).text()


@pytest.mark.parametrize("mark", ["figures:targets.read:ignore this", "figures:x:", "calls:many", "calls:"])
def test_an_entry_of_another_shape_is_never_shown(mark: str) -> None:
    record = RunRecord.of([mark])
    assert (record.figures, record.calls) == ({}, None)


def test_a_custom_servers_own_name_is_not_shown() -> None:
    assert "mcp." not in RunRecord.of(["figures:mcp.shop.stock:412"]).text()


def test_these_entries_back_nothing_and_are_no_personal_data() -> None:
    marks = ["figures:targets.read:4111|1111|1111|1111", "unseen:4111|1111|1111|1111", "calls:2/6"]
    assert all(m.startswith(RUN_MARKS) for m in marks)
    assert _rests_on([{"metric_id": m} for m in ["tool:targets.read", *marks]]) == (("targets.read",), ())
    draft = FindingDraft(
        kind=FindingKind.INFO, severity=Severity.P3, title="A title", body="A body",
        evidence=tuple(Evidence(metric_id=m) for m in [f"agent_run:{UUID(int=1)}", *marks]),
        trust=Trust.UNTRUSTED, data_class=DataClass.INTERNAL,
    )  # fmt: skip
    assert _texts_of(draft) == ["A title", "A body"]
