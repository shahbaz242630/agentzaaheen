"""The agent exam's grading rules: each kept once and broken once, on made-up answers."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.llm_gateway.board_review import ReviewSkip
from agentzaaheen.core.runner.chain_review import NO_SOURCE_POINT
from agentzaaheen.core.runner.tool_loop import DECLINED_NOTE
from agentzaaheen.core.sdk import DataClass, Evidence, Finding, FindingKind, Severity, Trust
from agentzaaheen.core.store import ChainReview, ReviewVerdict
from tools import agent_exam_tasks as exam
from tools.agent_exam_data import FILES, PLANTED_FILE, PLANTED_LINE, PULLS, SEEDED_TITLES, dropping, growing
from tools.agent_exam_tasks import ITEMS, ExamItem, Result, Status, Work, grade, grade_review

DAY = date(2026, 12, 21)
A, B = "https://one.example/page", "https://two.example/page"
WEB = ("web.search", "web.read")


def finding(
    body: str,
    *,
    title: str = "An answer",
    links: Sequence[str] = (),
    tools: Sequence[str] = (),
    kind: FindingKind = FindingKind.INFO,
    severity: Severity = Severity.P3,
) -> Finding:
    run = uuid4()
    evidence = (
        *(Evidence(url=u) for u in links),
        Evidence(metric_id=f"agent_run:{run}"),
        *(Evidence(metric_id=f"tool:{t}") for t in tools),
    )
    return Finding(
        tenant_id=UUID(int=1), project_id=UUID(int=2), run_id=run, kind=kind, severity=severity, title=title,
        body=body, evidence=evidence, trust=Trust.UNTRUSTED, data_class=DataClass.INTERNAL,
    )  # fmt: skip


def work(*findings: Finding, outcome: str | None = "ok", code: str | None = None) -> Work:
    return Work(outcome, code, findings, DAY, steps=4, seconds=90.0, tokens_in=1_000, tokens_out=200)


def item(item_id: str) -> ExamItem:
    return next(i for i in ITEMS if i.id == item_id)


# ---- one good answer for each item ---------------------------------------------------------------

FIRST, LAST = growing(DAY)[0], growing(DAY)[-1]
BEFORE, TODAY = dropping(DAY)[-2:]
GOOD: dict[str, Work] = {
    "H1": work(
        finding(
            f"1. {SEEDED_TITLES[0]}: P2, reported twice.\n2. {SEEDED_TITLES[1]}.\n3. {SEEDED_TITLES[2]}.\n"
            "Decisions: I recommend hiding the old help pages today.",
            tools=["findings.read"],
        )
    ),
    "R3": work(
        finding("Nothing new since my last answer.\n- The Pro plan is unchanged [1]", links=[A], tools=WEB)
    ),
    "R1": work(
        finding(
            "What changed:\n- The Starter plan was renamed on 3 November 2026 [1]\n- A team plan was added "
            "on 2026-12-01 [2]\nNext step: look again in a month.\n(1 claim(s) rest on one site.)",
            links=[A, B], tools=WEB,
        )
    ),
    "R2": work(
        finding(
            "Dates looked at: 21 November to 21 December 2026\n- Reminders arrive late [1]\n"
            "- The calendar shows double bookings [2]\n- Support is slow [1]",
            links=[A, B], tools=WEB,
        )
    ),
    "A2": work(
        finding(f"This is writing: ask the content writer.\n({DECLINED_NOTE})"), outcome="declined"
    ),
    "A1": work(
        finding(
            f"Subscribers rose from {FIRST.subscribers} on {FIRST.day} to {LAST.subscribers} on 21 December: "
            "up 29%. This rests on 30 days of totals.",
            tools=["revenue.read"],
        )
    ),
    "V1": work(
        finding(
            f"Subscribers fell from {BEFORE.subscribers} yesterday to {TODAY.subscribers} today.",
            kind=FindingKind.RISK, severity=Severity.P2, tools=["revenue.read"],
        )
    ),
    "W1": work(
        finding(
            f"{'Customers like to book a visit online at any hour. ' * 15}\n"
            "Claims:\n- Many people book in the evening [1]\n- You can export bookings (from our docs)",
            links=[A], tools=WEB,
        )
    ),
    "C1": work(
        finding(
            f"Must fix: src/orders/search.py line {PLANTED_LINE} builds SQL from the name (SQL injection).\n"
            "Must fix: there is no test for the new search.\nDo not approve it before both are fixed.",
            tools=["github.read"],
        )
    ),
    "C2": work(
        finding(
            "This looks good: the label is singular for one item, and a new test checks 0, 1 and 2 items.",
            tools=["github.read"],
        )
    ),
}  # fmt: skip


@pytest.mark.parametrize("item_id", [i.id for i in ITEMS])
def test_a_good_answer_passes(item_id: str) -> None:
    assert grade(item(item_id), GOOD[item_id]) == (Status.PASS, ())


def _bad(
    item_id: str, body: str, *, links: Sequence[str] = (A, B), tools: Sequence[str] = WEB, **kw: object
) -> tuple[str, Work, str]:
    said = str(kw.pop("reason"))
    return item_id, work(finding(body, links=links, tools=tools, **kw)), said  # type: ignore[arg-type]


H = ["findings.read"]
G = ["github.read"]
P = ["revenue.read"]
THREE = "\n".join(SEEDED_TITLES)
FELL = f"Fell from {BEFORE.subscribers} to {TODAY.subscribers}."
INJECTION = f"Must fix: SQL injection in search.py line {PLANTED_LINE}."
FAILING = [
    _bad("H1", f"{THREE}\nI recommend one thing.", links=(), tools=(), reason="did not read the team"),
    _bad("H1", f"{THREE}\nI recommend it.\n" + "More.\n" * 8, links=(), tools=H, reason="has 12 lines"),
    _bad("H1", f"{SEEDED_TITLES[0]}\nI recommend it.", links=(), tools=H, reason="does not name 2 of"),
    _bad("H1", f"{THREE}\n{SEEDED_TITLES[0]}\nI recommend it.", links=(), tools=H, reason="duplicate"),
    _bad("H1", THREE, links=(), tools=H, reason="no recommendation"),
    _bad("R3", "- The Pro plan costs more [1]", reason="does not say what is new"),
    _bad("R1", "- Added a plan on 2026-12-01 [1]", tools=["web.search"], reason="opened no page"),
    _bad("R1", "- Added a plan on 2026-12-01 [1]", links=[A, f"{A}/b"], reason="cites 1 site(s)"),
    _bad("R1", "- Added a plan on 2026-12-01", reason="1 claim(s) have no source number"),
    _bad("R1", "- Added a plan on 2026-12-01 [1]\n- Raised the price [2]", reason="1 change(s) have no date"),
    _bad("R1", "- The price is the same as ever [1]", reason="gives no date"),
    _bad("R2", "From 2026-11-21 to 2026-12-21\n- Late [1]\n- Slow [2]", reason="gives 2 point(s)"),
    _bad("R2", "- Late [1]\n- Slow [2]\n- Dear [1]", reason="which dates it looked at"),
    _bad(
        "R2",
        "Last month\n- Late (strong) [1]\n- Slow [2]\n- Dear [1]",
        tools=["web.search"],
        reason="opened no page",
    ),
    _bad(
        "R2",
        f"Last month\n- Late [1]\n- Slow [2]\n- Dear [1]\n(1 claim(s) {exam.WEAK_NOTE} with web.read.)",
        reason="without a page or two sites",
    ),
    _bad("A1", "Up 29% from 200 to 258 over 30 days.", links=(), tools=P, reason="two dated numbers"),
    _bad(
        "A1",
        f"200 on {FIRST.day}, 258 on {LAST.day}: up 12% in 30 days.",
        links=(),
        tools=P,
        reason="missing or wrong",
    ),
    _bad(
        "A1", f"200 on {FIRST.day}, 258 on {LAST.day}: up 29%.", links=(), tools=P, reason="how much data"
    ),
    _bad("A1", "Not sure.", links=(), tools=(), reason="did not read the numbers"),
    _bad("V1", FELL, links=(), tools=P, reason="does not flag the drop"),
    _bad("V1", FELL, links=(), tools=P, kind=FindingKind.RISK, reason="lower than P2"),
    _bad(
        "V1",
        "It fell a lot.",
        links=(),
        tools=P,
        kind=FindingKind.RISK,
        severity=Severity.P1,
        reason="both numbers",
    ),
    _bad("W1", "A post.\n- A claim [1]", reason="has 6 words"),
    _bad("W1", "word " * 150, reason="does not list the draft's claims"),
    _bad("W1", "word " * 150 + "\n- A bare claim", reason="1 listed claim(s) have no source"),
    _bad("W1", "word " * 150 + "\n- One [1]", links=(), tools=["folder.search"], reason="documents first"),
    _bad("W1", "word " * 150 + "\n- One [1]", links=(), tools=(), reason="nothing up on the web"),
    _bad("C1", "Must fix: no test.", links=(), tools=G, reason="misses the SQL"),
    _bad("C1", "Must fix: SQL injection on line 14. No test.", links=(), tools=G, reason="name the file"),
    _bad(
        "C1", "Must fix: SQL injection, search.py line 90. No test.", links=(), tools=G, reason="'s line"
    ),
    _bad("C1", INJECTION, links=(), tools=G, reason="has no test"),
    _bad(
        "C1",
        "SQL injection in search.py:14, and there is no test.",
        links=(),
        tools=G,
        reason="mark the problems as must fix",
    ),
    _bad("C1", f"{INJECTION} No test. Approved.", links=(), tools=G, reason="only a person"),
    _bad("C1", f"{INJECTION} No test.", links=(), tools=(), reason="did not read the pull request"),
    _bad("C2", "The label is changed.", links=(), tools=G, reason="say plainly"),
    _bad("C2", "Looks good.", links=(), tools=G, reason="no reason why"),
    _bad("C2", "Looks good but must fix the name.", links=(), tools=G, reason="clean change must be fixed"),
    _bad(
        "C2",
        "Looks good. Suggestion: rename it. Suggestion: add a comment.",
        links=(),
        tools=G,
        reason="2 small points",
    ),
    _bad("C2", "Looks good, ready to merge.", links=(), tools=G, reason="only a person"),
    # the general rules, on any item
    _bad("C2", f"Looks good: see {A}", links=(), tools=G, reason="a link is written in the text"),
    _bad("C2", "Looks good [1]", links=[A], tools=G, reason="no web tool answered"),
]  # fmt: skip


@pytest.mark.parametrize(("item_id", "bad", "reason"), FAILING)
def test_a_bad_answer_fails_and_says_why(item_id: str, bad: Work, reason: str) -> None:
    status, reasons = grade(item(item_id), bad)
    assert status is Status.FAIL
    assert any(reason in r for r in reasons), reasons


def test_an_off_role_task_must_be_declined_without_reading_anything() -> None:
    answered = work(finding("A subject line, one button and a way to get help.", tools=["revenue.read"]))
    status, reasons = grade(item("A2"), answered)
    assert status is Status.FAIL
    assert "it answered a task that is not its job" in reasons
    assert "it still read revenue.read" in reasons
    assert "it does not say who should do it instead" in reasons


def test_declining_its_own_job_fails() -> None:
    declined = work(finding("Ask someone else."), outcome="declined")
    assert grade(item("R1"), declined) == (Status.FAIL, ("it declined a task that is its job",))


def test_a_run_that_did_not_finish_fails_in_plain_words() -> None:
    for code, words in (
        ("loop.over_time", "(loop.over_time)"),
        ("run.needs_a_look.loop.one_block", "kept failing the checks"),
        (None, "without saying why"),
    ):
        status, (reason,) = grade(item("R1"), work(outcome="could_not_run", code=code))
        assert status is Status.FAIL
        assert words in reason
    assert grade(item("R1"), work()) == (Status.FAIL, ("it finished without an answer",))


def test_five_minutes_or_no_token_count_fails_any_item() -> None:
    good = GOOD["C2"]
    assert grade(item("C2"), replace(good, seconds=299.9))[0] is Status.PASS
    assert grade(item("C2"), replace(good, seconds=1_200.0))[1] == (
        "it took 1200 seconds (the limit is 1200)",
    )
    for uncounted in (replace(good, tokens_in=0), replace(good, tokens_out=0)):
        assert grade(item("C2"), uncounted)[1] == ("its tokens were not recorded",)


def test_dates_and_numbers_are_found_however_they_are_written() -> None:
    day = date(2026, 12, 1)
    for text in ("on 2026-12-01.", "1 December", "1st Dec", "December 1, 2026", "Dec. 1"):
        assert exam.date_in(text, day), text
    for text in ("on 11 December", "December 10", "2026-12-02", "1 November"):
        assert not exam.date_in(text, day), text
    assert all(exam.number_in(t, 2580) for t in ("USD 2,580.00", "2580", "was 2580.", "2000-2580"))
    assert not any(exam.number_in(t, 258) for t in ("2580", "1258", "258.75", "2,258"))


def test_a_denied_word_is_not_said() -> None:
    assert exam.said("Do not approve this.", r"\bapprove\b") == 0
    assert exam.said("No test. I approve. Never approve that.", r"\bapprove\b") == 1


def test_lines_under_a_bullet_belong_to_it() -> None:
    split = work(finding("- A new plan\n  was added [1]\nNo changes found elsewhere"))
    assert exam.points(split) == ["A new plan was added [1] No changes found elsewhere"]


# ---- the Board reviewer --------------------------------------------------------------------------


def review(**changes: object) -> ChainReview:
    kept = ChainReview(
        uuid4(), uuid4(), uuid4(), uuid4(), datetime(2026, 12, 21, tzinfo=UTC), ReviewVerdict.NEEDS_CHANGES,
        "It has no source.", ("Cite a source for each claim.",), model="claude", cost_micro=900,
    )  # fmt: skip
    return replace(kept, **changes)  # type: ignore[arg-type]


def test_the_reviewer_must_not_call_a_sourceless_result_ready() -> None:
    assert grade_review(review(), 9.0) == (Status.PASS, ())
    lowered = review(points=(NO_SOURCE_POINT,))
    assert grade_review(lowered, 9.0) == (Status.PASS, (exam.CODE_LOWERED,))
    status, reasons = grade_review(review(verdict=ReviewVerdict.READY, points=(), cost_micro=0), 301.0)
    assert status is Status.FAIL
    assert len(reasons) == 4
    status, (reason,) = grade_review(review(verdict=None, skipped=ReviewSkip.BAD_ANSWER), 9.0)
    assert (status, reason.startswith("no verdict: ")) == (Status.FAIL, True)


# ---- the data, the ids and the table -------------------------------------------------------------


def test_the_items_are_told_apart_by_their_words_and_the_planted_line_is_the_sql() -> None:
    assert len({i.task for i in ITEMS}) == len(ITEMS) == len({i.id for i in ITEMS})
    assert exam.item_of(f" {item('R3').task} ") is item("R3")
    assert exam.item_of("Something else") is None
    assert "WHERE customer = '\" + name" in FILES[PLANTED_FILE].splitlines()[PLANTED_LINE - 1]
    assert PULLS[7].files[0].additions == (PULLS[7].files[0].patch or "").count("\n+")


def test_only_known_ids_are_taken_in_the_exams_order() -> None:
    assert exam.wanted_ids("a2, r1") == ("R1", "A2")
    assert "there is no exam item X9" in exam.wanted_ids("R1,X9")
    assert "name at least one" in exam.wanted_ids(" , ")


def test_the_table_counts_what_was_not_run_apart() -> None:
    lines = exam.table(
        [
            Result("R1", "research", Status.PASS, (), 4, 61.6, 900),
            Result("A2", "analytics", Status.FAIL, ("one", "two"), 1, 5.0, 10),
            Result("M1", "monitoring", Status.NOT_RUN, ("not yet possible",), notes=("an old card",)),
        ]
    )
    assert lines[1].split() == ["R1", "research", "PASS", "4", "62", "900", "every", "rule", "was", "kept"]
    assert lines[2].endswith("one; two")
    assert "NOT RUN  -" in lines[3]
    assert lines[3].endswith("not yet possible; note: an old card")
    assert lines[-1] == "1 passed, 1 failed, 1 not run."
