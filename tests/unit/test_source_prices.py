"""A price's source number must point at a page that shows it (live run, 22 Dec 2026).

An answer comparing two price pages gave product B's prices the number of product A's page. The
check sends that back once, never fails a run, and stays quiet when it cannot know. Also here: our
own clean-up of the sources line never moves a claim to another link. Every name and price is made up.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest

from agentzaaheen.core.api.findings_reads import FINDINGS_READ_SPEC, findings_text
from agentzaaheen.core.policy.board import SYSTEM_SEAT
from agentzaaheen.core.runner.agent import AgentResult
from agentzaaheen.core.runner.door import ToolAnswer, wrapped
from agentzaaheen.core.runner.shape import CheckedModel, ShapeRefusal, refusal_words
from agentzaaheen.core.runner.source_prices import MAX_NAMED, SourcePrices
from agentzaaheen.core.runner.tool_loop import (
    FINDINGS_READ,
    TEAM_FIRST,
    TEAM_LEFT_OUT,
    TEAM_TELL,
    TEAM_UNREAD,
    TEAM_UNTOLD,
    WEB_READ,
    WEB_SEARCH,
    Answer,
    StepShape,
    ToolLoopWork,
    messages_for,
)
from agentzaaheen.core.sdk import DataClass
from agentzaaheen.core.sdk.own_notes import NOTES_HEAD
from agentzaaheen.core.store import TeamFinding
from tests.unit.test_agent_quality import RESEARCH

A, B, C = "https://alpha.example/pricing", "https://beta.example/plans", "https://news.example/item"
PAGE_A = f"Title: Alpha\nAddress: {A}\n\nBasic $20 a month\nTeam $49"
PAGE_B = f"Title: Beta\nAddress: {B}\n\nStarter\n$\n35\nScale $1,200.00 a year\nFree $0"
FOUND = f"[1] Alpha\nAddress: {A}\nFrom $20\n\n[2] News\nAddress: {C}\nBeta now costs $35"
SEEN = "\n".join((PAGE_A, PAGE_B, FOUND))
LINKS = {1: A, 2: B, 3: C}


def prices() -> SourcePrices:
    seen = SourcePrices()
    seen.opened(A, PAGE_A)
    seen.opened(B, PAGE_B)
    seen.answered(FOUND)
    return seen


def block(body: str, sources: str = f"{A}, {B}") -> str:
    return f"```answer\ntitle: Prices\nsources: {sources}\n{body}\n```"


def shape(**more: bool) -> StepShape:
    return StepShape(RESEARCH, SEEN, calls_left=2, prices=prices(), **more)  # type: ignore[arg-type]


def kept(step: StepShape, reply: str) -> Answer:
    found = step.check(reply)
    assert isinstance(found, Answer)
    return found


# ---- which amounts are named ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "Beta Starter is $35 [1].",
        "Beta Scale is $1,200 [1].",
        "Beta Scale is USD 1200 [1].",
        "Beta Scale is 1 200 USD [1].",
        "Beta Scale is US$1.2k [1].",
    ],
)
def test_an_amount_only_another_opened_page_shows_is_named_with_the_right_number(line: str) -> None:
    (wrong,) = prices().misplaced(line, LINKS)
    assert (wrong.cited, wrong.right) == ((1,), (2,))
    assert wrong.said in line


@pytest.mark.parametrize(
    "line",
    [
        "Beta Starter is $35 [2].",  # right
        "Beta Scale is $1,200 [2].",
        "Beta Starter is $35 [1, 2].",  # one of the cited pages shows it
        "Beta Starter is $35 [1][2].",
        "Beta Starter is $35 [3].",  # not opened, but its search excerpt shows it
        "Both together are $55 [1].",  # worked out: no page shows it
        "Beta is €35 [1].",  # another currency: no page shows it
        "Beta has a $0 plan [1].",
        "Beta has a Free plan [1].",
        "Beta Starter is $35.",  # no source number on the line
        "Beta has 35 users [1].",  # not money
        "Beta Starter is $35 [9].",  # a number that points at nothing is another check's
    ],
)
def test_a_right_an_unknown_or_a_free_amount_is_never_named(line: str) -> None:
    assert prices().misplaced(line, LINKS) == ()


@pytest.mark.parametrize(
    ("page", "said"),
    [
        ("AED 99", "99 AED"),
        ("Dhs. 99", "AED 99.00"),
        ("99 €", "€99"),
        ("€1.200,50", "EUR 1,200.50"),
        ("19,99 €", "€19.99"),
        ("£3 million", "£3M"),
        ("A$25", "$25"),
        ("$20 100 GB", "$20"),  # "20 100" may be two numbers
        ("Users: 20 $30", "$30"),
    ],
)
def test_the_same_amount_written_another_way_is_the_same(page: str, said: str) -> None:
    seen = SourcePrices()
    seen.opened(A, "nothing")
    seen.opened(B, page)
    assert [w.said for w in seen.misplaced(f"It is {said} [1].", LINKS)] == [said]
    assert seen.misplaced(f"It is {said} [2].", LINKS) == ()


def test_a_number_between_two_prices_is_read_as_the_second_ones() -> None:
    seen = SourcePrices()
    seen.opened(A, "nothing")
    seen.opened(B, "Users: 20 $30")
    assert seen.misplaced("It is $20 [1].", LINKS) == ()


def test_a_page_is_known_by_the_address_it_ended_at_and_the_one_asked_for() -> None:
    seen = SourcePrices()
    seen.opened("https://beta.example/old#top", PAGE_B)
    assert seen.misplaced("It is $35 [1].", {1: "https://beta.example/old/"}) == ()
    assert seen.misplaced("It is $35 [1].", {1: B}) == ()


def test_only_so_many_amounts_are_named_each_once() -> None:
    seen = SourcePrices()
    seen.opened(A, "nothing")
    seen.opened(B, " ".join(f"${n}" for n in range(1, 20)))
    line = " ".join(f"${n}" for n in range(1, 20))
    assert len(seen.misplaced(f"{line} [1]\n{line} [1]", LINKS)) == MAX_NAMED


def test_a_hostile_page_is_searched_quickly() -> None:
    seen = SourcePrices()
    for text in ("1" * 200_000, "1," * 100_000, "$" * 200_000, "$ " * 100_000, "111 " * 50_000):
        seen.opened(A, text)


# ---- sent back once, never a failed run --------------------------------------------------------------


def test_a_wrong_source_number_goes_back_once_naming_the_amount_and_the_right_number() -> None:
    step = shape()
    with pytest.raises(ShapeRefusal) as refused:
        step.check(block("- Alpha: $20 [1].\n- Beta: $35 [1]."))
    assert refused.value.code == "loop.wrong_source"
    assert "$35 is not on the page of [1]; source [2] does" in refused.value.tell
    assert "$20" not in refused.value.tell
    assert "Starter" not in refused.value.tell  # never the page's words
    fixed = kept(step, block("- Alpha: $20 [1].\n- Beta: $35 [2]."))
    assert (fixed.sources, fixed.notes) == ((A, B), ())
    assert "price" in refusal_words("loop.wrong_source")


def test_a_second_answer_with_the_fault_is_kept_with_a_note() -> None:
    step = shape()
    wrong = block("- Alpha: $20 [1].\n- Beta: $35 and $1,200 [1].")
    with pytest.raises(ShapeRefusal):
        step.check(wrong)
    note = "The source number may be wrong for $35, $1,200: another page opened shows it."
    assert note in kept(step, wrong).notes
    assert note in kept(shape(price_asked=True), wrong).notes  # asked in an earlier step of this run


def test_a_page_that_is_not_on_the_sources_line_is_named_by_its_link() -> None:
    with pytest.raises(ShapeRefusal) as refused:
        shape().check(block("Beta: $35 [1].", A))
    assert f"the page you opened at {B} does: add it to your sources line" in refused.value.tell


def test_each_finding_is_checked_against_its_own_sources_line() -> None:
    two = block(f"Alpha: $20 [1].\n---\ntitle: Beta\nsources: {A}, {B}\nBeta: $35 [1].", A)
    with pytest.raises(ShapeRefusal) as refused:
        shape().check(two)
    assert "finding 2: $35 is not on the page of [1]; source [2] does" in refused.value.tell


def test_the_answer_is_kept_when_every_later_try_is_unusable() -> None:
    step = shape()
    with pytest.raises(ShapeRefusal):
        step.check(block("Beta: $35 [1]."))
    with pytest.raises(ShapeRefusal) as second:
        step.check("no block")
    assert second.value.code == "loop.one_block"
    last = kept(step, "no block")  # the run would end here with nothing
    assert last.body == "Beta: $35 [1]."
    assert any("may be wrong for $35" in note for note in last.notes)


def test_the_last_try_is_never_lost_to_this_check() -> None:
    step = shape()
    for _ in range(2):
        with pytest.raises(ShapeRefusal):
            step.check("no block")
    assert kept(step, block("Beta: $35 [1].")).body == "Beta: $35 [1]."


# ---- our own renumbering ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sources", "body"),
    [
        (f"{A}, {B}", "Alpha $20 [1]. Beta $35 [2]."),
        (f"{C}, {A}, {B}", "Alpha $20 [2]. Beta $35 [3]."),  # an uncited link before them is dropped
        (f"{A}, {A}/, {B}", "Alpha $20 [2]. Beta $35 [3]."),  # one page listed twice keeps both places
        (f"[2] {B}, [1] {A}", "Alpha $20 [1]. Beta $35 [2]."),  # its own labels, out of order
        (f"\n5. {B}\n3. {A}", "Alpha $20 [3]. Beta $35 [5]."),  # numbered as the search showed them
        (f"[7] {A}, [9] {B}", "Alpha $20 [1]. Beta $35 [2]."),  # labels its text does not use: by place
        (f"[1] {A}, [1] {B}", "Alpha $20 [1]. Beta $35 [2]."),  # labels that repeat: by place
        (f"[1] {A}, {B}", "Alpha $20 [1]. Beta $35 [2]."),  # not every link has one: by place
    ],
)
def test_our_renumbering_keeps_every_claim_on_the_link_the_model_gave_it(sources: str, body: str) -> None:
    answer = kept(shape(), block(body, sources))
    first, second = answer.body.split(". ")
    assert answer.sources[int(first[-2]) - 1] == A
    assert answer.sources[int(second[-3]) - 1] == B


def test_the_prompt_asks_for_every_plan_a_page_shows() -> None:
    system = messages_for({}, (), "x")[0]["content"]
    assert "include every one it shows, or say which you left out" in system


# ---- a whole run ----------------------------------------------------------------------------------


class Scripted:
    """A model that gives ``replies`` in order and keeps the last message of each ask."""

    def __init__(self, replies: Sequence[str]) -> None:
        self.replies = list(replies)
        self.told: list[str] = []

    async def chat(
        self, messages: Sequence[Mapping[str, str]], *, max_tokens: int, temperature: float
    ) -> str:
        self.told.append(messages[-1]["content"])
        return self.replies.pop(0)


class Door:
    """The two web tools over the made-up pages."""

    tools = tuple(RESEARCH.values())
    cannot_run: tuple[str, ...] = ()
    closed: tuple[str, ...] = ()
    state = SimpleNamespace(data_class=DataClass.PUBLIC)

    async def use(self, tool: str, args: Mapping[str, object], *, target: object = None) -> ToolAnswer:
        text = FOUND if tool == WEB_SEARCH else {A: PAGE_A, B: PAGE_B}[str(args["url"])]
        return ToolAnswer(allowed=True, text=wrapped(f"tool:{tool}", text))


def run(
    replies: Sequence[str], door: Door | None = None, task: str = "Compare prices."
) -> tuple[AgentResult, Scripted]:
    model = Scripted(replies)
    ticket = SimpleNamespace(
        model=CheckedModel(model, role="research", run_id="r"), door=door or Door(), pack={}, board=(),
        seat=SYSTEM_SEAT,
        lessons=(), past=(), facts=None, started_at=datetime(2026, 12, 22, tzinfo=UTC), run_id=UUID(int=1),
    )  # fmt: skip
    return asyncio.run(ToolLoopWork("research", task).run(ticket)), model  # type: ignore[arg-type]


class TeamDoor(Door):
    """A run that may read the team's findings."""

    tools = (FINDINGS_READ_SPEC,)

    async def use(self, tool: str, args: Mapping[str, object], *, target: object = None) -> ToolAnswer:
        return ToolAnswer(allowed=True, text=wrapped(f"tool:{tool}", "no findings"))


@pytest.mark.parametrize(
    ("opened", "body", "noted"),
    [
        (False, "The team found nothing new.", True),
        (True, "The team found nothing new.", False),
        (False, "Sales are up.", False),
    ],
)
def test_words_about_the_team_without_its_findings_are_said_to_rest_on_nothing(
    opened: bool, body: str, noted: bool
) -> None:
    replies = [_call(FINDINGS_READ, "{}")] if opened else []
    found, _ = run([*replies, f"```answer\ntitle: News\nsources: none\n{body}\n```"], TeamDoor())
    assert (TEAM_UNREAD in found.findings[0].body) is noted


def _call(tool: str, args: str) -> str:
    return f"```tool\nname: {tool}\nargs: {args}\n```"


ASKS_TEAM = "How did sales change over 30 days, and what has the team already found about it?"
SALES = "```answer\ntitle: Sales\nsources: none\nSales are up.\n```"
WITH_TEAM = "```answer\ntitle: Sales\nsources: none\nSales are up. The team found nothing.\n```"


def test_a_task_that_asks_what_the_team_found_goes_back_once_to_look() -> None:
    found, model = run([SALES, _call(FINDINGS_READ, '{"days": 30}'), WITH_TEAM], TeamDoor(), ASKS_TEAM)
    assert model.told[1] == TEAM_FIRST
    body = found.findings[0].body
    assert "The team found nothing" in body
    assert TEAM_UNREAD not in body
    assert TEAM_LEFT_OUT not in body


def test_an_answer_that_still_leaves_the_team_out_is_kept_and_says_so() -> None:
    found, model = run([SALES, SALES], TeamDoor(), ASKS_TEAM)
    assert len(model.told) == 2
    assert f"({TEAM_LEFT_OUT})" in found.findings[0].body


def test_an_answer_that_looked_but_does_not_say_what_the_team_found_goes_back_once() -> None:
    look = _call(FINDINGS_READ, '{"days": 30}')
    found, model = run([look, SALES, WITH_TEAM], TeamDoor(), ASKS_TEAM)
    assert model.told[2] == TEAM_TELL
    assert "The team found nothing" in found.findings[0].body
    assert TEAM_UNTOLD not in found.findings[0].body

    found, model = run([look, SALES, SALES], TeamDoor(), ASKS_TEAM)  # never a third time: a note instead
    assert len(model.told) == 3
    assert f"({TEAM_UNTOLD})" in found.findings[0].body

    found, model = run([look, SALES], TeamDoor(), "What changed in sales?")  # nobody asked for it
    assert len(model.told) == 2
    assert TEAM_UNTOLD not in found.findings[0].body


DENIES = (
    "```answer\ntitle: Sales\nsources: none\nSales are up. "
    "No new trends have been reported by the team in the last 7 days.\n```"
)
SAYS = "```answer\ntitle: Sales\nsources: none\nSales are up. The team found the same on 22 December.\n```"


class SalesDoor(TeamDoor):
    """The team has one finding about sales and one about something else, in findings.read's real words."""

    async def use(self, tool: str, args: Mapping[str, object], *, target: object = None) -> ToolAnswer:
        rows = [
            TeamFinding(
                datetime(2026, 12, 22, 8, 10, tzinfo=UTC), "analytics", "info", "P3", "open", t, "Steady."
            )
            for t in ("Sales and Subscriber Trends", "Welcome email")
        ]
        text = findings_text(rows, since=datetime(2026, 12, 15, tzinfo=UTC), days=7, role=None)
        return ToolAnswer(allowed=True, text=wrapped(f"tool:{tool}", text))


def test_an_answer_that_denies_what_the_team_found_is_corrected_once() -> None:
    look = _call(FINDINGS_READ, '{"days": 7}')
    found, model = run([look, DENIES, SAYS], SalesDoor(), ASKS_TEAM)
    assert "1 of the findings you read" in str(model.told[2])
    assert "by analytics" in str(model.told[2])
    assert "Subscriber Trends" not in str(model.told[2])  # a title is an agent's words: never repeated
    assert "The team does have findings" not in found.findings[0].body

    found, model = run([look, DENIES, DENIES], SalesDoor(), ASKS_TEAM)  # never a third time: a note
    assert len(model.told) == 3
    assert "The team does have findings with a title about this: 1" in found.findings[0].body

    found, model = run([look, DENIES], TeamDoor(), ASKS_TEAM)  # it really found nothing
    assert len(model.told) == 2
    assert "The team does have findings" not in found.findings[0].body


@pytest.mark.parametrize(
    ("body", "denied"),
    [
        ("No new trends have been reported by the team in the last 7 days.", True),
        ("The team found nothing about this.", True),
        ("The team has not reported anything on sales.", True),
        ("The team found the same on 22 December, with no change since.", False),
        ("Analytics, on our team, reported 2 sales.", False),
    ],
)
def test_only_words_that_say_the_team_found_nothing_are_a_denial(body: str, denied: bool) -> None:
    answer = f"```answer\ntitle: Sales\nsources: none\n{body}\n```"
    found, _ = run([_call(FINDINGS_READ, "{}"), answer, answer], SalesDoor(), ASKS_TEAM)
    assert ("The team does have findings" in found.findings[0].body) is denied


def test_an_answer_sent_back_to_look_is_kept_when_no_later_one_is_usable() -> None:
    found, _ = run([SALES, "no block", "no block", "no block"], TeamDoor(), ASKS_TEAM)
    assert found.findings[0].body.startswith("Sales are up.")


@pytest.mark.parametrize(
    ("task", "sent_back"),
    [
        ("What did the agents find? List the team's findings.", True),
        ("Summarise the findings of the team.", True),
        ("How many people are in a support team?", False),
        ("What changed in sales?", False),
    ],
)
def test_only_a_task_that_asks_what_the_team_found_is_sent_back(task: str, sent_back: bool) -> None:
    _, model = run([SALES, SALES], TeamDoor(), task)
    assert (len(model.told) == 2) is sent_back


OPENED = (
    _call(WEB_SEARCH, '{"q": "prices"}'),
    _call(WEB_READ, f'{{"url": "{A}"}}'),
    _call(WEB_READ, f'{{"url": "{B}"}}'),
)
WRONG = block("- Alpha: $20 [1].\n- Beta: $35 [1].")


def test_a_run_fixes_its_source_number_when_told() -> None:
    result, model = run((*OPENED, WRONG, block("- Alpha: $20 [1].\n- Beta: $35 [2].")))
    assert "$35 is not on the page of [1]; source [2] does" in model.told[-1]
    (finding,) = result.findings
    day = f"{NOTES_HEAD}\n(The pages it opened for these prices were read on 2026-12-22 (UTC).)"
    assert finding.body == f"- Alpha: $20 [1].\n- Beta: $35 [2].\n\n{day}"
    assert [e.url for e in finding.evidence if e.url] == [A, B]


def test_a_run_is_asked_only_once_even_when_it_opens_another_page_between() -> None:
    result, model = run((*OPENED, WRONG, OPENED[2], WRONG))
    assert len(model.told) == 6
    (finding,) = result.findings
    assert "(The source number may be wrong for $35: another page opened shows it.)" in finding.body
