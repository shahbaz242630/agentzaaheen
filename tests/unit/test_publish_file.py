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

> Quoted: `x < 3 && {ok}` stays code.

| Name | Use |
| --- | --- |
| `can` | water |

```js
import { x } from "y";
const a = <b>{x}</b>;
```

~~~
![not an image](x) [a][b] http://example.com
~~~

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
    assert later == Refusal(FileCode.BAD_TITLE)


@pytest.mark.parametrize(
    "body",
    [
        "<script>alert(1)</script>",
        "Hello <b>there</b>",
        "</div>",
        "<!-- hidden -->",
        "<?php echo 1 ?>",
        "<https://example.com>",
        "<a@example.com>",
        "<Component />",
        "<>x</>",
        "a <\nscript>",
        "x <",
        "<\tb>",
        "    <img src=x onerror=alert(1)>",  # four spaces: code to some, text to MDX
        "> <iframe>",
        "- <style>",
        "<<< @/secret.env",
        "a `b` <i>",
        "\\<b>",
        "| `a | <b>` |",  # a table cuts the row at the | before it looks for code
        "`` a ` <b> `` <b>",
    ],
)
def test_html_and_jsx_are_refused(body: str) -> None:
    assert refused(body) is FileCode.HTML


@pytest.mark.parametrize(
    "body",
    [
        "{1+1}",
        "a {x",
        "\\{x}",
        "> {x}",
        "    {x}",
        "`a` {b}",
        "Text {: onclick=alert(1)}",
        "| `{a | b}` |",
        "{#if x}",
    ],
)
def test_a_brace_outside_code_is_refused(body: str) -> None:
    assert refused(body) is FileCode.BRACES


@pytest.mark.parametrize(
    "body",
    [
        "{{ site.secret }}",
        "`{{ x }}`",
        "```\n{{< shortcode >}}\n```",
        "{% include x %}",
        "```\n{% raw %}\n```",
        "`<%= x %>`",
        "a {{",
    ],
)
def test_template_code_is_refused_even_inside_code(body: str) -> None:
    assert refused(body) is FileCode.TEMPLATE_CODE


@pytest.mark.parametrize(
    "body",
    [
        'import x from "y"',
        "text\n\nexport const a = 1",
        "  import x",
        'import"y"',
        "export default x",
        "\u00a0import x",
        "import",
    ],
)
def test_a_line_that_starts_like_a_module_is_refused(body: str) -> None:
    assert refused(body) is FileCode.IMPORT_EXPORT


@pytest.mark.parametrize(
    "body", ["important news", "Import duties rose.", "we export dates", "exporters say", "`import x`"]
)
def test_ordinary_words_about_trade_are_fine(body: str) -> None:
    assert body in built(body).text


@pytest.mark.parametrize(
    "body",
    [
        "![a](https://example.com/a.png)",
        "![a][b]",
        "[![a](https://example.com/a.png)](https://example.com)",
        "\\![a](https://example.com)",
        "![[file.png]]",
    ],
)
def test_images_are_refused(body: str) -> None:
    assert refused(body) is FileCode.IMAGE


@pytest.mark.parametrize(
    "body",
    [
        "[a](javascript:alert(1))",
        "[a](JaVaScRiPt:alert(1))",
        "[a](java&#115;cript:alert(1))",
        "[a](data:text/html,x)",
        "[a](vbscript:x)",
        "[a](http://example.com)",
        "[a](HTTPS://example.com)",
        "[a](//example.com/x)",
        "[a](/x)",
        "[a](x.md)",
        "[a](#top)",
        "[a]()",
        "[a](",
        "[a](\nhttps://example.com)",
        "[a]( https://example.com)",
        "[a](<https://example.com>)".replace("<", "%3C"),
        '[a](https://example.com "title")',
        "[a](https://example.com/a b)",
        "[a](https://example.com/a(b))",
        "[a](https://user@example.com)",
        "[a](https://example.com@evil.example)",
        "[a](https://example.com:80@evil.example)",
        "[a](https://example.com\\@evil.example)",
        "[a](https://example.com&#46;evil.example)",
        "[a](https://ex\u0430mple.com)",  # a Cyrillic letter
        "[a](https://localhost/x)",
        "[a](`https://example.com`)",
        "http://example.com",
        "see ftp://example.com",
        "www.example.com",
        "WWW.example.com",
        "mailto:someone",
        "https://",
        "https://user@example.com",
        "https://example.com/a(b)",  # an engine would take the brackets in: not the link we would list
        "https://example.com)b",
        "https://example.com|x",
        "https://example.com\u060c more",
    ],
)
def test_any_link_that_is_not_a_plain_https_address_is_refused(body: str) -> None:
    assert refused(body) is FileCode.LINK


@pytest.mark.parametrize(
    "body",
    [
        "[a][b]",
        "[a][]",
        "[b]: https://example.com",
        "> [b]: https://example.com",
        "[a\nb]: javascript:x",
        "[^1]: note",
    ],
)
def test_reference_links_and_footnotes_are_refused(body: str) -> None:
    assert refused(body) is FileCode.REFERENCE_LINK


@pytest.mark.parametrize(
    ("body", "links"),
    [
        ("**https://example.com/a**", ("https://example.com/a",)),
        ("[https://a.example](https://b.example)", ("https://a.example", "https://b.example")),
        ("[a](https://b.example)https://c.example", ("https://b.example", "https://c.example")),
        ("https://a.example and https://a.example!", ("https://a.example",)),
        ('"https://a.example/x?y=1."', ("https://a.example/x?y=1",)),
        ("`https://a.example`", ()),
    ],
)
def test_every_link_is_listed_as_a_website_would_make_it(body: str, links: tuple[str, ...]) -> None:
    assert built(body).links == links


@pytest.mark.parametrize(
    "body",
    [
        "```\nnever closed {x}",
        "  ```\n  {x}\n  ```",
        "- ```\n  {x}\n  ```",
        "> ```\n> {x}\n> ```",
        "- ~~~\n  a\n  ~~~\n  {evil}\n\n  ~~~",
        "```\na\n ```\n{evil}\n```",
        "```\na\n````\n{evil}\n```",
        "``` js {1}\nx\n```",
        "```a`b\nx\n```",
        "a ``` b",
        "one ` alone\n` {evil} `",
        "`a`` {evil}",
        "\\` {evil} `",
    ],
)
def test_code_websites_read_differently_is_refused_not_guessed(body: str) -> None:
    assert refused(body) is FileCode.CODE_UNCLEAR


def test_a_block_holds_shorter_and_other_marks() -> None:
    body = "````md\n```\n{x}\n~~~\n```\n````\nafter"
    assert body in built(body).text
    assert refused("````md\n{x}\n````\n{x}") is FileCode.BRACES


@pytest.mark.parametrize(
    "char",
    [
        "\x00",
        "\x07",
        "\x1b",
        "\x7f",
        "\x85",
        "\x0b",
        "\x0c",
        "\r",
        "\u2028",
        "\u2029",
        "\u200b",
        "\u200e",
        "\u200f",
        "\u202a",
        "\u202e",
        "\u2066",
        "\u2069",
        "\u061c",
        "\ufeff",
        "\u00ad",
        "\U000e0041",
        "\ue000",
        "\ud800",
        "\uffff",
    ],
)
def test_characters_nobody_can_see_are_refused_everywhere(char: str) -> None:
    assert refused(f"a{char}b") is FileCode.HIDDEN_CHARACTERS
    assert refused(f"```\na{char}b\n```") is FileCode.HIDDEN_CHARACTERS
    title = refused("fine", title=f"a{char}b")
    assert title in {FileCode.HIDDEN_CHARACTERS, FileCode.BAD_TITLE}


def test_the_joiners_real_writing_needs_are_fine() -> None:
    body = "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645 \U0001f468\u200d\U0001f469\u200d\U0001f467"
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
        "back\\slash",
        "yes",
        "null",
        "2026-12-23",
        "@x",
        "&anchor *alias",
        "!!python/object:x",
        "--- ",
        "%TAG",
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
        "{{ x }}",
        "{x}",
        "<script>",
        "a <",
        "<% x %>",
        "{% x %}",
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


@given(st.text(alphabet="`~{<>}|\\ \n[]()!a-/:%", max_size=60))
def test_no_mix_of_marks_ever_lets_a_brace_or_tag_out_of_code(body: str) -> None:
    """Whatever is accepted: with its plain code taken out, no brace and no tag is left."""
    file = build(body)
    if isinstance(file, Refusal):
        return
    fence, left = None, []
    for line in file.text.split("\n")[4:]:
        if fence is None and line[:3] in {"```", "~~~"}:
            fence = line.rstrip(" a-")
        elif fence is not None:
            fence = None if line.rstrip() == fence else fence
        else:
            left.append("".join(line.split("`")[::2]) if line.count("`") == 2 else line)
    assert not any("{" in line for line in left if "`" not in line)
    assert not any("<" in line.replace("< ", "") for line in left if "`" not in line)
    assert "{{" not in body
    assert "{%" not in body


@pytest.mark.parametrize("parts", [[], [("", "x")], [("x", " \n ")], [("a", "b"), ("c", "")]])
def test_nothing_to_publish_is_said(parts: list[tuple[str, str]]) -> None:
    assert build_file(parts, folder=FOLDER, day=DAY, review_id=REVIEW) == Refusal(FileCode.EMPTY)


def test_a_very_long_text_is_refused_and_a_hostile_one_is_checked_quickly() -> None:
    assert refused("a" * MAX_FILE_CHARS) is FileCode.TOO_LONG
    started = time.monotonic()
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
    assert time.monotonic() - started < 4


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
