"""This app's notes stand apart from the text, count fairly, and never reach a published file. All made up."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime
from uuid import UUID

import pytest

from agentzaaheen.core.policy.clean_draft import CLAIMS_OUT, MARKS_OUT, NOTES_OUT, clean
from agentzaaheen.core.policy.publish_file import BuiltFile, build_file
from agentzaaheen.core.runner.board_fix import material
from agentzaaheen.core.runner.left_out import BRIEF_ONLY, limit_note
from agentzaaheen.core.runner.repeats import _read
from agentzaaheen.core.runner.tool_loop import (
    CANNOT_READ,
    DECLINED_NOTE,
    GIVEN_ONLY,
    NO_PAGE_OPENED,
    NOT_ALL_OPENED,
    TEAM_LEFT_OUT,
    TEAM_UNREAD,
    TEAM_UNTOLD,
    not_called_note,
    rating,
    team_has_note,
)
from agentzaaheen.core.runner.unsourced import unsourced
from agentzaaheen.core.sdk.day_cover import DayCover, cover_note
from agentzaaheen.core.sdk.own_notes import NOTES_HEAD, split_claims, split_notes, with_notes
from tests.unit.test_agent_citations import A, check
from tests.unit.test_run_record import made
from tests.unit.test_sent_back_not_declined import BACK, CALL, run

DRAFT = (
    "Living abroad makes papers harder to keep in order [1].\n\n"
    "The Lantern Family Guide suggests three steps:\n"
    "- List all important accounts and where documents are stored.\n"
    "- Use encryption to ensure your sensitive information remains private.\n"
    "- Designate a trusted contact who can access these documents when needed [1].\n\n"
    "Teapot Vault keeps a family's papers in one encrypted vault."
)
CLAIMS = (
    "Claims and sources:\n- Families can lose access to accounts: [1]\n- The guide suggests three steps: [1]"
)


# ---- the notes


def test_notes_stand_under_a_line_that_says_what_they_are() -> None:
    whole = with_notes("The text.", ["One.", "Two (2)."], 500)
    assert whole == f"The text.\n\n{NOTES_HEAD}\n(One.)\n(Two (2).)"
    assert split_notes(whole) == ("The text.", ("One.", "Two (2)."))
    assert with_notes("The text.", [], 500) == "The text."
    long = with_notes("x" * 900, ["One."], 500)
    assert len(long) == 500
    assert split_notes(long)[1] == ("One.",)


@pytest.mark.parametrize(
    "body", ["Text.\n\n(Our shop is closed on Friday.)", "Text (2 of 5 points name no source.)"]
)
def test_only_this_apps_notes_are_taken_off(body: str) -> None:
    assert split_notes(body) == (body, ())


def test_a_run_puts_its_notes_under_that_line_and_never_twice() -> None:
    copied = f"```answer\ntitle: T\nsources: none\nOne fault (GitHub).\n\n{NOTES_HEAD}\n(An old note.)\n```"
    result, _ = run([CALL, copied], handed=BACK)
    assert result.findings[0].body == (
        f"One fault (GitHub).\n\n{NOTES_HEAD}\n(This answer rests on what github.read answered in this run.)"
    )


def test_the_boards_own_version_gets_the_notes_of_every_answer_in_order() -> None:
    first, second = (made(body=with_notes(f"Text {n}.", [f"Note {n}a.", f"Note {n}b."], 500)) for n in (1, 2))
    found = material([first, second])
    assert NOTES_HEAD not in found.text
    assert set(found.notes) == {"(Note 1a.)", "(Note 1b.)", "(Note 2a.)", "(Note 2b.)"}


def test_a_finding_compares_as_it_did_without_the_line() -> None:
    at = datetime(2027, 1, 2, tzinfo=UTC)
    plain, headed = (
        made(body="All is up.\n\n(A note.)"),
        made(body=with_notes("All is up.", ["A note."], 500)),
    )
    assert _read(plain, at) == _read(headed, at)


# ---- the count


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (f"{DRAFT}\n\n{CLAIMS}", (0, 5)),
        ("- One [1].\n- Two, with no source.", (1, 2)),
        ("The guide gives two steps [1]:\n- Papers sit in one place.\n- A contact is named.", (0, 2)),
        ("The guide gives two steps [1]:\n- Papers sit here.\nOur view:\n- Vaults are safe.", (1, 2)),
        ("- **Use encryption:** it keeps papers private.\n- Don't share it by email.", (0, 2)),
        ("- Use encryption, which stops 90% of thefts.\n- Keep a list, experts say.", (2, 2)),
        ("- List prices rose.\n- Use of vaults grew.\n- Review sites like it.", (3, 3)),  # things, not advice
        ("- Families lose digital accounts.\nClaims:\n- Families can lose digital accounts [1]", (0, 2)),
        ("- Families never lose digital accounts.\nClaims:\n- Families lose digital accounts [1]", (1, 2)),
        ("- About 40 families lost digital accounts.\nClaims:\n- Families lost digital accounts [1]", (1, 2)),
        ("- Vaults are safe.\n- Vaults are safe and cheap [1].", (1, 2)),  # too short to compare
        ("No list at all [1].", (0, 0)),
    ],
)  # fmt: skip
def test_points_are_counted_fairly(body: str, expected: tuple[int, int]) -> None:
    assert unsourced(body) == expected


def test_a_good_draft_gets_no_note() -> None:
    assert check(f"{DRAFT}\n\n{CLAIMS}", A).notes == ()


# ---- the list of claims


@pytest.mark.parametrize(
    "heading",
    ["**Claims and Sources**", "## Claims and their sources",
     "List of claims and where they came from:",
     "Claims and Sources: (Note to editor: please remove this)", "**Claims & sources:**"],
)  # fmt: skip
def test_the_list_after_the_text_is_told_apart(heading: str) -> None:
    listed = f"{heading}\n* Lists help [1].\n* Teapot Vault is an app [Project Brief]."
    assert split_claims(f"Keep a list.\n\n{listed}") == ("Keep a list.", listed)


@pytest.mark.parametrize(
    "text",
    [
        "On a loss.\n\n## Claims\n\n- Report the loss within 7 days [1].\n- Keep every receipt [1].",
        "Keep a list.\n\nClaims:\n- Lists help [1].",
        "How insurance works.\n\n## Claims\n- File it within a month.\n- Keep the receipt.",
        "Keep a list.\n\nClaims and sources:\n- Lists help [1].\n\nAnd one more paragraph.",
        "Keep a list.\n\nClaims and sources:",
        "Claims and sources:\n- Lists help [1].",  # nothing else would be left
        "Keep a list.\n\nSources:\n- The Lantern Family Guide",  # for readers
        "He claims and sources parts.\n- One [1].",
    ],
)
def test_anything_else_stays_in_the_text(text: str) -> None:
    assert split_claims(text) == (text, "")


# ---- what is published


def test_a_file_holds_the_text_only_and_the_person_is_told() -> None:
    body = with_notes(f"{DRAFT}\n\n{CLAIMS}", ["1 listed link(s) were left out."], 20_000)
    found = clean([("Papers in order [1]", body)])
    assert found.left_out[0].startswith(MARKS_OUT)
    assert found.left_out[1:] == (CLAIMS_OUT, NOTES_OUT)
    assert found.parts == (("Papers in order", DRAFT.replace(" [1]", "")),)
    assert clean(found.parts).parts == found.parts  # the same every time
    built = build_file(found.parts, folder="blog", day=date(2027, 1, 2), review_id=UUID(int=1))
    assert isinstance(built, BuiltFile)
    assert "[1]" not in built.text
    assert "Claims" not in built.text
    assert NOTES_HEAD not in built.text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Lists help [1, 2].", "Lists help."),
        ("Lists help [1], [2].", "Lists help."),
        ("Lists help [1][2] a lot ([3]).", "Lists help a lot."),
        ("In [2026] it was `a[1]`.", "In [2026] it was `a[1]`."),
        ("```\na [1]\n```\nLists [1].", "```\na [1]\n```\nLists."),
        ("See [1](https://a.example/x).", "See [1](https://a.example/x)."),
        ("[1]: a definition", "[1]: a definition"),
        ("Nothing to  take out.  ", "Nothing to  take out.  "),
    ],
)
def test_only_source_numbers_go(text: str, expected: str) -> None:
    found = clean([("T", text)])
    assert found.parts == (("T", expected),)
    assert [words.startswith(MARKS_OUT) for words in found.left_out] == ([True] if expected != text else [])


def test_each_number_taken_out_is_told_with_the_words_before_it() -> None:
    [told] = clean([("T", "Lists help [1]. " * 40)]).left_out
    assert '[1] after "Lists help"' in told
    assert told.endswith("; and 10 more.")


@pytest.mark.parametrize(
    "hostile",
    ["- aaaaa\n" * 2_500, "- aaaaa bbbbb ccccc [1]\n- ddddd eeeee fffff\n" * 450, "[1" * 10_000,
     "[1], " * 4_000,
     "(" * 20_000, "`" * 20_001, "claims\n" * 2_857, "[ " * 10_000, " " * 20_000, "claims (" * 2_500,
     "project brief " * 1_430, "See [1] and " * 1_650, "``a " * 5_000,
     f"{NOTES_HEAD}\n" * 230, "(1 of 2 " * 2_500, "Sources: x\n" * 1_800,
 "[1" + " " * 19_990],
    ids=lambda text: text[:12].strip(),
)  # fmt: skip
def test_hostile_text_is_read_quickly(hostile: str) -> None:
    began = time.perf_counter()
    unsourced(hostile)
    clean([("T", hostile)])
    assert time.perf_counter() - began < 0.3


# ---- what an independent reading of the cleaning found (2 Jan 2027)


@pytest.mark.parametrize(
    "text",
    [
        "According to [1], a list helps.",
        "As shown in [2] and [3].",
        "Press [1] for English.",
        "Set rows[0] to 5, and then rows[1].",
        "See **[1]** first.",
        "[1] says that lists help.",
        "Lists help. [1] says so too.",
        "- [2] lists the papers.",
        "Then [2] adds more.",
        "Lists help, but [1] disagrees.",
        "Both [1] and [2] agree.",
        "Read section [3] first.",
        "Families lose accounts: [1]",
        "| a | [1] |",
        "The 1st[1]st row.",
        "Row [0] and row [12] stay.",
        "It works [1], [2] says so.",
        "Our plan covers [1] and [2].",
        "Pick a whole number in the range [1, 5] and save.",
        "The function returns [2, 4] for even input.",
        "Go to gate [4].",
        "Then tap [2] to continue.",
        "```npm install``` adds it.\nAccording to [1], it is small.",
        "- One.\n\n    According to [1], it is small.",
    ],
)
def test_a_marker_the_sentence_needs_stays_and_is_shown(text: str) -> None:
    found = clean([("T", text)])
    assert found.parts == (("T", text),)
    assert found.left_out == ()
    assert found.still_in


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Lists help [1] and [2].", "Lists help."),
        ("Lists help [1] and papers last [2].", "Lists help and papers last."),
        ("Lists help. [1]\nNext.", "Lists help.\nNext."),
        ("Lists help. [1] Papers last.", "Lists help. Papers last."),
        ('He said "lists help" [1], and left.', 'He said "lists help", and left.'),
        ("Keep a list [1]. It has its own section [2].", "Keep a list. It has its own section."),
        ("**Lists help** [1].", "**Lists help**."),
        ("- Lists:\n    - Keep one [1].", "- Lists:\n    - Keep one."),
        ("- Lists.\n\n  They help [1].", "- Lists.\n\n  They help."),
        ("- One.\n  - Two.\n    - Keep three [1].", "- One.\n  - Two.\n    - Keep three."),
    ],
)
def test_a_marker_after_a_claim_goes(text: str, expected: str) -> None:
    found = clean([("T", text)])
    assert found.parts == (("T", expected),)
    assert found.still_in == ()


@pytest.mark.parametrize(
    "code",
    ["Run this:\n\n    total [1]\n\tnext [1]", "~~~\nx [1]\n```\ny [1]\n~~~",
     "- Do this:\n\n      echo rows [1]", "1. Do this:\n\n       test left [1] && go",
     "Use ``a ` b [1]`` here.", "````\n```\nx [1]\n````"],
)  # fmt: skip
def test_code_of_every_kind_stays(code: str) -> None:
    assert clean([("T", code)]).parts == (("T", code),)


def test_what_stays_is_shown_with_a_few_words_around_it() -> None:
    found = clean([("T", "Lists help [1]. " + "Papers last. " * 9 + "According to [2], they do.\n" * 9)])
    assert len(found.still_in) == 2  # the same words once
    assert "According to [2], they" in found.still_in[0]
    assert max(map(len, found.still_in)) <= 70
    assert len(clean([("T", "\n".join(f"See [{n}] for {n}." for n in range(1, 10)))]).still_in) == 5


OLD_NOTES = [
    "2 of 5 points name no source.",
    "1 listed link(s) that no claim cites were left out.",
    "2 link(s) written in the text were taken out: links count only as sources.",
    "1 source number(s) with no listed link were taken out.",
    "These claims are not tied to their sources one by one.",
    "The source number may be wrong for USD 5, $35: another page opened shows it.",
    "It was rated P1, but P1 needs at least one cited source link: it was kept as P2.",
    "This answer rests on no source.",
    "This answer rests on what web.search, web.read answered in this run.",
    "This answer rests on no tool's answer, only on the facts code collected on 2027-01-01.",
    "In this run web.search had an outage, for a time or for a part.",
    "1 claim(s) rated strong rest on no page opened with web.read and not on two different sites: treat them "
    "as weak.",
    "It could not use folder.search in this run: not checked.",
    "Some numbers do not say which source they came from.",
    "A change is given without the number it started from.",
    "It used none of its tools in this run, so nothing it says was checked.",
    GIVEN_ONLY.format(day="2027-01-01"), CANNOT_READ, NO_PAGE_OPENED, NOT_ALL_OPENED, BRIEF_ONLY, TEAM_UNREAD,
    TEAM_LEFT_OUT, TEAM_UNTOLD, DECLINED_NOTE, not_called_note(["web.read", "mcp.shop.find"]),
    team_has_note(["2027-01-01 08:00 UTC by research"]), limit_note("I used all of my tool calls.", 2, 6),
    *(rating("gossip", "high", cited=True)[2]), *(rating("", "P1", cited=False)[2]),
    cover_note(DayCover("Paddle", date(2026, 12, 1), date(2026, 12, 30), 0)),
    cover_note(DayCover("Shop", date(2026, 12, 1), date(2026, 12, 30), 1, *[date(2026, 12, 2)] * 2)),
]  # fmt: skip


@pytest.mark.parametrize("note", OLD_NOTES, ids=lambda note: note[:30])
def test_a_note_of_an_older_result_is_known_without_the_line(note: str) -> None:
    assert split_notes(f"Text.\n\n(Our shop is closed.)\n({note})") == (
        "Text.\n\n(Our shop is closed.)",
        (note,),
    )
    found = clean([("T", f"Keep a list.\n\nClaims and sources:\n- Lists help [1].\n\n({note})")])
    assert found.parts == (("T", "Keep a list."),)
    assert found.left_out == (CLAIMS_OUT, NOTES_OUT)


def test_a_line_of_sources_may_close_the_list_of_claims() -> None:
    body = (
        "Keep a list.\n\nClaims and sources:\n- Lists help [1].\n\n**Sources:** the Lantern Family Guide [1]"
    )
    assert clean([("T", body)]).parts == (("T", "Keep a list."),)
    alone = "Keep a list.\n\nSources: the Lantern Family Guide"
    assert clean([("T", alone)]).parts == (("T", alone),)
    more = f"{body}\n\nAnd a last word."
    assert "a last word" in clean([("T", more)]).parts[0][1]


@pytest.mark.parametrize(
    "copied",
    [
        f"{NOTES_HEAD}\n(An old note.)\n(2 of 5 points name no source.)",
        f"**{NOTES_HEAD}**\n\n(2 of 5 points name no source.)",
        NOTES_HEAD.replace("'", "\u2019"),
        "(2 of 5 points name no source.)",
    ],
)
def test_notes_copied_into_the_text_never_reach_the_file(copied: str) -> None:
    text = f"Keep a list.\n\n{copied}\n\n{CLAIMS}"
    found = clean([("T", with_notes(text, ["1 listed link(s) that no claim cites were left out."], 9_000))])
    assert found.parts == (("T", "Keep a list."),)
    assert found.left_out == (CLAIMS_OUT, NOTES_OUT)


def test_words_after_a_copied_line_are_kept() -> None:
    assert split_notes(f"Text.\n{NOTES_HEAD}\nMore text.")[0] == "Text.\nMore text."
