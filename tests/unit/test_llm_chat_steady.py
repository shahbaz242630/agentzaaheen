"""Chat speed (3 Dec 2026): a conversation keeps the facts it opened with; follow-ups get only changed cards.

The model server reuses the start of the last prompt it read, so each follow-up must start exactly as
the question before it did. The model must still answer from today's numbers: every card that changed
goes with the newest question, marked newer.
"""

from __future__ import annotations

import asyncio

import pytest

from agentzaaheen.core.llm_gateway import Exchange, FactChat, SteadyFacts
from agentzaaheen.core.llm_gateway.chat import UPDATED, changed_cards, fact_blocks
from tests.unit.test_llm_chat import FakeModel
from tests.unit.test_log_door_lines import lines

NL = chr(10)


def facts(slowest: int = 843, revenue: str = "USD 10.00", *, extra: bool = False) -> str:
    rows = [
        "Project: Zaaheen (Memory Vault desktop app); health ok; 0 escalated for review",
        "Card: Revenue (source Paddle (live); real; data fresh)",
        f"  - MRR: {revenue}",
        "Card: Uptime (source Uptime (live); real; data fresh)",
        "  - Up: 6; of 6 addresses",
        f"  - Slowest answer (ms): {slowest}",
    ]
    if extra:
        rows += ["Card: Code (source GitHub (live); real; data fresh)", "  - Open issues: 75"]
    return NL.join(rows)


FIRST = Exchange("How is revenue?", "USD 10.00 MRR.")
SECOND = Exchange("And uptime?", "All 6 up.")


# ---- the blocks


def test_the_facts_are_cut_into_named_blocks() -> None:
    blocks = fact_blocks(facts())
    assert blocks is not None
    assert list(blocks) == [
        "Project: Zaaheen (Memory Vault desktop app)",
        "Card: Revenue (source Paddle (live)",
        "Card: Uptime (source Uptime (live)",
    ]
    assert blocks["Card: Uptime (source Uptime (live)"].endswith("Slowest answer (ms): 843")


def test_two_blocks_with_one_name_cannot_be_compared() -> None:
    assert fact_blocks(NL.join(["Card: A; x", "Card: A; y"])) is None
    assert changed_cards("Card: A; x", NL.join(["Card: A; x", "Card: A; y"])) is None


def test_only_the_changed_cards_are_given() -> None:
    assert changed_cards(facts(), facts(slowest=829)) == (
        "Card: Uptime (source Uptime (live); real; data fresh)"
        + NL
        + "  - Up: 6; of 6 addresses"
        + NL
        + "  - Slowest answer (ms): 829"
    )
    assert changed_cards(facts(), facts()) == ""


@pytest.mark.parametrize(
    "now",
    [
        facts(extra=True),  # a card came
        NL.join(facts().splitlines()[:3]),  # a card went
        NL.join([*facts().splitlines()[3:], *facts().splitlines()[:3]]),  # cards moved
    ],
)
def test_cards_that_came_went_or_moved_cannot_be_given_as_changes(now: str) -> None:
    assert changed_cards(facts(), now) is None


def test_the_boards_project_lines_are_blocks_too() -> None:
    before = NL.join(["Project: A (a); health ok", "Project: B (b); health ok"])
    now = NL.join(["Project: A (a); health ok", "Project: B (b); health down"])
    assert changed_cards(before, now) == "Project: B (b); health down"


# ---- a conversation's facts


def test_a_first_question_sends_the_facts_of_now() -> None:
    assert SteadyFacts().arrange("zaaheen", (), facts()) == (facts(), "", "first")


def test_a_follow_up_opens_with_the_facts_the_conversation_opened_with() -> None:
    steady = SteadyFacts()
    steady.arrange("zaaheen", (), facts(slowest=843))
    opening, updated, how = steady.arrange("zaaheen", (FIRST,), facts(slowest=829))
    assert opening == facts(slowest=843)
    assert updated.endswith("Slowest answer (ms): 829")
    assert how == "updated"


def test_nothing_changed_nothing_extra() -> None:
    steady = SteadyFacts()
    steady.arrange("zaaheen", (), facts())
    assert steady.arrange("zaaheen", (FIRST,), facts()) == (facts(), "", "same")
    assert steady.arrange("zaaheen", (FIRST, SECOND), facts()) == (facts(), "", "same")


def test_the_opening_stays_for_the_whole_conversation() -> None:
    steady = SteadyFacts()
    steady.arrange("zaaheen", (), facts(slowest=1))
    steady.arrange("zaaheen", (FIRST,), facts(slowest=2))
    opening, updated, _ = steady.arrange("zaaheen", (FIRST, SECOND), facts(slowest=3, revenue="USD 20.00"))
    assert opening == facts(slowest=1)
    assert "MRR: USD 20.00" in updated
    assert "Slowest answer (ms): 3" in updated


def test_cards_that_came_or_went_replace_the_opening() -> None:
    steady = SteadyFacts()
    steady.arrange("zaaheen", (), facts())
    assert steady.arrange("zaaheen", (FIRST,), facts(extra=True)) == (facts(extra=True), "", "replaced")
    # and the next follow-up opens with those
    assert steady.arrange("zaaheen", (FIRST, SECOND), facts(extra=True)) == (facts(extra=True), "", "same")


def test_each_chat_keeps_its_own_opening() -> None:
    steady = SteadyFacts()
    steady.arrange("zaaheen", (), facts(slowest=1))
    steady.arrange("", (), "Project: A (a); health ok")  # the Board
    assert steady.arrange("zaaheen", (FIRST,), facts(slowest=1))[2] == "same"
    assert steady.arrange("", (FIRST,), "Project: A (a); health ok")[2] == "same"


def test_a_new_conversation_opens_with_the_facts_of_now() -> None:
    steady = SteadyFacts()
    steady.arrange("zaaheen", (), facts(slowest=1))
    steady.arrange("zaaheen", (FIRST,), facts(slowest=1))
    steady.arrange("zaaheen", (), facts(slowest=5))  # New chat: no history again
    other = Exchange("Anything down?", "No.")
    assert steady.arrange("zaaheen", (other,), facts(slowest=5)) == (facts(slowest=5), "", "same")


def test_after_a_restart_a_follow_up_opens_with_the_facts_of_now() -> None:
    assert SteadyFacts().arrange("zaaheen", (FIRST,), facts()) == (facts(), "", "same")


# ---- through the chat


def test_the_model_gets_the_opening_facts_first_and_the_changes_with_the_question(
    capsys: pytest.CaptureFixture[str],
) -> None:
    model = FakeModel("ok")
    steady = SteadyFacts()
    asyncio.run(FactChat(model, "local-gemma", steady=steady).ask("How is revenue?", facts(), "zaaheen"))
    asyncio.run(
        FactChat(model, "local-gemma", steady=steady).ask(
            "And uptime?", facts(slowest=829), "zaaheen", (FIRST,), documents="DOCS"
        )
    )
    first, then = model.calls[0][0], model.calls[1][0]
    assert first[1]["content"] == f"<facts>{NL}{facts()}{NL}</facts>"
    assert first[3]["content"] == "Question: How is revenue?"
    assert then[:3] == first[:3]  # the same start: the server reads it only once
    assert then[-1]["content"].startswith(f"<facts>{NL}{UPDATED}{NL}Card: Uptime")
    assert "Slowest answer (ms): 829" in then[-1]["content"]
    assert then[-1]["content"].endswith(f"<facts>{NL}DOCS{NL}</facts>{NL}{NL}Question: And uptime?")
    arranged = lines(capsys, "chat_prompt_arranged")
    assert [line["how"] for line in arranged] == ["first", "updated"]
    assert arranged[1]["documents_chars"] == len("DOCS")
    assert arranged[1]["facts_chars"] == len(facts())
    assert "Uptime" not in arranged[1]["what"]  # sizes only, never the words


def test_a_chat_on_its_own_keeps_its_own_openings() -> None:
    model = FakeModel("ok")
    chat = FactChat(model, "local-gemma")
    asyncio.run(chat.ask("q1", facts(), "zaaheen"))
    asyncio.run(chat.ask("q2", facts(slowest=2), "zaaheen", (FIRST,)))
    assert model.calls[1][0][1]["content"].startswith(f"<facts>{NL}{facts()}{NL}")
