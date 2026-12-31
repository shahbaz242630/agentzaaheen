"""Whether a sentence speaks of a planned thing by its whole name, whatever the product."""

from __future__ import annotations

import time

import pytest

from agentzaaheen.core.llm_gateway.scout_planned import PlannedName


def said(name: str, text: str) -> str:
    return PlannedName(name).said_in(text)


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("Guest Follow-up", "It handles bookings, guest follow-ups, and can eventually manage calls."),
        ("Guest Follow-up", "Automates bookings, guest followup and more."),
        ("Guest Follow-up", "No more hassle: guest follow-ups are sent for you."),
        ("Guest Follow-up", "Without effort, guest follow-ups run at night."),
        ("Phone Reception", "It automates tasks like booking and phone reception."),
        ("Shared Lists", "Keep a SHARED LIST with your family; more is coming soon."),
        ("Shared Lists", "It now has shared lists. Voice will come later."),
        ("Shared Lists", "It will remind you with shared lists."),  # "will" is said of things that work
        ("Tours & Tickets", "Sells tours and tickets."),
        ("Party Boxes", "Pack a party box."),
        ("Calendar", "Calendars: every date in one place"),
        ("音声メモ機能", "家族のための音声メモ機能を提供します。"),
    ],
)
def test_the_whole_name_said_as_working(name: str, text: str) -> None:
    assert said(name, text) == "works"


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("Shared lists", "Shared lists are coming soon."),
        ("Shared lists", "It does not offer shared lists."),
        ("Shared lists", "It doesn't have shared lists yet."),
        ("Shared lists", "Homes without shared lists buy twice."),
        ("Shared lists", "It has basic shared lists."),
        ("Guest Follow-up", "It follows up your guests while you sleep."),  # the words, in another order
        ("Guest Follow-up", "Following up with guests is done for you."),
    ],
)
def test_a_text_that_leaves_doubt_is_only_a_maybe(name: str, text: str) -> None:
    assert said(name, text) == "maybe"


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("Calendar", "It reads your calendar."),  # a common word: it may be another thing, that works
        ("Advanced reports", "It makes reports."),  # the basic one is live
        ("Mobile app: offline maps", "Trip is a mobile app for walkers."),  # the area is not what is planned
        ("Shared lists", "Lists of shared flats."),
        ("Shared lists", "It is shared, lists everything."),
        ("", "Anything."),
    ],
)
def test_another_thing_is_not_it(name: str, text: str) -> None:
    assert said(name, text) == "no"


def test_names_that_differ_only_in_spelling_have_one_key() -> None:
    assert PlannedName("The Guest Follow-ups").key == PlannedName("guest followup").key
    assert PlannedName("Movies").key == PlannedName("movie").key


@pytest.mark.parametrize("piece", ["a ", "a a a ", "soon ", ", ", "shared ", "'", "a'", ".", "not a "])
def test_hostile_text_is_read_in_a_short_time(piece: str) -> None:
    began = time.perf_counter()
    for name in ("shared lists", "a a a a", piece * 40):
        said(name, (piece * 3000)[:3000])
    assert time.perf_counter() - began < 5
