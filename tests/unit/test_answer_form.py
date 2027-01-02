"""Slips of form in an answer that lose nothing are read as meant, so a whole review is never lost to them.

2 Jan 2027: a second try of the Code Reviewer was refused for its blocks, then for "sources: github.read",
then for a first finding that was only a heading, and the run ended with nothing. All texts made up.
"""

from __future__ import annotations

import time

import pytest

from agentzaaheen.core.runner.answer_form import blocks, named_tools, step_of, tidy, with_headings
from agentzaaheen.core.runner.shape import ShapeRefusal
from agentzaaheen.core.runner.source_prices import SourcePrices
from agentzaaheen.core.runner.tool_loop import Answer, StepShape
from tests.unit.test_agent_quality import _spec

TOOLS = {"github.read": _spec("github.read"), "web.read": _spec("web.read")}
SEEN = "Project: Teapot, pull request #7: open, from x into main\n--- src/list.ts (modified, +1 -0)"
ONE = "title: Token in the log\nkind: risk\nseverity: P2\nsources: none\nLine 12 logs the token."
TWO = "title: No test\nkind: info\nseverity: P3\nsources: none\nNo test file is among them."


def shape(seen: str = SEEN, read: tuple[str, ...] = ("github.read",)) -> StepShape:
    return StepShape(TOOLS, seen, calls_left=3, read=read)


def good(text: str, **more: tuple[str, ...]) -> Answer:
    said = shape(**more).check(text)  # type: ignore[arg-type]
    assert isinstance(said, Answer)
    return said


# ---- the blocks


def test_code_quoted_inside_the_answer_does_not_end_it() -> None:
    body = "Line 12:\n```ts\nlog(token)\n```\nTake it out."
    assert good(f"```answer\ntitle: T\nsources: none\n{body}\n```").body == body
    bare = "Line 12:\n```\nlog(token)\n```\nTake it out."
    assert good(f"```answer\ntitle: T\nsources: none\n{bare}\n```").body == bare


def test_what_stands_after_the_answer_is_not_part_of_it() -> None:
    assert good("```answer\ntitle: T\nsources: none\nFine.\n```\nI hope this helps.").body == "Fine."
    assert good("```answer\ntitle: T\nsources: none\nFine.\n```\n```json\n{}\n```").body == "Fine."


def test_an_answer_that_never_ends_is_still_refused() -> None:
    with pytest.raises(ShapeRefusal):
        shape().check("```answer\ntitle: T\nsources: none\nCode:\n```ts\nlog(1)\n```\nand then it was cu")


def test_the_word_block_after_answer_is_read_over() -> None:
    assert good("```answer block\ntitle: T\nsources: none\nFine.\n```").title == "T"


def test_findings_in_blocks_of_their_own_are_one_answer() -> None:
    said = good(f"```answer\n{ONE}\n```\n\n```answer\n{TWO}\n```")
    assert [a.title for a in said.findings] == ["Token in the log", "No test"]


def test_blocks_with_words_between_them_or_a_call_beside_one_are_still_refused() -> None:
    call = '```tool\nname: github.read\nargs: {"pr": 7}\n```'
    for text in (
        f"```answer\n{ONE}\n```\nOr rather:\n```answer\n{TWO}\n```",
        f"```answer\n{ONE}\n```\n```answer\nsources: none\nNo title.\n```",
        f"{call}\n```answer\n{ONE}\n```",
        f"{call}\n{call}",
        f"```answer\n{ONE}\n```\n```answer\ndeclined: not mine\n```",
    ):
        with pytest.raises(ShapeRefusal) as refused:
            shape().check(text)
        assert refused.value.code == "loop.one_block"


def test_blocks_are_read_as_before_where_nothing_is_nested() -> None:
    assert blocks("```tool\nname: a.b\n```") == [("tool", "name: a.b\n")]
    assert blocks("```answer\na```") == [("answer", "a")]
    assert blocks("words ```ts\nx\n``` words") == []
    assert blocks("```answer\na\n```answer") == [("answer", "a\n")]
    assert blocks("```answer\na\n```tool\nname: x\n```") == [("answer", "a\n"), ("tool", "name: x\n")]
    assert step_of("words") is None


def test_of_two_versions_of_one_answer_only_the_last_is_kept() -> None:
    first = "title: Daily summary\nsources: none\nAll is fine."
    last = "title: Daily summary (corrected)\nsources: none\nThe service is down."
    for one, two in ((first, last), (last.replace("down", "up"), last), (last, first)):
        said = good(f"```answer\n{one}\n```\n\n```answer\n{two}\n```")
        assert said.more == ()
        assert said.body == two.rpartition("\n")[2]


@pytest.mark.parametrize(
    ("one", "two"),
    [
        ("Disk usage", "Disk usage alert fixed"),
        ("SSL certificate", "SSL certificate updated on the blog"),
        ("SSL certificate", "SSL certificate updated"),
        ("Login page", "Login page not updated"),
        ("Payments API", "Payments API v2 drops refunds"),
        ("Backups fixed", "Backups"),
        ("Backups", "Final backups"),
    ],
)
def test_a_word_like_fixed_makes_no_later_version(one: str, two: str) -> None:
    text = "".join(f"```answer\ntitle: {t}\nsources: none\nIt says so.\n```\n" for t in (one, two))
    said = good(text)
    assert [said.title, *(more.title for more in said.more)] == [one, two]


# ---- a heading with no text


def test_a_finding_that_is_only_a_heading_gives_its_title_to_the_next_one() -> None:
    head = "title: Review of PR #7\nkind: info\nseverity: P3\nsources: none\nboard: project: PR 7 needs work"
    said = good(f"```answer\n{head}\n---\n{ONE}\n---\n{TWO}\n```")
    assert [a.title for a in said.findings] == ["Token in the log", "No test"]
    assert said.body == "Review of PR #7\nLine 12 logs the token."
    assert said.board is not None
    assert said.board.body == "PR 7 needs work"


@pytest.mark.parametrize(
    "rated", ["kind: risk\nseverity: P3", "severity: P2", "kind: incident", "severity: P1"]
)
def test_a_title_alone_that_is_rated_stays_a_finding_of_its_own(rated: str) -> None:
    said = good(f"```answer\ntitle: Token in the log\n{rated}\nsources: none\n---\n{TWO}\n```")
    assert [(a.title, a.body) for a in said.findings] == [
        ("Token in the log", "Token in the log"),
        ("No test", "No test file is among them."),
    ]
    assert (said.kind.value, said.severity.value) != ("info", "P3")


def test_a_heading_at_the_end_goes_to_the_finding_before_it() -> None:
    last = "title: PR #6 was not read\nsources: none"
    assert good(f"```answer\n{ONE}\n---\n{last}\n```").body == "Line 12 logs the token.\nPR #6 was not read"


def test_an_answer_of_headings_only_is_still_empty() -> None:
    head = "title: Review\nsources: none"
    for text in (head, f"{head}\n---\n{head}"):
        with pytest.raises(ShapeRefusal) as refused:
            shape().check(f"```answer\n{text}\n```")
        assert refused.value.code == "loop.empty"
    assert with_headings([ONE]) == [ONE]


# ---- the sources line


@pytest.mark.parametrize(
    "said",
    ["github.read", "GitHub", "(GitHub)", "github.read, github.read", "github.read (pull request #7)",
     "`github.read`: PR 7, src/list.ts", "None.", "n/a", "-", "none (github.read)"],
)  # fmt: skip
def test_a_sources_line_that_names_only_what_was_read_is_none(said: str) -> None:
    found = good(f"```answer\ntitle: T\nsources: {said}\nLine 12 logs it [1].\n```")
    assert (found.sources, found.body) == ((), "Line 12 logs it.")


def test_its_numbers_go_too_when_a_description_held_a_link() -> None:
    seen = f"{SEEN}\nSee https://teapot-notes.com/why"
    said = shape(seen).check("```answer\ntitle: T\nsources: github.read\nLine 12 logs it [1].\n```")
    assert isinstance(said, Answer)
    assert said.body == "Line 12 logs it."


@pytest.mark.parametrize(
    "said",
    ["supabase.read", "a.example and b", "github.read and a friend", "src/list.ts",
     "github.read, src/other.ts", "web.read", "the log"],
)  # fmt: skip
def test_any_other_words_are_sent_back_first(said: str) -> None:
    with pytest.raises(ShapeRefusal) as refused:
        good(f"```answer\ntitle: T\nsources: {said}\nFine.\n```", read=("github.read", "web.read"))
    assert refused.value.code == "loop.bad_sources"


def test_a_page_shown_by_a_tool_is_still_asked_for_as_a_link() -> None:
    assert not named_tools("mcp.pages.find, teapot.com/a", ["mcp.pages.find"], "https://teapot.com/a")
    assert named_tools("mcp.pages.find", ["mcp.pages.find"], "")


def test_on_the_last_try_words_on_the_sources_line_go_with_a_note() -> None:
    step = shape()
    words = "```answer\ntitle: T\nsources: my own reading\nFine.\n```"
    for _ in range(2):
        with pytest.raises(ShapeRefusal):
            step.check(words)
    last = step.check(words)
    assert isinstance(last, Answer)
    assert last.sources == ()
    assert "Its sources line held words, not links, so it was left out." in last.notes


# ---- no answer is lost


def test_an_earlier_try_that_would_pass_as_the_last_one_is_used_when_the_last_is_worse() -> None:
    step = shape()
    words = "```answer\ntitle: T\nsources: my own reading\nFine.\n```"
    for text in ("no block", words):
        with pytest.raises(ShapeRefusal):
            step.check(text)
    last = step.check("```answer\ntitle: T\nsources: none\n```")
    assert isinstance(last, Answer)
    assert last.body == "Fine."


def test_an_invented_link_is_not_saved_that_way_and_the_last_reason_stands() -> None:
    step = shape()
    made_up = "```answer\ntitle: T\nsources: https://made-up-teapots.com\nFine [1].\n```"
    for text in (made_up, '```tool\nname: no.tool\nargs: {"q": 1}\n```'):
        with pytest.raises(ShapeRefusal):
            step.check(text)
    with pytest.raises(ShapeRefusal) as refused:
        step.check("no block")
    assert refused.value.code == "loop.one_block"


# ---- junk


def test_a_stray_block_line_and_rules_at_the_ends_go() -> None:
    said = good("```answer\ntitle: T\nsources: none\n---\nOne.\n\nblock\nTwo.\n---\n```")
    assert said.body == "One.\n\nTwo."


def test_words_that_only_look_like_junk_stay() -> None:
    for text in (
        "Verdict: block",
        "block: it leaks the token",
        "- block\n- allow",
        "One.\n---\nTwo.",
        "Block",
    ):
        assert tidy(text) == text


def test_an_index_in_quoted_code_is_no_source_number() -> None:
    assert good("```answer\ntitle: T\nsources: none\nLine 3 reads `rows[1].id` [1].\n```").body == (
        "Line 3 reads `rows[1].id`."
    )


def test_hostile_text_is_fast() -> None:
    odd = ("```" * 6_600, "```answer\n" * 2_000, "---\n" * 5_000, "title: a\n---\n" * 1_500,
           "block\n" * 3_000, "`" * 20_000, "`a[1]" * 4_000, "github.read " * 1_600,
           "(" * 20_000)  # fmt: skip
    for text in odd:
        began = time.perf_counter()
        blocks(text)
        tidy(text)
        with_headings(text.split("---"))
        named_tools(text, ["github.read"], text)
        assert time.perf_counter() - began < 0.3


def test_an_earlier_answer_with_two_faults_is_used_too() -> None:
    pages = ("https://alpha-teapots.com", "https://beta-teapots.com")
    prices = SourcePrices()
    prices.opened(pages[0], "Alpha costs $20.")
    prices.opened(pages[1], "Beta costs $35.")
    step = StepShape(TOOLS, " ".join(pages), calls_left=3, prices=prices)
    faulty = f"```answer\ntitle: T\nsources: {', '.join(pages)}\nBeta: $35 [1].\nAlpha [2].\nMore [7].\n```"
    for text in ("no block", faulty):
        with pytest.raises(ShapeRefusal):
            step.check(text)
    last = step.check("no block")
    assert isinstance(last, Answer)
    assert last.body == "Beta: $35 [1].\nAlpha [2].\nMore ."
    assert any("may be wrong for $35" in note for note in last.notes)
    assert not step.asked_for_source  # it was never told of the price


def test_two_findings_with_alike_titles_are_both_kept() -> None:
    first = "title: PR #41\nsources: none\nIt adds a folder."
    last = "title: Security risk in PR #41\nsources: none\nIt logs the token."
    step = step_of(f"```answer\n{first}\n```\n\n```answer\n{last}\n```")
    assert step is not None
    assert "It adds a folder." in step[1]
    assert "It logs the token." in step[1]
