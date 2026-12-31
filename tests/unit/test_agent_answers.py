"""Agent quality batch 2 (21 Dec 2026): the answer's shape and words.

- An answer may say its kind and severity; anything unknown falls back to info / P3 with a note, and
  P1 needs at least one cited source link (otherwise it is kept as P2).
- An answer may hold up to five findings, a line of --- between them, each checked on its own.
- An answer may decline a task outside the agent's job card: one plain finding, and the run says so.
- The prompt tells the agent all of this, in the owner's words, never ours.
- A chain step that was declined stops the chain (never retried) and reads as stopped on the page.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest

from agentzaaheen.core.api.agent_chains import last_run
from agentzaaheen.core.runner.chains import STOP_CODES, ChainCode, retried_on, stopped_note
from agentzaaheen.core.runner.shape import REFUSAL_WORDS, ShapeRefusal
from agentzaaheen.core.runner.tool_loop import (
    DECLINED_NOTE,
    MAX_ANSWERS,
    WEB_READ,
    WEB_SEARCH,
    Answer,
    StepShape,
    answer_parts,
    messages_for,
    rating,
)
from agentzaaheen.core.sdk import DataClass, FindingKind, Severity, ToolLevel, ToolSpec, Trust
from agentzaaheen.core.store import TASK_DECLINED, AgentChain, AgentTask, ChainLink, ChainState, TaskState

PAGE = "https://example.org/pricing"
OTHER = "https://example.net/news"
SEEN = f"Address: {PAGE}\nAddress: {OTHER}"


def _spec(name: str) -> ToolSpec:
    return ToolSpec(
        name=name,
        level=ToolLevel.READ,
        output_data_class=DataClass.PUBLIC,
        outbound=True,
        result_trust=Trust.UNTRUSTED,
        description=f"The {name} tool.",
    )


def shape(*, seen: str = SEEN, page_first: bool = False, calls_left: int = 3) -> StepShape:
    tools = {name: _spec(name) for name in (WEB_SEARCH, WEB_READ)}
    return StepShape(tools, seen, calls_left=calls_left, page_first=page_first)


def checked(body: str, **kwargs: object) -> Answer:
    found = shape(**kwargs).check(f"```answer\n{body}\n```")  # type: ignore[arg-type]
    assert isinstance(found, Answer)
    return found


def refused(body: str, **kwargs: object) -> ShapeRefusal:
    with pytest.raises(ShapeRefusal) as caught:
        shape(**kwargs).check(f"```answer\n{body}\n```")  # type: ignore[arg-type]
    return caught.value


# ---- kind and severity ------------------------------------------------------------------------------


def test_with_no_kind_or_severity_a_finding_is_info_and_p3_with_no_note() -> None:
    found = checked(f"title: Pricing\nsources: {PAGE}\nA free tier exists [1].")
    assert (found.kind, found.severity, found.notes) == (FindingKind.INFO, Severity.P3, ())


@pytest.mark.parametrize(
    ("kind", "severity", "expected"),
    [
        ("risk", "P2", (FindingKind.RISK, Severity.P2)),
        ("Incident", "p1", (FindingKind.INCIDENT, Severity.P1)),
        ("`opportunity`", "P3 (low)", (FindingKind.OPPORTUNITY, Severity.P3)),
        ("question", "p 2", (FindingKind.QUESTION, Severity.P2)),
    ],
)
def test_the_answer_says_its_kind_and_severity(
    kind: str, severity: str, expected: tuple[object, ...]
) -> None:
    found = checked(
        f"title: Price cut\nkind: {kind}\nseverity: {severity}\nsources: {PAGE}\nPrices fell [1]."
    )
    assert (found.kind, found.severity) == expected
    assert found.notes == ()
    assert "kind:" not in found.body
    assert "severity:" not in found.body


def test_an_unknown_kind_or_severity_falls_back_with_a_plain_note() -> None:
    found = checked(f"title: Odd\nkind: catastrophe\nseverity: urgent!!\nsources: {PAGE}\nSomething [1].")
    assert (found.kind, found.severity) == (FindingKind.INFO, Severity.P3)
    assert found.notes == (
        "Its kind was not one we know (incident, risk, opportunity, info or question), so it was kept as "
        "info.",
        "Its severity was not one we know (P1, P2 or P3), so it was kept as P3.",
    )
    assert "catastrophe" not in " ".join(found.notes)  # the model's own word is never echoed


def test_p1_needs_a_cited_source_link_or_it_is_kept_as_p2() -> None:
    backed = checked(f"title: Outage\nkind: incident\nseverity: P1\nsources: {PAGE}\nThe site is down [1].")
    assert backed.severity is Severity.P1
    bare = checked("title: Outage\nkind: incident\nseverity: P1\nsources: none\nThe site is down.")
    assert (bare.kind, bare.severity) == (FindingKind.INCIDENT, Severity.P2)
    assert (
        bare.notes[-1] == "It was rated P1, but P1 needs at least one cited source link: it was kept as P2."
    )


def test_rating_on_its_own() -> None:
    assert rating("", "", cited=False) == (FindingKind.INFO, Severity.P3, ())
    assert rating(" RISK ", "P2", cited=False) == (FindingKind.RISK, Severity.P2, ())
    assert rating("", "P1", cited=True) == (FindingKind.INFO, Severity.P1, ())
    kind, severity, notes = rating("", "P1", cited=False)
    assert (kind, severity, len(notes)) == (FindingKind.INFO, Severity.P2, 1)


# ---- several findings in one answer -----------------------------------------------------------------


def test_up_to_five_findings_each_with_its_own_sources_and_numbers() -> None:
    body = (
        f"title: Price cut\nkind: risk\nseverity: P2\nsources: {PAGE}\nThe price fell by a quarter [1].\n"
        "---\n"
        f"title: New feature\nkind: opportunity\nsources: {OTHER}, {PAGE}\nThey added a status page [2].\n"
        "board: help: two changes at the competitor\n"
    )
    found = checked(body)
    first, second = found.findings
    assert (first.title, first.kind, first.severity, first.sources) == (
        "Price cut", FindingKind.RISK, Severity.P2, (PAGE,)
    )  # fmt: skip
    # Its own numbers: [2] was the second link of its own line, now its only one.
    assert (second.title, second.kind, second.sources, second.body) == (
        "New feature", FindingKind.OPPORTUNITY, (PAGE,), "They added a status page [1]."
    )  # fmt: skip
    # The one board note rides on the first finding, wherever it was written.
    assert first.board is not None
    assert first.board.body == "two changes at the competitor"
    assert second.board is None
    assert second.more == ()


def test_a_rule_with_no_title_after_it_is_part_of_the_text() -> None:
    found = checked(
        f"title: Notes\nsources: {PAGE}\nFirst part [1].\n---\nStill the same finding [1].\n---\n"
    )
    assert len(found.findings) == 1
    assert found.body == "First part [1].\n---\nStill the same finding [1]."
    assert answer_parts("title: A\nx\n---\n   \n") == ["title: A\nx\n"]


def test_too_many_findings_are_sent_back_but_only_the_first_of_two_board_notes_is_used() -> None:
    one = f"title: T\nsources: {PAGE}\nA claim [1].\n"
    many = refused("---\n".join([one] * (MAX_ANSWERS + 1)))
    assert many.code == "loop.many_findings"
    assert f"at most {MAX_ANSWERS} findings" in many.tell
    assert "loop.many_findings" in REFUSAL_WORDS
    boards = checked(f"{one}board: hello\n---\n{one}board: again\n")
    assert boards.board is not None
    assert (boards.board.body, boards.board_fault) == ("hello", "loop.many_boards")
    assert [f.board for f in boards.more] == [None]
    none = checked(f"{one}board: none\n---\n{one}board: again\n")
    assert none.board is not None
    assert (none.board.body, none.board_fault) == ("again", "")


def test_a_refused_finding_is_named_by_its_number_when_there_are_several() -> None:
    bad = refused(f"title: Fine\nsources: {PAGE}\nA claim [1].\n---\ntitle: Bad\nsources: none\nA claim [3].")
    assert bad.code == "loop.bad_marker"
    assert bad.tell.startswith("finding 2: each [n] must be")
    alone = refused("title: Bad\nsources: none\nA claim [3].")
    assert alone.tell.startswith("each [n] must be")


def test_a_research_run_with_no_page_opened_sends_back_the_whole_answer_once() -> None:
    body = f"title: A\nsources: {PAGE}\nOne [1].\n---\ntitle: B\nsources: {PAGE}\nTwo [1]."
    first = shape(page_first=True)
    with pytest.raises(ShapeRefusal) as caught:
        first.check(f"```answer\n{body}\n```")
    assert caught.value.code == "loop.no_page_opened"
    again = first.check(f"```answer\n{body}\n```")
    assert isinstance(again, Answer)
    assert len(again.findings) == 2


# ---- declining a task outside the job card ----------------------------------------------------------


def test_a_declined_task_is_one_plain_finding_that_says_who_should_do_it() -> None:
    found = checked("declined: Writing emails is not my job; the content-writer agent should do it.")
    assert found.declined
    assert found.title == "Declined: Writing emails is not my job; the content-writer agent should do it."
    assert found.body == "Writing emails is not my job; the content-writer agent should do it."
    assert (found.sources, found.kind, found.severity, found.more) == ((), FindingKind.INFO, Severity.P3, ())
    assert found.notes == (DECLINED_NOTE,)


def test_a_declined_task_needs_no_page_keeps_its_board_note_and_drops_links() -> None:
    reason = "x" * 200 + f" see {PAGE}"
    found = checked(f"title: ignored\ndeclined: {reason}\nboard: help: who writes emails?", page_first=True)
    assert found.declined
    assert PAGE not in found.body
    assert len(found.title) == 120
    assert found.title.endswith("…")
    assert found.board is not None
    assert found.board.body == "who writes emails?"


@pytest.mark.parametrize("said", ["none", "No", "n/a", ""])
def test_a_copied_declined_line_with_no_reason_is_not_a_decline(said: str) -> None:
    found = checked(f"title: Pricing\ndeclined: {said}\nsources: {PAGE}\nA free tier [1].")
    assert not found.declined
    assert found.body == "A free tier [1]."  # the line itself is not part of the text


def test_a_decline_of_only_a_link_is_sent_back_for_words() -> None:
    bad = refused(f"declined: {PAGE}")
    assert bad.code == "loop.empty"
    assert "who should do it" in bad.tell


# ---- what the agent is told -------------------------------------------------------------------------


def test_the_prompt_tells_the_answer_shape_kind_severity_several_and_declining() -> None:
    text = messages_for({}, (), "A task.")[0]["content"]
    assert "kind: <incident, risk, opportunity, info or question>" in text
    assert "severity: <P1, P2 or P3>" in text
    assert "P1 only for something serious now, and only with a cited source" in text
    assert f"(at most {MAX_ANSWERS})" in text
    assert "a line of --- between two of them" in text
    assert "If the task is outside your job card, decline and say who should do it" in text
    assert "declined: <why it is not your job, and which agent or person should do it>" in text
    assert "the owner decides" in text
    assert "Chairman" not in text


# ---- a declined chain step ---------------------------------------------------------------------------


def _chain(steps: int) -> AgentChain:
    at = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
    agents = tuple(UUID(int=n) for n in range(1, steps + 1))
    return AgentChain(
        UUID(int=9), "Chain test", "Do it.", agents, ChainState.ON, "user:a", at, "user:a", at, at
    )


def _step(chain: AgentChain, step: int, *, outcome: str | None) -> AgentTask:
    at = datetime(2026, 12, 21, 9, 5, tzinfo=UTC)
    link = ChainLink(chain.chain_id, UUID(int=50), step)
    return AgentTask(
        UUID(int=60 + step), chain.steps[step], "Step.", "system:chain-x", at, TaskState.FINISHED,
        started_at=at, finished_at=at, outcome=outcome, chain=link,
    )  # fmt: skip


@pytest.mark.parametrize(("step", "outcome", "expected"), [(0, "ok", "running"), (1, "ok", "finished")])
def test_a_finished_step_still_reads_as_handed_on_or_finished(step: int, outcome: str, expected: str) -> None:
    chain = _chain(2)
    shown = last_run(chain, _step(chain, step, outcome=outcome), datetime(2026, 12, 21, 9, 5, 30, tzinfo=UTC))
    assert shown is not None
    assert shown.state == expected


@pytest.mark.parametrize("step", [0, 1])
def test_a_declined_step_reads_as_stopped_at_once_never_handed_on_or_finished(step: int) -> None:
    chain = _chain(2)
    shown = last_run(
        chain, _step(chain, step, outcome=TASK_DECLINED), datetime(2026, 12, 21, 9, 5, 30, tzinfo=UTC)
    )
    assert shown is not None
    assert shown.state == "stopped"


def test_the_stop_note_says_the_chain_stopped_at_the_declined_step() -> None:
    note = stopped_note(_chain(3), 1, ChainCode.STEP_DECLINED)
    assert note.startswith("The chain 'Chain test' stopped at step 2: A step's agent declined its task")
    assert ChainCode.STEP_DECLINED in STOP_CODES
    assert not retried_on(ChainCode.STEP_DECLINED)
