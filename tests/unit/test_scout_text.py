"""What nobody sees goes, what belongs to ordinary writing stays, and cleaning twice changes nothing."""

from __future__ import annotations

from uuid import UUID

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agentzaaheen.core.llm_gateway.scout_text import listed_thing, plain_text, visible
from agentzaaheen.core.policy.project_setup import WantedSetup, setup_purpose

HERE = UUID(int=1)
# Letters that meet: the signs that hide words, bullets, spaces, and scripts and emoji that join.
MIXED = st.text(
    st.sampled_from(
        "ab- \n\t\u200b\u200c\u200d\u202e\u2066\ufe0f\u3164\u00ad"
        "\U000e0141\u2028*\u2764\U0001f468\u06a9\u0915\u094d"
    )
    | st.characters(),
    max_size=300,
)


@pytest.mark.parametrize(
    "hidden",
    ["\u200b", "\u202e", "\u2066", "\u00ad", "\ufeff", "\ufe0f", "\ufe00", "\U000e0141", "\U000e0041",
     "\u3164", "\u115f", "\uffa0", "\u034f", "\u180b", "\u061c", "\x00", "\x1b", "\u200d", "\u200c"],
)  # fmt: skip
def test_nothing_hides_inside_a_word(hidden: str) -> None:
    assert visible(f"Ma{hidden}ps{hidden}") == "Maps"


@pytest.mark.parametrize(
    "word",
    [
        "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645",  # Persian: a half space inside a word
        "\u0915\u094d\u200d\u0937",  # Hindi: joined letters
        "\u0dc1\u0dca\u200d\u0dbb\u0dd3",  # Sinhala
        "\U0001f468\u200d\U0001f469\u200d\U0001f467",  # a family
        "\u2764\ufe0f",  # a red heart
        "\U0001f3f3\ufe0f\u200d\U0001f308",  # a flag
        "caf\u00e9 na\u00efve \u0e19\u0e49\u0e33",
        "two\nlines\tand a tab",
    ],
)
def test_ordinary_writing_stays_as_it_is(word: str) -> None:
    assert visible(word) == word


@given(MIXED)
def test_cleaning_twice_is_cleaning_once(text: str) -> None:
    assert visible(visible(text)) == visible(text)
    assert plain_text(plain_text(text, 40), 40) == plain_text(text, 40)
    assert listed_thing(listed_thing(text, 40), 40) == listed_thing(text, 40)


@given(MIXED, st.lists(MIXED, max_size=3), st.lists(MIXED, max_size=3))
def test_a_setup_is_signed_as_it_is_kept(words: str, planned: list[str], unclear: list[str]) -> None:
    wanted = WantedSetup(words, (), (), 1, False, tuple(planned), tuple(unclear))
    once = wanted.cleaned()
    assert once.cleaned() == once
    assert setup_purpose(HERE, wanted) == setup_purpose(HERE, once)


@pytest.mark.parametrize(
    "raw", ["- - Maps", "-  - Maps", "* Maps", "\u200b- - Maps", "\u2022 Maps", " Maps "]
)
def test_a_thing_loses_every_bullet(raw: str) -> None:
    assert listed_thing(raw, 40) == "Maps"


def test_a_minus_and_a_lone_bullet() -> None:
    assert listed_thing("-5 degrees", 40) == "-5 degrees"
    assert listed_thing("- -", 40) == ""
