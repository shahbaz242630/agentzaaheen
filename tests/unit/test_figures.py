"""Figures are compared as what they are: a date, a time, an identifier, a number (2 Jan 2027)."""

from __future__ import annotations

import time

import pytest

from agentzaaheen.core.runner.figures import NewFigures, new_figures

NONE = NewFigures()


@pytest.mark.parametrize(
    ("said", "shown"),
    [
        ("Main is at 4abc12d.", "Its newest commit is 4abc12d."),
        ("Fixes GHSA-ab12-cd34-ef56.", "(ghsa) GHSA-ab12-cd34-ef56"),
        ("1200 visits, 99.5% up, USD 19", "1,200 visits, 99.50% up, $19.00"),
        ("415 ms, 6.4GB, v2.1, 24 hours, 1st", "415ms, 6.4 GB, 2.1, (24h), 1"),
        ("On 2026-12-31, in Dec 2026 and on 31 Dec", "December 31, 2026"),
        ("On 31st December 2026", "2026-12-31T14:20:10"),
        ("On 2026-12-31", "On 31 Dec, in the year 2026"),
        ("In 2026", "2026-12-31"),
        ("Between 14:20-14:35 UTC, so 2:20 PM", "14:20:10 and 14:35"),
        ("from 2.3.1 to 2.3.4", "2.3.1, 2.3.4"),
        ("1. First [3]\n2. Then [1, 2]", ""),
        ("12k visits and 5M rows", "12K visits, 5m rows and 5M"),
        ("It is well.", ""),
    ],
)  # fmt: skip
def test_what_was_shown_is_known_however_it_is_written(said: str, shown: str) -> None:
    assert new_figures(said, shown) == NONE
    assert not new_figures(said, shown)


@pytest.mark.parametrize(
    ("said", "shown", "new"),
    [
        # An identifier is never its digits, either way.
        ("It is at 4abc12d.", "4 of 12", NewFigures(identifiers=1)),
        ("4 of 12", "It is at 4abc12d.", NewFigures(numbers=2)),
        ("It is at 4abc12d.", "It is at 4abc12e.", NewFigures(identifiers=1)),
        ("GHSA-ab12-cd34-ef57", "GHSA-ab12-cd34-ef56", NewFigures(identifiers=1)),
        ("CVE-2026-12", "2026 and 12", NewFigures(identifiers=1)),
        ("12k visits", "12 visits", NewFigures(numbers=1)),
        ("5M rows", "5 rows", NewFigures(numbers=1)),
        # The parts of a date or a time are no numbers, and two dates make no third.
        ("12 orders", "2026-12-31 at 12:12", NewFigures(numbers=1)),
        ("2026-12-30", "2026-12-31 and 2026-11-30", NewFigures(dates=1)),
        ("2026-12-31", "2026, 12, 31", NewFigures(dates=1)),
        ("31 Dec 2025", "2026-12-31", NewFigures(dates=1)),
        ("Dec 31, 2025", "31 Dec, 2026", NewFigures(dates=1)),
        ("in May 2026", "2026-12-05", NewFigures(dates=1)),
        ("at 14:21", "14:20 and 12:44", NewFigures(times=1)),
        ("at 2:20 AM", "14:20", NewFigures(times=1)),
        ("at 12:05 am", "12:05", NewFigures(times=1)),
        ("at 14:20:11", "14:20", NewFigures(times=1)),
        # Nothing is worked out.
        ("The other 8 are open.", "9 are open.", NewFigures(numbers=1)),
        ("USD 20 and 41%, twice 41%", "USD 19 and 40%", NewFigures(numbers=2)),
        ("4.1.9", "4.1 and 9", NewFigures(numbers=1)),
        ("Marketing 5, mayor 6", "March 5, May 6", NewFigures(numbers=2)),
    ],
)
def test_what_was_not_shown_is_new_and_counted_by_kind(said: str, shown: str, new: NewFigures) -> None:
    assert new_figures(said, shown) == new


@pytest.mark.parametrize(
    "odd",
    [
        "7", "x7", "7x7", "_7_", "7_8", "#7", "$7", "7%", "-7", "7-", "(7)", "7/8", "16:7", "25:70",
        "1:2:3:4", "2026-13-01", "2026-02-77", "2026-12-311", "2026-12-31x7", "2026-12-7",
        "14:20x7", "14:207", "Jan 77",
        "Jan 7x8", "77 Jan", "7Jan", "Jan7", "7,8", "7.8.9", "7,,8", "7.a8",
        "é7é", "AB-7", "AB-", "A-7", "\u0667",
    ],
)  # fmt: skip
def test_no_digit_is_ever_passed_over(odd: str) -> None:
    assert new_figures(f"It is {odd} now.", "") or not any(c.isdigit() for c in odd)


def test_a_long_odd_text_is_read_quickly() -> None:
    started = time.monotonic()
    for odd in ("a" * 40_000, "7a" * 20_000, "7," * 20_000, "A-" * 20_000, "Jan " * 10_000, "7 " * 20_000):
        new_figures(odd, odd)
    assert time.monotonic() - started < 2


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("Revenue is 5 million", "5 alerts"),
        ("12 thousand users", "12 checks"),
        ("5 M users", "5 alerts"),
        ("5 bn users", "5 alerts"),
        ("637 users", "commit 5edc637"),
    ],
)
def test_a_large_number_never_passes_as_the_small_one_in_it(text: str, shown: str) -> None:
    assert new_figures(text, shown)


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("**1.** Fix it\n- 2. Test it\n### 3. Ship it", ""),
        ("(1) Fix it (2) Test it", ""),
        ("Step 1: fix it", ""),
        ("12,000 users", "12k users"),
        ("12k users", "12,000 users"),
        ("30 December 2026", "30-31 December 2026"),
        ("31 December 2026", "30 and 31 December 2026"),
        ("31 December 2026", "31/12/2026"),
        ("at 3 pm", "at 15:00"),
        ("at 15:00", "at 3 pm"),
        ("1200 users", "1 200 users"),
        ("150 requests", "150req/s"),
        ("45 minutes", "45minutes"),
        ("PR #116", "PR-116"),
        ("20 AED", "AED-20"),
    ],
)
def test_an_honest_figure_written_another_way_passes(text: str, shown: str) -> None:
    assert not new_figures(text, shown)


def test_many_blank_lines_are_read_fast() -> None:
    began = time.perf_counter()
    new_figures("\n" * 20_000 + "1", "1")
    assert time.perf_counter() - began < 1


def test_capitals_in_parts_with_no_digit_are_no_figure() -> None:
    assert new_figures("The key is READ-ONLY.", "") == NONE
    assert new_figures("It is ISO-27001.", "It is READ-ONLY.") == NewFigures(identifiers=1)
