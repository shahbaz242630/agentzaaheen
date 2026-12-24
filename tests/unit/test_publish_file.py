"""The Markdown file a publication adds (ADR-SEC-024 point 4): hostile text is refused, never rewritten.

Pure code: every title, text and address here is made up.
"""

from __future__ import annotations

import time
from datetime import date
from uuid import UUID

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st

from agentzaaheen.core.policy import publish_file
from agentzaaheen.core.policy.publish_file import (
    MAX_FILE_CHARS,
    SAYS,
    BuiltFile,
    FileCode,
    Refusal,
    build_file,
    clean_folder,
    slug_of,
)

REVIEW = UUID("0a1b2c3d-0000-4000-8000-000000000001")
DAY = date(2026, 12, 23)
FOLDER = "content/blog"


def build(body: str, title: str = "Garden tips") -> BuiltFile | Refusal:
    return build_file([(title, body)], folder=FOLDER, day=DAY, review_id=REVIEW)


def built(body: str, title: str = "Garden tips") -> BuiltFile:
    found = build(body, title)
    assert isinstance(found, BuiltFile), found
    return found


def refused(body: str, title: str = "Garden tips") -> FileCode:
    found = build(body, title)
    assert isinstance(found, Refusal), found
    return found.code


def header(file: BuiltFile) -> dict[str, object]:
    _, front, _ = file.text.split("---\n", 2)
    loaded = yaml.safe_load(front)
    assert isinstance(loaded, dict)
    return loaded


GOOD = """\
Water early, *before* the sun is **high**: 5 < 7 and a > b.

## Tools

- A can ([a guide](https://example.com/cans?size=2&kind=big#top))
- A hose, see https://example.org/hoses.
- (More at https://example.net/a_b-c/~d)

> Quoted: `x < 3` stays code.

| Name | Use |
| --- | --- |
| `can` | water |

```js
const total = price * 2;
```

---

The end of important exports: 50% \u2014 caf\u00e9, \u0645\u0631\u062d\u0628\u0627, \u2764\ufe0f."""


def test_an_ordinary_article_is_kept_word_for_word_with_its_header_and_every_link() -> None:
    file = built(GOOD)
    assert file.path == "content/blog/2026-12-23-garden-tips.md"
    assert file.text == f'---\ntitle: "Garden tips"\ndate: 2026-12-23\n---\n\n{GOOD}\n'
    assert header(file) == {"title": "Garden tips", "date": DAY}
    assert file.links == (
        "https://example.com/cans?size=2&kind=big#top",
        "https://example.org/hoses",
        "https://example.net/a_b-c/~d",
    )


def test_only_line_ends_and_blank_lines_at_the_ends_change() -> None:
    assert built("\r\n  \r\nOne  two.\r\n\r\nThree.\t\r\n\r\n").text.endswith(
        "---\n\nOne  two.\n\nThree.\t\n"
    )


def test_several_parts_become_one_page_with_a_section_each() -> None:
    parts = [("Garden tips", "Water early."), ("Weather", "Sunny, see https://example.com/w.")]
    file = build_file(parts, folder=FOLDER, day=DAY, review_id=REVIEW)
    assert isinstance(file, BuiltFile)
    assert file.text.endswith("---\n\nWater early.\n\n## Weather\n\nSunny, see https://example.com/w.\n")
    assert (file.title, file.links) == ("Garden tips", ("https://example.com/w",))
    later = build_file([("A", "b"), ("Bad <b>", "c")], folder=FOLDER, day=DAY, review_id=REVIEW)
    assert later == Refusal(FileCode.HTML)


@pytest.mark.parametrize(
    "body", ["important news", "Import duties rose.", "we export dates", "exporters say", "`import x`"]
)
def test_ordinary_words_about_trade_are_fine(body: str) -> None:
    assert body in built(body).text


@pytest.mark.parametrize("body", ["---\nlayout: x\n---\ntext", "+++\na = 1\n+++", "\n\n---\nx"])
def test_a_text_that_starts_like_a_header_is_refused(body: str) -> None:
    assert refused(body) is FileCode.STARTS_LIKE_HEADER


@pytest.mark.parametrize(
    "title",
    [
        'He said "hi"',
        "a: b",
        "# not a comment",
        "- x",
        "'single'",
        "yes",
        "null",
        "2026-12-23",
        "--- ",
        "a, [b]",
        "\u0645\u0631\u062d\u0628\u0627",
        "x | y",
        "5 < 7",
    ],
)
def test_a_title_is_always_one_quoted_piece_of_text(title: str) -> None:
    file = built("Text.", title=title)
    assert header(file) == {"title": title.strip(), "date": DAY}
    assert file.text.split("\n")[3] == "---"  # always four lines, whatever the title


@pytest.mark.parametrize(
    "title",
    [
        "a\n---\nevil: 1",
        "a\r\nb",
        "a\tb",
        "x" * 201,
    ],
)
def test_a_title_that_could_break_out_is_refused(title: str) -> None:
    assert refused("Text.", title=title) is FileCode.BAD_TITLE


@given(st.text(max_size=80))
def test_whatever_the_title_the_header_holds_only_it_and_the_date(title: str) -> None:
    file = build("Text.", title=title)
    if isinstance(file, BuiltFile):
        assert header(file) == {"title": title.strip(), "date": DAY}
        assert file.path.startswith("content/blog/2026-12-23-")


@pytest.mark.parametrize("parts", [[], [("", "x")], [("x", " \n ")], [("a", "b"), ("c", "")]])
def test_nothing_to_publish_is_said(parts: list[tuple[str, str]]) -> None:
    assert build_file(parts, folder=FOLDER, day=DAY, review_id=REVIEW) == Refusal(FileCode.EMPTY)


def test_each_plain_character_is_one_the_full_check_lets_through() -> None:
    # A line of only plain ASCII skips the check of each character: a letter outside ASCII brings it back.
    for char in map(chr, range(128)):
        alone, beside = (_hidden(f"a{char}b{more}") for more in ("", "\u00e9"))
        assert alone is beside, repr(char)
    assert _hidden("a\x07b") is _hidden("a\x7fb") is True


def _hidden(text: str) -> bool:
    try:
        publish_file._no_hidden(text, None)
    except publish_file._RefusedError:
        return True
    return False


def test_a_very_long_text_is_refused_and_a_hostile_one_is_checked_quickly() -> None:
    assert refused("a" * MAX_FILE_CHARS) is FileCode.TOO_LONG
    started = time.process_time()  # its own work only: other test runs beside it do not count
    for hostile in (
        "`" * 90_000,
        "[" * 90_000,
        "](" * 45_000,
        "a." * 45_000,
        "https://" * 11_000,
        "``` " * 20_000,
        "`a" * 45_000,
        "https://a." + "a-" * 40_000,
        "<" * 90_000,
    ):
        build(hostile)
    assert time.process_time() - started < 4


def test_every_reason_is_a_sentence_and_names_the_line() -> None:
    assert set(SAYS) == set(FileCode)
    assert all(words.endswith(".") for words in SAYS.values())
    found = build("fine\n\nfine {x}")
    assert isinstance(found, Refusal)
    assert (found.line, found.says.endswith("(Line 3 of the text.)")) == (3, True)
    assert Refusal(FileCode.EMPTY).says == SAYS[FileCode.EMPTY]


# ---- the file's name and folder


@pytest.mark.parametrize(
    ("title", "slug"),
    [
        ("Garden tips", "garden-tips"),
        ("  Caf\u00e9 & Cr\u00e8me: 10% off!  ", "cafe-creme-10-off"),
        ("../../.github/workflows/x", "github-workflows-x"),
        ("a/b\\c", "a-b-c"),
        ("\u0645\u0631\u062d\u0628\u0627", "post-0a1b2c3d"),
        ("\U0001f600", "post-0a1b2c3d"),
        ("---", "post-0a1b2c3d"),
        ("word " * 30, "-".join(["word"] * 12)),
        ("x" * 100, "x" * 60),
    ],
)
def test_a_slug_is_plain_and_never_empty(title: str, slug: str) -> None:
    assert slug_of(title, REVIEW) == slug


@pytest.mark.parametrize(
    ("folder", "kept"),
    [
        ("content/blog", "content/blog"),
        (" /content/blog/ ", "content/blog"),
        ("_posts", "_posts"),
        ("src/content/v1.2", "src/content/v1.2"),
        ("", None),
        ("/", None),
        ("..", None),
        ("a/../b", None),
        ("a..b", None),
        (".github", None),
        ("a/.hidden", None),
        (".github/workflows", None),
        ("a//b", None),
        ("a b", None),
        ("a\\b", None),
        ("a?b", None),
        ("caf\u00e9", None),
        ("a/b/c/d/e/f/g", None),
        ("a" * 101, None),
        ("a\n", "a"),
        ("a\nb", None),
    ],
)
def test_a_folder_is_plain_never_hidden_and_never_climbs(folder: str, kept: str | None) -> None:
    assert clean_folder(folder) == kept


def test_a_folder_nobody_could_approve_is_a_mistake_not_a_file() -> None:
    with pytest.raises(ValueError, match="folder"):
        build_file([("a", "b")], folder=".github", day=DAY, review_id=REVIEW)
