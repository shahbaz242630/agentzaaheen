"""One rule for "this text is planned" in a document; a working thing is never called planned."""

from __future__ import annotations

import time

import pytest

from agentzaaheen.core.sdk.doc_status import Status, read_document, without_markup


def planned(text: str) -> list[str]:
    return [b.item for b in read_document(text) if b.status is Status.PLANNED and b.item]


@pytest.mark.parametrize(
    ("text", "items"),
    [
        # The whole item, never its area.
        ("## Roadmap\n- Payments: Apple Pay\n- Dashboard (dark theme)\n- Reports - weekly emails",
         ["Payments: Apple Pay", "Dashboard (dark theme)", "Reports - weekly emails"]),
        ("- Maps (coming soon)\n- Photos - on the roadmap\n- Tides: planned\n- Notes, coming soon\n- Plans",
         ["Maps", "Photos", "Tides", "Notes"]),
        # Done parts of a roadmap, and things ticked off, struck out or marked.
        ("# Roadmap\n## Done\n- Lists\n## Next\n- Voice", ["Voice"]),
        ("# Roadmap\n## Completed\n- Lists\n## v1.0 (shipped)\n- Plans\n## 2031\n- Voice", ["Voice"]),
        ("## Roadmap\n- ~~Lists~~\n- \u2611 Plans\n- :white_check_mark: Night\n- [X] Day\n"
         "- Food (completed)\n- Tides (live)\n- Done: maps\n- [ ] Voice", ["Voice"]),
        ("## Roadmap\n- Alerts when a job is done", ["Alerts when a job is done"]),
        # Where the part ends: every kind of heading.
        ("## Roadmap\n- Voice\n\nFeatures\n--------\n- Food", ["Voice"]),
        ("## Roadmap\n- Voice\n\n<h2>Features</h2>\n\n- Food", ["Voice"]),
        ("## Roadmap\n- Voice\n\n**Features**\n- Food", ["Voice"]),
        ("Plans\n=====\n\nRoadmap\n-------\n- Voice", ["Voice"]),
        ("## Roadmap\nSee issues.\n```sh\n# install\n```\n- Voice", ["Voice"]),
        ("## Install\n```sh\n# coming soon\n```\n- Food\n### Usage\n- Run", []),
        # Every shape counts: long and wrapped items, table rows, a line of its own.
        ("## Roadmap\n- Voice notes that are\n  read aloud in the kitchen while you cook for many guests",
         ["Voice notes that are read aloud in the kitchen while you cook for many guests"]),
        ("## Roadmap\n| Item | When |\n|---|---|\n| Voice | 2031 |\n| Food | done |", ["Voice"]),
        ("| Item | State |\n|---|---|\n| Voice | planned |\n| Food | live |", ["Voice"]),
        ("Coming soon: voice calls for teams.\n\nIt will remind you.", ["voice calls for teams."]),
        ("## Planned maintenance\n- Lists\n## Coming home\n- Maps\n## Next\n- Food", []),
    ],
)  # fmt: skip
def test_what_a_document_plans(text: str, items: list[str]) -> None:
    assert planned(text) == items


def test_a_paragraph_under_a_roadmap_is_planned_and_a_bold_part_of_it_unsure() -> None:
    blocks = read_document(
        "## Roadmap\nTeams get voice calls.\n\n**Kitchen**\n- Food tracker\n- Tides (planned)"
    )
    assert [(b.text, b.status.value) for b in blocks[1:]] == [
        ("Teams get voice calls.", "planned"), ("Kitchen", "unsure"), ("Food tracker", "unsure"),
        ("Tides (planned)", "planned"),
    ]  # fmt: skip


def test_a_reader_sees_no_markup() -> None:
    raw = (
        "[![build](https://x.example/b)](https://x.example) <b>Plans</b> [walks][1] &amp; __food__[^2] `now`"
    )
    assert without_markup(raw) == "Plans walks & food now"
    assert [
        b.text for b in read_document("<!-- note\nto us -->\n    code here\n\n[1]: https://x.example\nWords")
    ] == ["Words"]


@pytest.mark.parametrize(
    "piece",
    ["[", "[a](",
     "[a", "- ", "# ", "- a (", "- a (soon)\n", "*", "<!--", "<h1>", "<h1>a\n", "**", "|", "|-", "~~a",
     "a: ", " - ", "`", "a\n-\n", "\t"],
)  # fmt: skip
def test_hostile_documents_are_read_in_a_short_time(piece: str) -> None:
    began = time.perf_counter()
    read_document((piece * 20_000)[:20_000])
    assert time.perf_counter() - began < 5


@pytest.mark.parametrize("piece", ["<!--", "<!-- ", "<!-- --", "<!-- a\n", "-->", "<!---->"])
def test_comments_never_closed_are_read_in_a_short_time(piece: str) -> None:
    text = (piece * 100_000)[:200_000]
    began = time.perf_counter()
    without_markup(text[:20_000])
    read_document(text)
    assert time.perf_counter() - began < 5


def test_a_comment_goes_and_one_never_closed_stays() -> None:
    assert without_markup("Plans <!-- a note --> walks <!-- and more") == "Plans walks <!-- and more"
