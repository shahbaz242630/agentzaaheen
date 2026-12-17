"""Questions no document helps are sent without searching documents (``knowledge.no_documents_needed``)."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agentzaaheen.core.api.knowledge import (
    ACT_VERBS,
    ALWAYS_SEARCHED,
    ASKS_DASHBOARD_STATE,
    ASKS_TO_ACT,
    DASHBOARD_THINGS,
    STATE_WORDS,
    no_documents_needed,
)


@pytest.mark.parametrize(
    "question",
    [
        "switch off the analytics agent",
        "Turn on the triage agent please",
        "Please add an agent to Eva",
        "can you create a project called Orchid?",
        "Could you mark that email as done",
        "set the cap to 5",
        "ok now pause the writer",
        "Hey, disconnect the Outlook mailbox",
        "connect GitHub for Eva",
    ],
)
def test_a_request_to_act_needs_no_documents(question: str) -> None:
    assert no_documents_needed(question) == ASKS_TO_ACT


@pytest.mark.parametrize(
    "question",
    [
        "how many alerts are open?",
        "How many emails are waiting for me",
        "which agents are running?",
        "any requests pending?",
        "is the analytics agent switched on?",
        "How many projects do we have?",
    ],
)
def test_a_question_about_the_dashboards_own_state_needs_no_documents(question: str) -> None:
    assert no_documents_needed(question) == ASKS_DASHBOARD_STATE


@pytest.mark.parametrize(
    "question",
    [
        "What does Zaaheen do?",
        "what is this for?",
        "",
        "?!",
        "which VPS budget was approved?",
        "When is the orchid launch?",
        "what does the analytics agent do?",
        "how do I switch off an agent?",
        "why was the email triage agent paused?",
        "what does the brief say about open alerts?",
        "set out what the README says about pricing",
        "add up what the decisions doc says we spend",
        "How many agents does the plan include?",
        "show me the VPS budget",
        "reply to the customer about our prices",
        "Who can approve a payment?",
    ],
)
def test_other_questions_are_searched(question: str) -> None:
    assert no_documents_needed(question) is None


def test_a_word_only_counts_whole_and_any_case() -> None:
    assert no_documents_needed("Switchboard settings explained") is None  # not "switch"
    assert no_documents_needed("SWITCH OFF THE AGENT") == ASKS_TO_ACT
    assert no_documents_needed("Don't switch") is None  # "dont" opens it, not "switch"


def test_the_word_lists_do_not_overlap() -> None:
    assert not ACT_VERBS & ALWAYS_SEARCHED
    assert not DASHBOARD_THINGS & ALWAYS_SEARCHED
    assert not STATE_WORDS & ALWAYS_SEARCHED


_FILLER = st.lists(
    st.sampled_from(["the", "a", "agent", "eva", "now", "it", "orchid", "to", "for", "please", "x1"]),
    max_size=8,
)
_OPENER = st.sampled_from(["", "please ", "can you ", "Could you ", "ok now ", "hey ", "and then just "])


@given(st.text(max_size=300))
def test_any_text_gets_a_known_answer_and_case_never_changes_it(question: str) -> None:
    said = no_documents_needed(question)
    assert said in {None, ASKS_TO_ACT, ASKS_DASHBOARD_STATE}
    assert no_documents_needed(question.upper()) == no_documents_needed(question.lower())


@given(_OPENER, st.sampled_from(sorted(ACT_VERBS)), _FILLER, st.sampled_from(["", "?", "!", "."]))
def test_any_request_opening_with_an_act_verb_needs_no_documents(
    opener: str, verb: str, rest: list[str], end: str
) -> None:
    assert no_documents_needed(f"{opener}{verb} {' '.join(rest)}{end}") == ASKS_TO_ACT


@given(
    st.text(max_size=120),
    st.sampled_from(sorted(ALWAYS_SEARCHED - {"how"})),
    st.text(max_size=120),
)
def test_a_question_naming_a_document_or_asking_why_is_always_searched(
    before: str, word: str, after: str
) -> None:
    assert no_documents_needed(f"{before} {word} {after}") is None
