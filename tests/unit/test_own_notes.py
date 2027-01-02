"""This app's notes stand apart from the text, count fairly, and never reach a published file. All made up."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime
from uuid import UUID

import pytest

from agentzaaheen.core.policy.clean_draft import CLAIMS_OUT, MARKS_OUT, NOTES_OUT, clean
from agentzaaheen.core.policy.publish_file import BuiltFile, build_file
from agentzaaheen.core.runner.board_fix import material
from agentzaaheen.core.runner.repeats import _read
from agentzaaheen.core.runner.unsourced import unsourced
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
CLAIMS = "Claims:\n- Families can lose access to accounts: [1]\n- The guide suggests three steps: [1]"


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
    "body", ["Text.\n\n(Our shop is closed on Friday.)", f"Text.\n{NOTES_HEAD}\nMore text."]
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
    ["Claims:", "**Claims and Sources**", "## Claims and their sources",
     "List of claims and where they came from:",
     "Claims and Sources: (Note to editor: please remove this)", "**Claims & sources:**"],
)  # fmt: skip
def test_the_list_after_the_text_is_told_apart(heading: str) -> None:
    listed = f"{heading}\n* Lists help [1].\n* Teapot Vault is an app [Project Brief]."
    assert split_claims(f"Keep a list.\n\n{listed}") == ("Keep a list.", listed)


@pytest.mark.parametrize(
    "text",
    [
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
    assert found.left_out == (MARKS_OUT, CLAIMS_OUT, NOTES_OUT)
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
    assert found.left_out == ((MARKS_OUT,) if expected != text else ())


@pytest.mark.parametrize(
    "hostile",
    ["- aaaaa\n" * 2_500, "- aaaaa bbbbb ccccc [1]\n- ddddd eeeee fffff\n" * 450, "[1" * 10_000,
     "[1], " * 4_000,
     "(" * 20_000, "`" * 20_001, "claims\n" * 2_857, "[ " * 10_000, " " * 20_000, "claims (" * 2_500,
     "project brief " * 1_430, "[1" + " " * 19_990],
    ids=lambda text: text[:12].strip(),
)  # fmt: skip
def test_hostile_text_is_read_quickly(hostile: str) -> None:
    began = time.perf_counter()
    unsourced(hostile)
    clean([("T", hostile)])
    assert time.perf_counter() - began < 0.3
