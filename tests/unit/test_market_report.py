"""What a report on competitors leaves open. Every product, site and price is made up."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest

from agentzaaheen.core.policy.board import SYSTEM_SEAT
from agentzaaheen.core.runner.market_report import asks, mixed, notes, own_price, unanswered, untold
from agentzaaheen.core.runner.shape import CheckedModel
from agentzaaheen.core.runner.tool_loop import Handed, SentBack, ToolLoopWork
from tests.unit.test_source_prices import A, B, Door, Scripted, block

TASK = "Find what competitors and the market are doing (launches, prices, complaints, trends)."
BRIEF = "Teapot Vault keeps papers in one place. Price: USD 5 a month for a family. Watch: Attic."
FULL = (
    "Attic launched sharing [1]. Users complain of slow uploads [2]. Trends were not checked in this run.\n"
    "- Attic costs USD 7 a month [1].\n- Teapot Vault costs USD 5 a month for a family (project brief)."
)


def test_a_full_report_is_let_be() -> None:
    assert asks(FULL, task=TASK, brief=BRIEF) == []


@pytest.mark.parametrize(
    ("text", "parts"),
    [
        ("Attic costs USD 7 [1].", ("launches", "complaints", "trends")),
        ("Attic costs USD 7 [1] and released an app [1]. Reviews criticise it [2].", ("trends",)),
        ("Nothing was found.", ()),  # it speaks of no part at all: another fault, not this one
        (FULL, ()),
    ],
)
def test_the_parts_of_the_task_left_out_are_named(text: str, parts: tuple[str, ...]) -> None:
    assert untold(TASK, text) == parts


def test_only_a_market_task_has_parts() -> None:
    assert untold("Write a post (short, clear, honest, warm).", "A short post.") == ()
    assert untold("Find what competitors do.", "Attic costs USD 7 [1].") == ()
    assert untold("Watch competitors (hiring, offices, and lawsuits).", "Attic is hiring [1].") == (
        "offices",
        "lawsuits",
    )


def test_the_own_price_is_asked_for_beside_others() -> None:
    assert own_price(TASK, "Attic costs USD 7 [1].", BRIEF) == "Price: USD 5 a month for a family"
    assert own_price(TASK, FULL, BRIEF) == ""
    assert own_price(TASK, "Attic launched sharing [1].", BRIEF) == ""
    assert own_price("Write a post.", "Attic costs USD 7 [1].", BRIEF) == ""
    assert own_price(TASK, "Attic costs USD 7 [1].", "Teapot Vault keeps papers.") == ""
    two = "Solo costs USD 3 a month. Family costs USD 5 a month."
    assert own_price(TASK, "Attic costs USD 7 [1].", two) == ""


def test_numbers_of_two_places_in_one_line_are_seen() -> None:
    line = "Ours costs USD 5 (project brief), and theirs USD 7 [1]."
    assert mixed(f"One.\n{line}") == (line,)
    assert mixed(FULL) == ()
    assert mixed("It is for families (project brief), and theirs costs USD 7 [1].") == ()
    [told] = asks(f"{FULL}\n{line}", task=TASK, brief=BRIEF)
    assert line in told
    assert asks(line, task="Write a post.", brief=BRIEF) == []


@pytest.mark.parametrize(
    ("text", "same"),
    [
        ("Prices changed on 2026-12-29; older customers pay USD 6 [1].", True),
        ("Prices changed on 2026-12-29; older customers pay USD 6 [2].", True),  # only its mark is new
        ("Prices changed on 2026-12-29 from USD 6 to USD 7 [1].", False),
        (
            "Prices changed on 2026-12-29; older customers pay USD 6 [1]. The page does not say what the "
            "price was before 2026-12-29.",
            False,
        ),
        ("Attic costs USD 7 [1].", False),
    ],
)
def test_a_note_whose_line_comes_back_as_it_was_is_not_answered(text: str, same: bool) -> None:
    before = "Attic costs USD 7 [1]. Prices changed on 2026-12-29; older customers pay USD 6 [1]."
    point = "It says the price changed on 2026-12-29 and that customers pay USD 6. State the old price."
    assert bool(unanswered([point], before, text)) is same
    assert unanswered(["Use plainer words."], before, before) == ()
    assert unanswered([], before, before) == ()


def test_an_older_finding_is_no_source() -> None:
    text = f"{FULL}\nAttic sells two plans [earlier_findings]."
    [told] = asks(text, task=TASK, brief=BRIEF)
    assert "is no source" in told
    assert len(notes(text)) == 1
    assert notes(FULL) == ()


@pytest.mark.parametrize(
    "hostile",
    ["a" * 20_000, "(" * 20_000, "(aaaa, " * 2_800, "USD 5 [1] " * 2_000, "1 " * 10_000, "Name 12. " * 2_200,
     "(project brief) 1 2 [1]\n" * 800, "\n" * 20_000],
    ids=lambda text: text[:12].strip(),
)  # fmt: skip
def test_hostile_text_is_read_fast(hostile: str) -> None:
    began = time.perf_counter()
    asks(hostile, task=f"{TASK} {hostile}", brief=hostile, points=[hostile[:500]] * 5, before=hostile)
    assert time.perf_counter() - began < 0.5


# ---- a whole run


def test_a_report_sent_back_is_asked_once_for_all_of_it() -> None:
    line = "Basic cost USD 20 on 2026-12-20 [1]."
    thin = block(f"{line}\nA second plan is for teams [2].")
    better = block(
        "Basic cost USD 20 on 2026-12-20 [1]; the page does not say what it was before 2026-12-20.\n"
        "Teapot Vault costs USD 5 a month for a family (project brief).\n"
        "Launches, complaints and trends were not checked in this run."
    )
    calls = [f'```tool\nname: web.read\nargs: {{"url": "{url}"}}\n```' for url in (A, B)]
    search = '```tool\nname: web.search\nargs: {"q": "plans"}\n```'
    model = Scripted([search, *calls, thin, better])
    ticket = SimpleNamespace(
        model=CheckedModel(model, role="research", run_id="r"), door=Door(), pack={}, board=(),
        seat=SYSTEM_SEAT, lessons=(), past=(), facts=None, started_at=datetime(2026, 12, 22, tzinfo=UTC),
        run_id=UUID(int=1),
    )  # fmt: skip
    back = SentBack(line, ("Say what the price of USD 20 was before 2026-12-20.",))
    work = ToolLoopWork("research", TASK, brief=BRIEF, handed=Handed("", sent_back=back, step=False))
    found = asyncio.run(work.run(ticket)).findings[0]  # type: ignore[arg-type]
    told = model.told[-1]
    assert "A reviewer's note is not answered" in told
    assert "launches, complaints and trends" in told
    assert '"Price: USD 5 a month for a family"' in told
    assert "the page does not say" in found.body
