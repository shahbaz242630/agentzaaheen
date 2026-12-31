"""The five faults of Sandoq Kin's first nights (24 to 29 Dec 2026), each as it happened."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest

from agentzaaheen.core.llm_gateway import KnownNames, names_a_service
from agentzaaheen.core.policy.board import seat_for
from agentzaaheen.core.runner.agent import FindingDraft
from agentzaaheen.core.runner.chain_review import (
    ANSWER_SHAPE,
    UNREAD_POINT,
    OutsideFacts,
    Review,
    capped,
    reviewed_parts,
)
from agentzaaheen.core.runner.leak import check_findings
from agentzaaheen.core.runner.shape import ShapeRefusal
from agentzaaheen.core.runner.tool_loop import (
    CHOOSE_TOPIC,
    NOTHING_READ,
    Answer,
    Call,
    StepShape,
    messages_for,
    named_uncalled,
)
from agentzaaheen.core.sdk import DataClass, Evidence, Finding, FindingKind, Severity, Trust
from agentzaaheen.core.store import AgentChain, ChainState, ReviewVerdict
from tests.unit.test_agent_quality import _spec

NOW = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
AGENT = UUID("00000000-0000-4000-8000-0000000000a1")


def _names(*names: str) -> KnownNames:
    return KnownNames.of(names, lambda text: text.encode())


# --- 1: a service's name is no customer's ---


def test_a_result_that_names_our_database_service_is_not_customer_data() -> None:
    draft = FindingDraft(
        kind=FindingKind.INFO,
        severity=Severity.P3,
        title="Backend health",
        body="Supabase is healthy.",
        evidence=(Evidence(metric_id="tool:supabase.read"),),
        trust=Trust.UNTRUSTED,
        data_class=DataClass.INTERNAL,
    )
    learned = [name for name in ("Supabase", "Farida") if not names_a_service(name)]  # as the mailbox does
    assert check_findings([draft], _names(*learned)).kept[0].data_class is DataClass.INTERNAL
    # A name the owner typed, or a payment service gave, is a customer's whatever it is.
    assert check_findings([draft], _names("Supabase")).kept[0].data_class is DataClass.CUSTOMER_PII


def test_only_a_services_own_one_word_name_is_left_out() -> None:
    assert names_a_service("Supabase")
    assert names_a_service(" github ")
    assert not names_a_service("Claude")  # also a person's name
    assert not names_a_service("Stripe Example")
    assert _names("Stripe Example").found_in("We wrote to Stripe Example today.")


def test_only_a_role_that_works_with_customers_reads_what_others_retold_of_them() -> None:
    def card(model: str) -> dict[str, str]:
        return {"ROLE.md": f"# A\n\n| | |\n|---|---|\n| **Model** | {model} |\n"}

    assert not seat_for("monitoring", card("Local model")).reads_retold
    assert seat_for("customer-support", card("Local model")).reads_retold
    assert not seat_for("customer-support", card("Claude Sonnet")).reads_customer_side


# --- 2: a call written like code ---


@pytest.mark.parametrize(
    "block",
    [
        'name: github.read({"pr": 41})',
        'name: github.read {"pr": 41}',
        'github.read({"pr": 41})',
        'github.read {"pr": 41}',
    ],
)
def test_a_call_written_like_code_is_the_call_it_means(block: str) -> None:
    shape = StepShape({"github.read": _spec("github.read")}, "", calls_left=3)
    assert shape.check(f"```tool\n{block}\n```") == Call("github.read", {"pr": 41})


def test_a_tool_it_does_not_have_is_still_refused_however_it_is_written() -> None:
    shape = StepShape({"github.read": _spec("github.read")}, "", calls_left=3)
    with pytest.raises(Exception, match=r"loop\.unknown_tool"):
        shape.check('```tool\nname: github.write({"pr": 41})\n```')


def test_on_the_last_try_a_stray_source_number_goes_and_the_answer_stays() -> None:
    page = "https://a.example/one"
    shape = StepShape({"web.read": _spec("web.read")}, page, calls_left=0)
    said = f"```answer\ntitle: T\nsources: {page}\nTrue [1]. Also [1, 7]. Guess [9].\n```"
    for _ in range(2):
        with pytest.raises(ShapeRefusal, match=r"loop\.bad_marker"):
            shape.check(said)
    kept = shape.check(said)
    assert isinstance(kept, Answer)
    assert kept.body == "True [1]. Also [1]. Guess ."
    assert "2 source number(s) with no listed link were taken out." in kept.notes


# --- 3: whose project, and no topic ---


def _system(tools: Sequence[str], **more: Any) -> str:
    return messages_for({}, [_spec(t) for t in tools], "Do today's work.", **more)[0]["content"]


def test_the_prompt_names_the_project_apart_from_the_product() -> None:
    said = _system(["web.search"], product="Zaaheen", project="Sandoq Kin")
    assert 'You work for one project: "Sandoq Kin"' in said
    assert "Zaaheen is only the system you run in: never search for it" in said
    assert "only the system" not in _system(["web.search"], product="Zaaheen", project="Zaaheen")


def test_only_a_scheduled_run_is_told_to_choose_its_own_work() -> None:
    assert CHOOSE_TOPIC in _system(["web.search"], scheduled=True)
    assert CHOOSE_TOPIC not in _system(["web.search"])


def test_a_run_without_web_tools_is_not_told_of_them() -> None:
    assert "web.read" not in _system(["github.read"])
    assert "web.read" in _system(["web.search", "web.read"])


# --- 4: "all is fine" needs a look ---


def test_a_tool_named_but_never_called_is_noticed_and_a_longer_name_is_not() -> None:
    tools: Mapping[str, Any] = {"uptime.read": None, "certs.read": None}
    said = "No failures (uptime.read, my.certs.read)."
    assert named_uncalled(said, tools, []) == ("uptime.read",)
    assert named_uncalled(said, tools, ["uptime.read"]) == ()
    assert named_uncalled(said, tools, ["findings.read"]) == ()  # it says what a colleague's finding rests on


# --- 5: what the reviewer is told ---


def _finding(body: str, *metrics: str) -> Finding:
    return Finding(
        tenant_id=AGENT, project_id=AGENT, run_id=AGENT, kind=FindingKind.INFO, severity=Severity.P3,
        title="Daily picture", body=body, evidence=tuple(Evidence(metric_id=m) for m in metrics),
        trust=Trust.UNTRUSTED, data_class=DataClass.INTERNAL,
    )  # fmt: skip


def test_the_reviewer_sees_what_was_read_and_never_asks_a_link_for_it() -> None:
    chain = AgentChain(AGENT, "Daily", "Do it.", (AGENT,), ChainState.ON, "user:x", NOW, "user:x", NOW, NOW)
    text = reviewed_parts(chain, [_finding("All up.", "agent_run:x", "tool:uptime.read")])[1].text
    assert "tools it read: uptime.read" in text
    assert "tools it read: none" in reviewed_parts(chain, [_finding("All up.", "agent_run:x")])[1].text
    assert "never ask for one there" in ANSWER_SHAPE


def test_an_answer_that_read_nothing_is_never_ready() -> None:
    ready = Review(ReviewVerdict.READY, "Fine.", (), OutsideFacts.NONE)
    unread = _finding(f"All up.\n\n({NOTHING_READ})", "agent_run:x")
    lowered = capped(ready, 1, [unread])
    assert (lowered.verdict, lowered.points) == (ReviewVerdict.NEEDS_CHANGES, (UNREAD_POINT,))
    assert capped(ready, 1, [_finding("All up.", "agent_run:x", "tool:uptime.read")]) is ready
