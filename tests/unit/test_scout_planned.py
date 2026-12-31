"""Whether a text may speak of a planned thing: found on purpose too often rather than too seldom."""

from __future__ import annotations

import time

import pytest

from agentzaaheen.core.llm_gateway.scout_planned import PlannedThing, says_to_come


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("Guest Follow-up", "It handles bookings, guest follow-ups and more."),
        ("Guest Follow-up", "Automates bookings and guest followup."),
        ("Guest Follow-up", "It follows up your guests while you sleep."),
        ("Tours & Tickets", "Sells tickets for tours."),
        ("Party Boxes", "Pack a party box."),
        ("Online booking", "Books appointments online."),
        ("Calendar", "It reads your calendar."),  # one word is enough
        ("Kalender", "Mit Kalenderansicht für die Familie."),
        ("カレンダー", "支出をカレンダーで毎日確認できます。"),
        ("语音通话", "目前不支持语音通话。"),
        ("달력", "달력으로 지출을 확인합니다."),
        ("ปฏิทิน", "ปฏิทินสำหรับครอบครัว"),
    ],
)
def test_the_name_in_any_order_ending_or_script(name: str, text: str) -> None:
    assert PlannedThing(name).named_in(text)
    assert PlannedThing(name).overlaps(text)


@pytest.mark.parametrize(
    ("line", "text"),
    [
        ("Phone desk | Calls answered, messages taken.", "It can answer calls"),
        ("Bank sync | Your bank statements arrive every night.", "Import bank statements from a file."),
        ("Mahnungen | Mahnungen zu Rechnungen per E-Mail senden.", "Rechnungen per Mail senden."),
        ("記録 | 毎日の支出を音声で記録します。", "家族の支出を音声で記録します。"),
    ],
)
def test_two_telling_words_of_the_description(line: str, text: str) -> None:
    thing = PlannedThing(line.split(" | ", maxsplit=1)[0], line)
    assert not thing.named_in(text) or "記" in line
    assert thing.overlaps(text)


@pytest.mark.parametrize(
    ("line", "text"),
    [
        ("Phone desk | Calls answered, messages taken.", "Takes orders at every table."),
        ("Recurring invoices | Every month by themselves.", "Chases unpaid invoices."),  # one shared word
        ("Mobile app: offline maps", "Trip is a mobile app for walkers."),
        ("Shared lists", ""),
        ("", "Anything."),
    ],
)
def test_plainly_another_thing(line: str, text: str) -> None:
    assert not PlannedThing(line.split(" | ", maxsplit=1)[0], line).overlaps(text)


def test_a_description_without_spaces_is_compared_by_its_runs() -> None:
    thing = PlannedThing("音声メモ", "音声メモ | 毎日の支出を簡単に記録できる")
    assert thing.overlaps("家族の支出を簡単に記録します")
    assert not thing.overlaps("家族の写真を安全に保存します")


def test_words_that_are_ordinary_in_the_project_do_not_count() -> None:
    thing = PlannedThing("Team walls", "Team walls | Share garden plans with a club.")
    assert thing.overlaps("Draw garden plans.")
    assert not thing.overlaps("Draw garden plans.", ordinary={"garden"})


@pytest.mark.parametrize(
    "text", ["Maps are coming.", "Not yet ready.", "The app is on its way.", "Maps soon."]
)
def test_a_claim_that_says_it_is_not_there(text: str) -> None:
    assert says_to_come(text)


def test_ordinary_claims_do_not_say_so() -> None:
    assert not any(map(says_to_come, ("Shows upcoming visits.", "Plans meals.", "Reminds you later.")))


@pytest.mark.parametrize("piece", ["a ", "shared ", "'", "a'", ".", "字", "ก", "ing ", "calls calls "])
def test_hostile_text_is_read_in_a_short_time(piece: str) -> None:
    began = time.perf_counter()
    for name in ("shared lists", "a a a a", piece * 40):
        PlannedThing(name, (piece * 5000)[:5000]).overlaps((piece * 3000)[:3000])
    assert time.perf_counter() - began < 5
