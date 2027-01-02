"""What a research answer calls its sources, and the day it read a price. Every site and price is made up."""

from __future__ import annotations

import time
from datetime import date

import pytest

from agentzaaheen.core.runner.page_words import (
    asks,
    day_note,
    label_note,
    unnamed_sites,
    unopened_label,
)
from tests.unit.test_source_prices import A, B, block, run

OPEN, SHUT, OTHER = "https://keepsafe.test/pricing", "https://www.vaultnews.test/a", "https://attic.test/b"
LINKS = (OPEN, SHUT, OTHER)
DAY = date(2026, 12, 22)


def is_open(link: str) -> bool:
    return link == OPEN


@pytest.mark.parametrize(
    ("body", "word"),
    [
        ("### Verified\n- Keepsafe has two plans [1].\n- Attic closed [3].", "verified"),
        ("**Verified claims:**\n\n- Attic closed [3].", "verified"),
        ("- Verified: Attic closed [3].", "verified"),
        ("- **Strong evidence**: Attic closed [3].", "strong"),
        ("Attic closed [3] (confirmed).", "confirmed"),
        ("Most customers pay USD 12 a month (verified) [3].", "verified"),
        ("Verified price: USD 12 [3]", "verified"),
        ("## Verified prices\n- USD 12 [3]", "verified"),
        ("Attic closed, verified by two sites [2, 3].", "verified"),
    ],
)
def test_a_label_over_an_unopened_page_is_found(body: str, word: str) -> None:
    assert unopened_label(body, LINKS, is_open) == word


@pytest.mark.parametrize(
    "body",
    [
        "### Verified\n- Keepsafe has two plans [1].\n### Unconfirmed\n- Attic closed [3].",
        "### Verified\n- Attic closed, not confirmed yet [3].",
        "### Not verified\n- Attic closed [3].",
        "Strong: Attic closed [2, 3].",  # two sites: the rule the agent is told
        "Attic said its founder confirmed the sale [3].",
        "Attic sells strong boxes [3].",
        "### Verified\nNothing was opened.",
        "Users want verified accounts [3].",
        "Verified badge: USD 8 a month [3].",
        "Confirmed bookings: 40 a day [3].",
        "Strong passwords: use 12 characters [3].",
        "Strong-box: USD 9 [3].",
        "### Verified badges\n- USD 8 a month [3].",
        "**Strong points:**\n- Fast uploads [3].",
        "Rated 4.1 from 212 reviews (verified) [3].",
        "It has 212 (verified) buyers [3].",
        "4.8 stars (verified) from 212 reviews [3].",
        "Strong numbers: 4,000 sign-ups in May [3].",
        "Accounts are verified by phone [3].",
        "Orders are confirmed by email [3].",
        "Listings are verified by the site [3].",
        "Attic makes a strong claim about safety [3].",
    ],
)
def test_other_uses_are_let_be(body: str) -> None:
    assert unopened_label(body, LINKS, is_open) == ""


@pytest.mark.parametrize(
    ("body", "sites"),
    [
        (
            "One source says it closed, another source says it did not [2, 3].",
            ("vaultnews.test", "attic.test"),
        ),
        ("Several sources report it [2].", ("vaultnews.test",)),
        ("Another website says so [3].", ("attic.test",)),
        ("Another source, Vault News, says so [2].", ()),
        ("The plan covers one website [1].", ()),
        ("It is one source of income [1].", ()),
        ("No other source says so [1].", ()),
        ("The plan now includes several articles a week [1].", ()),
        ("It imports documents from several sources [1].", ()),
        ("Some sites show adverts [1].", ()),
        ("One page lists all documents [1].", ()),
        ("Two sources agree that it closed [2, 3].", ("vaultnews.test", "attic.test")),
        ("According to one source, it closed [3].", ("attic.test",)),
        ("One source says so.", ()),  # no number: another check's
        ("An out of range source, one source [9].", ()),
    ],
)
def test_a_source_is_named(body: str, sites: tuple[str, ...]) -> None:
    assert unnamed_sites(body, LINKS) == sites


def test_both_are_asked_in_one_message() -> None:
    said = asks([("Verified: one source says it closed [3].", LINKS), ("Fine [1].", LINKS)], is_open)
    assert said == [
        'You call something "verified" that rests only on a page you did not open. Call it unconfirmed, and '
        "say that only a search excerpt shows it.",
        'Name each site in the text instead of "one source" or "another": attic.test.',
    ]
    assert asks([("Keepsafe has two plans [1].", LINKS)], is_open) == []


def test_the_notes() -> None:
    assert label_note("Verified: Attic closed [3].", LINKS, is_open) == (
        'What it calls "verified" on a page it did not open is not verified.',
    )
    assert label_note("Strong: Attic closed [3].", LINKS, is_open) == ()  # it has its own note
    price = "Keepsafe costs USD 4 [1]."
    assert day_note(price, LINKS, is_open, DAY) == (
        "The pages it opened for these prices were read on 2026-12-22 (UTC).",
    )
    for told in ("read on 2026-12-22", "as of 22 December 2026", "as of Dec 22", "the 22nd of December"):
        assert day_note(f"{price} ({told})", LINKS, is_open, DAY) == ()
    assert day_note("Attic costs USD 4 [3].", LINKS, is_open, DAY) == ()  # never opened
    assert day_note("Keepsafe has two plans [1].", LINKS, is_open, DAY) == ()


@pytest.mark.parametrize(
    "hostile",
    ["a" * 20_000, "*" * 20_000, "verified " * 2_200, "one " * 5_000, "**" + "a" * 20_000, " " * 20_000,
     "[1] " * 5_000, "one source [1] " * 1_300, "# verified\n" * 1_800, "verified a " * 1_800],
)  # fmt: skip
def test_hostile_text_is_read_fast(hostile: str) -> None:
    began = time.perf_counter()
    asks([(hostile, LINKS)], is_open)
    day_note(hostile, LINKS, is_open, DAY)
    assert time.perf_counter() - began < 0.3


# ---- a whole run


def call(url: str) -> str:
    return f'```tool\nname: web.read\nargs: {{"url": "{url}"}}\n```'


def test_a_run_is_asked_to_name_its_sites_and_code_adds_the_day() -> None:
    search = '```tool\nname: web.search\nargs: {"q": "plans"}\n```'
    vague = block("- One source says it is for teams [1].\n- Another source says it is for one person [2].")
    better = block("- The first product is for teams [1].\n- The second is for one person [2].")
    result, model = run([search, call(A), call(B), vague, better])
    assert "Name each site in the text" in model.told[-1]
    assert result.findings[0].body.startswith("- The first product")


def test_a_label_nobody_opened_is_asked_about_then_noted_and_the_price_gets_its_day() -> None:
    news = "https://news.example/item"  # in the search's answer, never opened
    said = block("- Basic is $20 [1].\n- Verified: the second costs $35 [2].", f"{A}, {news}")
    search = '```tool\nname: web.search\nargs: {"q": "plans"}\n```'
    result, model = run([search, call(A), said, said, said])
    assert "you have not opened" in model.told[3]  # first: open it, while calls are left
    assert 'You call something "verified"' in model.told[4]
    body = result.findings[0].body
    assert '(What it calls "verified" on a page it did not open is not verified.)' in body
    assert "(The pages it opened for these prices were read on 2026-12-22 (UTC).)" in body
