"""Code can tell a planned thing said to work from one said to be planned, whatever the product."""

from __future__ import annotations

import time

import pytest

from agentzaaheen.core.llm_gateway.scout_planned import name_key, names_it, says_it_works


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("Guest Follow-up", "It handles bookings, guest follow-ups, and can eventually manage calls."),
        ("Guest Follow-up", "Automates bookings, guest followup and more."),
        ("Guest Follow-up", "It follows up your guests while you sleep."),
        ("Guest Follow-up", "Following up with guests is done for you."),
        ("Phone Reception", "It automates tasks like booking and phone reception."),
        ("Shared Lists", "Keep a SHARED LIST with your family; more is coming soon."),
        ("Shared Lists", "It now has shared lists. Voice will come later."),
        ("Shared Lists", "It is not only shared lists."),
        ("Shared Lists", "It sorts mail as soon as it lands, with shared lists."),
        ("Shared Lists", "Future-proof shared lists."),
        ("Shared Lists", "Shared lists today, with voice coming soon."),
        ("Shared Lists", "It offers shared lists, and will add voice notes."),
        ("Tours & Tickets", "Sells tours and tickets."),
        ("Party Boxes", "Pack a party box."),
    ],
)
def test_a_planned_thing_said_to_work_is_found(name: str, text: str) -> None:
    assert names_it(name, text)
    assert says_it_works(name, text)


@pytest.mark.parametrize(
    "text",
    [
        "Shared lists are coming soon.",
        "Shared lists, voice notes and maps are coming later this year.",
        "Shared lists, which will arrive in spring, are for families.",
        "Shared lists, which will help big families.",
        "Shared lists and maps are planned for 2031.",
        "Shared lists (coming soon)",
        "Coming later: maps and shared lists.",
        "It will offer shared lists.",
        "It plans to add shared lists.",
        "It does not offer shared lists.",
        "It doesn't have shared lists yet.",
        "It has basic shared lists.",
        "No shared lists.",
    ],
)
def test_a_text_that_says_it_is_planned_is_fine(text: str) -> None:
    assert names_it("Shared lists", text)
    assert not says_it_works("Shared lists", text)


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("Calendar", "It reads your calendar."),  # a common word: it may be another thing, that works
        ("Advanced reports", "It makes reports."),  # the basic one is live
        ("Shared lists", "Lists of shared flats."),
        ("Shared lists", "It is shared, lists everything."),
        ("Pay by phone", "Pay the bill, then phone by noon tomorrow or the day after."),
        ("", "Anything."),
        ("Coming soon", "Coming soon"),
    ],
)
def test_another_thing_is_not_it(name: str, text: str) -> None:
    assert not says_it_works(name, text)


def test_a_single_word_counts_only_alone() -> None:
    assert names_it("Calendar", "Calendars: every date in one place")
    assert not names_it("Calendar", "Reads your calendar")


def test_in_a_roles_reason_will_tells_what_the_agent_does() -> None:
    text = "The agent will write about shared lists."
    assert not says_it_works("Shared lists", text)
    assert says_it_works("Shared lists", text, will_is_later=False)


def test_names_that_differ_only_in_spelling_have_one_key() -> None:
    assert (
        name_key("The Guest Follow-ups") == name_key("guest followup") == name_key("Guest follow up (soon)")
    )
    assert name_key("Movies") == name_key("movie")


@pytest.mark.parametrize(
    "piece", ["a ", "a a a ", "soon ", ", ", "shared ", "will ", "'", "a'", ".", "not a "]
)
def test_hostile_text_is_read_in_a_short_time(piece: str) -> None:
    began = time.perf_counter()
    for name in ("shared lists", "a a a a", piece * 40):
        says_it_works(name, (piece * 3000)[:3000])
    assert time.perf_counter() - began < 5
