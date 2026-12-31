"""A quote is looked up by code, and what documents plan is code's to say."""

from __future__ import annotations

import time
from datetime import UTC, datetime

import pytest

from agentzaaheen.core.llm_gateway.scout_sources import Sources, product_files
from agentzaaheen.core.sdk import RepoBundle, RepoFile
from agentzaaheen.core.sdk.doc_status import doc_planned

READ_AT = datetime(2027, 1, 1, tzinfo=UTC)


def bundle(repo: str = "owner/kitchen", **files: str) -> RepoBundle:
    """A repository of these files; ``__`` stands for a dot in the names."""
    named = {path.replace("__", "."): text for path, text in files.items()}
    return RepoBundle(
        repo=repo, branch="main", paths=tuple(named), total_files=len(named), secret_files=0, read_at=READ_AT,
        files=tuple(RepoFile(path=p, text=t, cut=False) for p, t in named.items()),
    )  # fmt: skip


README = """# Kitchen Desk
**Kitchen Desk** is a [pantry diary](https://example.org/x) for
busy \u201chomes\u201d \u2013 it isn\u2019t a shop.
- Food tracker
1. [ ] Voice   notes
"""


@pytest.mark.parametrize(
    "quote",
    [
        'Kitchen Desk is a pantry diary for busy "homes"',  # over a line's end, without the signs
        "kitchen desk is a pantry diary...",
        "it isn't a shop",
        '"it isn\u2019t a shop."',
        "- Food tracker",
        "Food tracker",
        "Voice notes",
        "Kitchen Desk",
    ],
)
def test_a_copied_quote_is_found_whatever_its_signs(quote: str) -> None:
    place = Sources(bundle(README__md=README), None).find(quote)
    assert place is not None
    assert place.path == "README.md"


@pytest.mark.parametrize("quote", ["", "...", "tracker", "pantry diary", "a pantry diary for shops", "- "])
def test_other_words_and_scraps_are_not_found(quote: str) -> None:
    assert Sources(bundle(README__md=README), None).find(quote) is None


def test_only_files_that_say_what_the_product_is_can_be_quoted() -> None:
    found = bundle(
        README__md="A pantry diary for homes.", AGENTS__md="Run the tests first always.",
        requirements__txt="one two three four", app__py="# watches the server uptime",
        package__json='{\n  "name": "x",\n  "description": "Tracks food at home",\n  "main": "a b c d"\n}',
    )  # fmt: skip
    assert [f.path for f in product_files(found)] == ["README.md", "package.json"]
    sources = Sources(found, None)
    assert sources.find("Tracks food at home") is not None
    for quote in ("Run the tests first", "one two three", "watches the server uptime", "a b c d"):
        assert sources.find(quote) is None


def test_a_line_that_works_goes_before_the_same_words_on_a_planned_one() -> None:
    text = "- Lists for the whole house (coming soon)\n- Lists for the whole house of today\n"
    place = Sources(bundle(README__md=text), None).find("Lists for the whole house")
    assert place is not None
    assert not place.planned


def test_the_projects_own_name_is_never_a_planned_part_of_it() -> None:
    text = "## Roadmap\n- Kitchen Desk\n- Voice notes\n- voice note\n"
    named = Sources(bundle("owner/kitchen-desk", README__md=text), None).planned
    assert [name for name, _, _ in named] == ["Voice notes"]


def test_names_and_numbers_must_be_somewhere() -> None:
    sources = Sources(bundle(README__md="Bakes 12 loaves a day for the Harbour Cafe."), None)
    assert sources.unknown_words("It bakes 12 loaves for Harbour. Kitchen AI for cafes.") == ()
    assert sources.unknown_words("It bakes 13 loaves in Oslo.") == ("13", "Oslo")


def test_a_product_about_a_service_may_name_it_with_its_own_words() -> None:
    sources = Sources(bundle(README__md="Backs up your Stripe data."), None)
    assert sources.service_not_found("It backs up Stripe data.", "Backs up your Stripe data") is None
    assert sources.service_not_found("It backs up Stripe data.", "Backs up your data") == "Stripe"


def test_a_documents_roadmap_is_planned() -> None:
    text = """# Desk
- Food tracker
## Roadmap
- **Shared lists**: one for all
- [x] Meal plans
- Food tracker
- Dark mode (shipped)
### Next year
1. [ ] Voice notes
- A very long sentence about something that is no name at all here
## Help
- Print a page
- Maps (coming soon)
- Photos - on the roadmap
- Tides: planned
- Meal planning"""
    assert [name for name, _ in doc_planned(text)] == [
        "Shared lists",
        "Voice notes",
        "Maps",
        "Photos",
        "Tides",
    ]


@pytest.mark.parametrize(
    "heading", ["Planned maintenance", "Meal plans", "Future homes", "Coming home", "Next"]
)
def test_a_heading_about_something_else_plans_nothing(heading: str) -> None:
    assert doc_planned(f"## {heading}\n- Shared lists") == []


@pytest.mark.parametrize(
    "piece",
    [
        "[",
        "[a](",
        "[a",
        "- ",
        "# ",
        "- a (",
        "- a (soon)\n",
        "[planned] a b\n",
        "*",
        "description:",
        " ",
        "1.",
    ],
)
def test_hostile_documents_are_read_in_a_short_time(piece: str) -> None:
    text = (piece * 5000)[:5000]
    began = time.perf_counter()
    sources = Sources(bundle(README__md=text, index__html=text, package__json=text), None)
    for quote in (text[:100], "a b c d", piece):
        sources.find(quote)
        sources.unknown_words(text[:170])
        sources.service_not_found(text[:170])
    assert time.perf_counter() - began < 5
