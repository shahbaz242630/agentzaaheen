"""A post that stays within the project's brief needs no link; a fact from outside always does. All made up.

What the third trial with the real reviewer model showed (31 Dec 2026): it called such a post ready, and code
lowered it for citing no web page, because the writer had used the web. So no such post could ever pass.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from dataclasses import fields, replace

import pytest

from agentzaaheen.core.registry.roles import load_roles
from agentzaaheen.core.runner.chain_review import (
    ANSWER_SHAPE,
    NO_SOURCE_POINT,
    OUTSIDE,
    OUTSIDE_POINT,
    OWN_NOTE,
    RESTATED_POINT,
    UNREAD_POINT,
    OutsideFacts,
    Review,
    ShapeFault,
    capped,
    read_review,
)
from agentzaaheen.core.runner.tool_loop import GIVEN_ONLY, NOTHING_READ, PLACE_RULE
from agentzaaheen.core.sdk import Evidence, Finding
from agentzaaheen.core.store import ChainReview, ReviewVerdict
from agentzaaheen.plugins.roles import STARTER_ROLES
from tests.unit.test_chain_review import CHAIN, RUN, SPACE, TASK, Claude, Data, reviewer
from tests.unit.test_review_trial_faults import BRIEF, Gate
from tests.unit.test_run_record import made

NONE, LINKED, UNLINKED = OutsideFacts
READY = Review(ReviewVerdict.READY, "It stays within the brief.", (), NONE)
WEB = ("tool:web.search", "tool:web.read")


def post(*marks: str, links: int = 0) -> Finding:
    found = made(*marks, body="Teapot keeps recipes on your own phone.")
    urls = tuple(Evidence(url=f"https://a.example/{n}") for n in range(links))
    return found.model_copy(update={"evidence": (*urls, *found.evidence)})


def answer(**more: object) -> str:
    return json.dumps({"verdict": "ready", "summary": "Fine.", "points": [], **more})


# ---- what the reviewer says


@pytest.mark.parametrize("value", list(OutsideFacts))
def test_the_reviewer_says_whether_there_are_outside_facts(value: OutsideFacts) -> None:
    found = read_review(answer(outside_facts=value.value))
    assert isinstance(found, Review)
    assert (found.verdict, found.outside) == (ReviewVerdict.READY, value)


@pytest.mark.parametrize(
    "more", [{}, *({"outside_facts": v} for v in ("None", "maybe", "", None, False, ["none"]))]
)
def test_not_said_or_said_in_another_word_counts_as_unlinked(more: dict[str, object]) -> None:
    found = read_review(answer(**more))
    assert isinstance(found, Review)
    assert found.outside is UNLINKED
    assert capped(found, 1, [post("tool:github.read")]).points == (OUTSIDE_POINT,)


def test_any_other_key_is_still_refused() -> None:
    assert read_review(answer(outside_facts="none", approve=True)) is ShapeFault.KEYS


# ---- what code makes of it


def test_a_post_within_the_brief_passes_although_the_writer_used_the_web() -> None:
    assert capped(READY, 1, [post(*WEB)], brief=True) is READY


@pytest.mark.parametrize(
    ("outside", "brief", "point"),
    [
        (NONE, False, NO_SOURCE_POINT),  # no brief was given: nothing it could rest on
        (LINKED, True, NO_SOURCE_POINT),  # it says linked, and there is no link
        (UNLINKED, True, NO_SOURCE_POINT),
    ],
)
def test_web_work_without_a_link_is_lowered_in_every_other_case(
    outside: OutsideFacts, brief: bool, point: str
) -> None:
    kept = capped(replace(READY, outside=outside), 1, [post(*WEB)], brief=brief)
    assert (kept.verdict, kept.points) == (ReviewVerdict.NEEDS_CHANGES, (point,))


def test_an_outside_fact_without_its_link_is_always_lowered_also_beside_other_links() -> None:
    unlinked = replace(READY, outside=UNLINKED)
    for found in (post(*WEB, links=2), post("tool:github.read")):
        assert capped(unlinked, 1, [found], brief=True).points == (OUTSIDE_POINT,)
    assert capped(unlinked, 1, [post()], unable=True, brief=True).points == (OUTSIDE_POINT,)
    linked = replace(READY, outside=LINKED)
    assert capped(linked, 1, [post(*WEB, links=1)]) is linked
    assert capped(linked, 1, [post("tool:github.read")]).points == (OUTSIDE_POINT,)  # linked to what?


def test_none_excuses_no_result_that_read_nothing_or_only_restates() -> None:
    unread = made(body=f"All fine.\n\n({NOTHING_READ})")
    assert capped(READY, 1, [unread], brief=True).points == (UNREAD_POINT,)
    given = made(
        body=f"All fine.\n\n({GIVEN_ONLY.format(day='2027-01-01')})"
    )  # the facts alone: no tool used
    assert capped(READY, 1, [given], brief=True).points == (UNREAD_POINT,)
    assert capped(READY, 2, [post()], brief=True).points == (RESTATED_POINT,)


def test_only_a_ready_verdict_is_ever_touched() -> None:
    for verdict in (ReviewVerdict.NEEDS_CHANGES, ReviewVerdict.DO_NOT_USE):
        said = Review(verdict, "No.", ("Fix it.",))
        assert capped(said, 1, [post(*WEB)]) is said


# ---- the whole way


def _review(claude: Claude, brief: str = BRIEF) -> ChainReview:
    one_step = replace(CHAIN, steps=CHAIN.steps[:1])
    looked = reviewer(Data([post(*WEB)]), claude)
    kept = asyncio.run(looked.review(SPACE, one_step, TASK, RUN, tainted=False, brief=brief))
    assert kept is not None
    return kept


def test_the_exception_needs_a_brief_that_the_reviewer_was_really_shown() -> None:
    said = answer(outside_facts="none")
    assert _review(Claude(said)).verdict is ReviewVerdict.READY
    assert _review(Claude(said), brief="").points == (NO_SOURCE_POINT,)
    assert _review(Gate("free for one family", said)).points == (
        NO_SOURCE_POINT,
    )  # the gate kept the brief here


def test_the_stored_review_keeps_its_shape() -> None:
    assert not [f.name for f in fields(ChainReview) if "outside" in f.name]


# ---- the rules


def _texts() -> Sequence[str]:
    pack = load_roles(STARTER_ROLES).get("board-reviewer")
    assert pack is not None
    return ANSWER_SHAPE, " ".join(pack.files["instructions.md"].split())


def test_both_texts_say_the_same_of_outside_facts_and_of_codes_own_note() -> None:
    for text in _texts():
        assert text.count(OUTSIDE) == 1
        assert text.count(OWN_NOTE) == 1
        assert PLACE_RULE in text
    for always in ("Prices", "competitors", "market numbers", "laws", "other people's opinions"):
        assert always in OUTSIDE
    assert "Research work is never 'none', unless it says that it found nothing" in OUTSIDE
    assert '"outside_facts": "none" | "linked" | "unlinked"}' in ANSWER_SHAPE
    assert "'This answer rests on what ... answered in this run'" in OWN_NOTE
