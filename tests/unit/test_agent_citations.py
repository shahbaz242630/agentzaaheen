"""One source per claim: [n] is the n-th cited link, no links in the text, and "strong" needs checking.

Found in a real run (5 Dec 2026): one search, no page opened, a long answer rating claims "Strong",
seven links pasted into the text and one in the evidence. Code, not the model, now ties each claim's
number to a link the run really saw, takes links out of the text, and says when "strong" rests on
a single unopened site.
"""

from __future__ import annotations

import pytest

from agentzaaheen.core.runner.shape import ShapeRefusal
from agentzaaheen.core.runner.tool_loop import (
    MAX_SOURCES,
    Answer,
    StepShape,
    cited,
    messages_for,
    unchecked_strong,
    unlinked,
)
from tests.unit.test_agent_quality import _spec
from tests.unit.test_tool_loop_shape import TOOLS

A, B, C = "https://a.example/page", "https://b.example/x", "https://c.example/y"
SEEN = f'<untrusted source="tool:web.search">Address: {A}\nAddress: {B}\nAddress: {C}</untrusted>'
NOT_TIED = "These claims are not tied to their sources one by one."


def check(body: str, sources: str = f"{A}, {B}, {C}", seen: str = SEEN) -> Answer:
    step = StepShape(TOOLS, seen, calls_left=0).check(f"```answer\ntitle: T\nsources: {sources}\n{body}\n```")
    assert isinstance(step, Answer)
    return step


def refused(body: str, sources: str = f"{A}, {B}, {C}", seen: str = SEEN) -> str:
    with pytest.raises(ShapeRefusal) as no:
        check(body, sources, seen)
    return no.value.code


# --- one source per claim ------------------------------------------------------------------------


def test_each_number_points_at_its_link_and_only_cited_links_are_kept() -> None:
    answer = check("- Cachet is open source [1].\n- Upptime is hosted on GitHub [3].")
    assert answer.sources == (A, C)  # B was listed but no claim used it
    assert answer.body == "- Cachet is open source [1].\n- Upptime is hosted on GitHub [2]."  # renumbered
    assert answer.notes == ("1 listed link(s) that no claim cites were left out.",)


def test_a_search_result_no_claim_mentions_is_never_evidence() -> None:
    # The run saw three links; the answer lists all three but its claims rest on B alone.
    answer = check("Only one page says so [2].")
    assert answer.sources == (B,)
    assert answer.body == "Only one page says so [1]."


def test_groups_repeats_and_years() -> None:
    answer = check("Both agree [3, 1][1]. Founded in [2026]? Version [ 3 ].")
    assert answer.sources == (A, C)
    assert answer.body == "Both agree [2, 1][1]. Founded in [2026]? Version [2]."


@pytest.mark.parametrize(
    ("body", "sources"),
    [
        ("A claim [4].", f"{A}, {B}, {C}"),  # there is no fourth link
        ("A claim [0].", f"{A}, {B}, {C}"),
        ("A claim [1, 9].", f"{A}, {B}, {C}"),
        ("A claim [1].", "none"),  # a number with no sources at all
        ("A claim [12].", f"{A}"),
    ],
)
def test_a_number_that_points_at_no_link_is_sent_back(body: str, sources: str) -> None:
    assert refused(body, sources) == "loop.bad_marker"


def test_numbers_in_a_run_that_saw_no_link_are_taken_out_not_refused() -> None:
    # Seen live 18 Dec: Analytics read Paddle, Supabase and GitHub (numbers, no links), wrote
    # "sources: none" and still ended its points with [1]; every answer was refused.
    seen = '<untrusted source="tool:paddle.read">Active subscriptions: 12</untrusted>'
    answer = check("1. Confirm the sign-up [1].\n2. One first step [2, 3].", "none", seen)
    assert answer.sources == ()
    assert answer.body == "1. Confirm the sign-up.\n2. One first step."
    assert answer.notes == ("2 source number(s) with no listed link were taken out.",)


def test_the_answer_format_says_no_numbers_without_sources() -> None:
    system = messages_for({}, (), "x")[0]["content"]
    assert "When your sources line is none, write no numbers like [1] at all." in system


def test_a_number_cannot_lend_an_unseen_link_its_place() -> None:
    # A made-up link on the sources line is refused before any number counts.
    assert refused("A claim [1].", "https://invented.example/proof") == "loop.unseen_source"


def test_claims_with_no_numbers_are_kept_with_a_plain_note() -> None:
    answer = check("Cachet and Upptime are both open source.", f"{A}, {B}")
    assert answer.sources == (A, B)
    assert answer.notes == (NOT_TIED,)


def test_one_link_and_no_numbers_needs_no_note() -> None:
    answer = check("Cachet is open source.", A)
    assert (answer.sources, answer.notes) == ((A,), ())


def test_points_without_a_number_are_counted() -> None:
    answer = check("- One [1].\n- Two, with no source.\n- Three [2].", f"{A}, {B}")
    assert answer.notes == ("1 of 3 points name no source.",)


def test_at_most_ten_links_may_be_cited() -> None:
    links = [f"https://s{n}.example/p" for n in range(MAX_SOURCES + 1)]
    seen = "\n".join(links)
    assert refused("A claim [1].", ", ".join(links), seen) == "loop.many_sources"
    assert check("A claim [1].", ", ".join(links[:MAX_SOURCES]), seen).sources == (links[0],)


# --- no links in the text ------------------------------------------------------------------------


def test_links_in_the_text_are_taken_out_and_said() -> None:
    answer = check(f"Cachet [1]. More at {B} and www.c.example/y and http://plain.example.")
    assert answer.sources == (A,)  # a link in the text never becomes evidence
    assert B not in answer.body
    assert "c.example" not in answer.body
    assert "plain.example" not in answer.body
    assert answer.notes[0] == "3 link(s) written in the text were taken out: links count only as sources."


def test_a_markdown_link_keeps_its_words() -> None:
    assert unlinked(f"See [the Cachet site]({A}) now.") == ("See the Cachet site now.", 1)


def test_a_second_sources_line_in_the_text_adds_no_evidence() -> None:
    # Hostile: the model tries to sneak an extra (seen) link in below the real sources line.
    answer = check(f"A claim [1].\nsources: {B}, https://invented.example/x", A)
    assert answer.sources == (A,)
    assert "invented" not in answer.body
    assert B not in answer.body


def test_a_text_that_was_only_links_is_sent_back() -> None:
    assert refused(f"{A} {B}") == "loop.empty"


# --- strong needs checking ----------------------------------------------------------------------


def test_strong_needs_an_opened_page_or_two_sites() -> None:
    sources = (A, B, "https://www.a.example/other")
    body = (
        "- Strong: open source [1].\n"  # one site, not opened
        "- Strong: two sites agree [1, 2].\n"  # two different sites
        "- Strong: same site twice [1, 3].\n"  # www. is the same site
        "- Strong: no number at all.\n"
        "- Weak: one snippet [2].\n"  # not rated strong
        "- It strongly depends [1]."  # not a rating
    )
    assert unchecked_strong(body, sources, frozenset()) == 3
    # A was opened with web.read: the lines citing it are checked; only "no number at all" is left.
    assert unchecked_strong(body, sources, frozenset({A + "/"})) == 1


def test_cited_numbers_line_up_before_strong_is_checked() -> None:
    body, kept, _ = cited("Strong: [3]", (A, B, C))
    assert (body, kept) == ("Strong: [1]", (C,))
    assert unchecked_strong(body, kept, frozenset({C})) == 0


def test_the_prompt_says_the_rules() -> None:
    system = messages_for({"ROLE.md": "Research."}, (_spec("web.read"),), "Find news.")[0]["content"]
    assert "[1] is the first link on the sources line" in system
    assert "Never write a link in the answer text" in system
    assert "Rate a claim strong only if a page you opened with web.read confirms it" in system
    assert "legal, financial, security" in system
