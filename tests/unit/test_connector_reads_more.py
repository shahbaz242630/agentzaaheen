"""``github.read`` with arguments, and day-by-day numbers for the number tools (quality #3, #5)."""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from agentzaaheen.core.api.connector_reads import (
    CONNECTOR_TOOLS,
    GITHUB_READ,
    PADDLE_READ,
    SUPABASE_READ,
    ConnectorReads,
    changes_text,
    code_file_text,
    github_ask,
    history_days,
    open_pulls_text,
    pull_request_text,
)
from agentzaaheen.core.api.summary import DailySummary, SourceFact, Unread
from agentzaaheen.core.api.views import Count, Health, Metric, Money, Percent, Value
from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.sdk import ChangedFile, CodeFileRead, PullRequestRead, SourceError, WrongRequestError
from agentzaaheen.core.sdk.code_review import (
    MAX_CODE_CHARS,
    MAX_PATCH_CHARS,
    MAX_PATCHES_CHARS,
    CheckResult,
    OpenPull,
    OpenPulls,
    PullRequestChecks,
    WorkflowCheck,
)
from agentzaaheen.core.store import SummaryRow, WorkspaceRow
from tests.unit.test_connector_reads import EVA, WORKSPACE, Cards, call, github_card, paddle_card

NOW = datetime(2026, 12, 21, 6, 0, tzinfo=UTC)
TODAY = NOW.date()
REPO = "owner/shop"
SHA = "abc1234" + "0" * 33


def _checks(*found: tuple[str, CheckResult], more: int = 0, all_read: bool = True) -> PullRequestChecks:
    """``found`` listed in the order given, and ``more`` passed ones counted but not listed."""
    counts = Counter[CheckResult](result for _, result in found)
    if more:
        counts["passed"] += more
    listed = tuple(WorkflowCheck(name=name, result=result) for name, result in found)
    return PullRequestChecks(commit=SHA, listed=listed, counts=dict(counts), all_read=all_read)


def _pr(**more: Any) -> PullRequestRead:
    fields: dict[str, Any] = {
        "repo": REPO,
        "number": 12,
        "title": "Add checkout",
        "body": "Adds a checkout page.",
        "body_cut": False,
        "state": "open",
        "base": "main",
        "head": "feature/checkout",
        "changed_files": 4,
        "files": (
            ChangedFile(path="src/pay.py", change="modified", additions=2, deletions=1, patch="+a\n-b"),
            ChangedFile(path="src/big.py", change="added", additions=9, deletions=0, patch="+x", cut=True),
            ChangedFile(path=".env", change="modified", additions=1, deletions=1, why_no_patch="secret"),
            ChangedFile(
                path="logo.png", change="added", additions=0, deletions=0, why_no_patch="binary_or_large"
            ),
            ChangedFile(
                path="src/late.py", change="modified", additions=1, deletions=1, why_no_patch="over_total"
            ),
        ),
        "checks": _checks(("CI", "passed")),
        **more,
    }
    return PullRequestRead(**fields)


class Code:
    """A pretend repository reader: ``connected`` False is a project with no GitHub key."""

    def __init__(self, *, connected: bool = True, error: SourceError | None = None) -> None:
        self.connected = connected
        self.error = error
        self.asked: list[tuple[str, object]] = []

    async def open_pulls(self, workspace: WorkspaceRow) -> OpenPulls | None:
        self.asked.append((workspace.slug, "open"))
        if self.error is not None:
            raise self.error
        listed = (
            OpenPull(number=41, title="Add export", draft=False, updated=date(2026, 12, 28)),
            OpenPull(
                number=39,
                title="Try a new cache https://evil.example/x",
                draft=True,
                updated=date(2026, 12, 20),
            ),
        )
        return OpenPulls(repo=REPO, listed=listed, more=False) if self.connected else None

    async def pull_request(self, workspace: WorkspaceRow, number: int) -> PullRequestRead | None:
        self.asked.append((workspace.slug, number))
        if self.error is not None:
            raise self.error
        return _pr(number=number) if self.connected else None

    async def code_file(self, workspace: WorkspaceRow, path: str, ref: str | None) -> CodeFileRead | None:
        self.asked.append((workspace.slug, (path, ref)))
        if self.error is not None:
            raise self.error
        return CodeFileRead(repo=REPO, path=path, ref=ref, text="print(1)\n") if self.connected else None


def _summary(
    day: date, *, sources: Sequence[SourceFact] = (), unread: Sequence[Unread] = ()
) -> dict[str, Any]:
    made = datetime(day.year, day.month, day.day, 5, 0, tzinfo=UTC)
    return DailySummary(
        workspace="eva", name="Eva", day=day, made_at=made, window_start=made - timedelta(days=1),
        health=Health.OK, unread=tuple(unread), sources=tuple(sources), sample_left_out=(), changes=(),
    ).model_dump(mode="json")  # fmt: skip


def _revenue(minor: int, subscribers: int) -> SourceFact:
    return SourceFact(
        card="paddle",
        title="Revenue",
        metrics=(
            Metric(label="MRR", value=Money(minor=minor, currency="USD")),
            Metric(label="Active subscribers", value=Count(value=subscribers)),
        ),
        flagged=(),
    )


class Kept:
    """Daily summaries as SummaryControl.recent gives them: newest first, at most ``days``."""

    def __init__(self, rows: Sequence[SummaryRow]) -> None:
        self.rows = sorted(rows, key=lambda r: r.day, reverse=True)
        self.asked: list[tuple[str, date, int]] = []

    async def __call__(self, workspace: WorkspaceRow, until: date, days: int) -> list[SummaryRow]:
        self.asked.append((workspace.slug, until, days))
        return [r for r in self.rows if r.day <= until][:days]


def _row(day: date, facts: dict[str, Any]) -> SummaryRow:
    return SummaryRow(day=day, made_at=NOW, facts=facts)


def tools(*, code: Code | None = None, kept: Kept | None = None) -> ConnectorReads:
    portfolio = Cards("eva", github_card(), paddle_card(sample=False))
    return ConnectorReads(
        lambda: portfolio,  # type: ignore[arg-type,return-value]
        lambda wid: WORKSPACE if wid == EVA else None,
        code=code,
        history=kept,
        clock=(lambda: NOW) if kept is not None else None,
    )


def run(reads: ConnectorReads, tool: str, args: dict[str, object]) -> str:
    return call(asyncio.run(reads.tools_for(EVA)), tool, args)


# --- the arguments ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "asked"),
    [
        ({}, None),
        ({"pr": 12}, 12),
        ({"path": "src/app.py"}, ("src/app.py", None)),
        ({"path": "src/app.py", "ref": "feature/x"}, ("src/app.py", "feature/x")),
    ],
)
def test_github_read_takes_a_pull_request_or_a_path(args: dict[str, object], asked: object) -> None:
    assert github_ask(args) == asked


@pytest.mark.parametrize(
    ("args", "why"),
    [
        ({"pr": "12"}, "pr must be"),
        ({"pr": True}, "pr must be"),
        ({"pr": 0}, "pr must be"),
        ({"pr": 1.5}, "pr must be"),
        ({"pr": 1, "path": "a.py"}, "not both"),
        ({"ref": "main"}, "a ref needs a path"),
        ({"path": "../secrets.txt"}, "with no .."),
        ({"path": "/etc/passwd"}, "with no .."),
        ({"path": 3}, "with no .."),
        ({"path": "a" * 401}, "with no .."),
        ({"path": "a.py", "ref": "../main"}, "ref must be"),
        ({"path": "a.py", "ref": 7}, "ref must be"),
        ({"pr": 1, "owner": "x"}, "1 argument(s) this tool does not know"),
    ],
)
def test_github_read_refuses_anything_odd_in_plain_words(args: dict[str, object], why: str) -> None:
    with pytest.raises(WrongRequestError) as caught:
        github_ask(args)
    assert caught.value.advice.startswith("Not read: ")
    assert why in caught.value.advice
    assert "Args:" in caught.value.advice
    assert "owner" not in caught.value.advice  # the model's own word is never said back


@pytest.mark.parametrize("path", ["config/.env", "keys/deploy.pem"])
def test_a_file_that_may_hold_secrets_is_refused_with_no_help_to_ask_again(path: str) -> None:
    with pytest.raises(SourceError) as caught:
        github_ask({"path": path})
    assert caught.value.reason_code == "github.private_file"
    assert not isinstance(caught.value, WrongRequestError)


@pytest.mark.parametrize(
    ("args", "asked"),
    [({}, None), ({"since": "7d"}, 7), ({"since": "30d"}, 30)],
)
def test_the_number_tools_take_since(args: dict[str, object], asked: object) -> None:
    assert history_days(PADDLE_READ, args) == asked


@pytest.mark.parametrize("args", [{"since": "1y"}, {"since": 7}, {"days": 7}, {"since": "7d", "x": 1}])
def test_the_number_tools_refuse_anything_else(args: dict[str, object]) -> None:
    with pytest.raises(WrongRequestError, match="Not read: "):
        history_days(SUPABASE_READ, args)


def test_every_tool_says_which_arguments_it_takes() -> None:
    assert "{} first: the open pull requests by number" in CONNECTOR_TOOLS[GITHUB_READ].description[:300]
    assert '{"pr": NUMBER}' in CONNECTOR_TOOLS[GITHUB_READ].description
    assert '{"path": "src/app.py"' in CONNECTOR_TOOLS[GITHUB_READ].description
    for tool in (PADDLE_READ, SUPABASE_READ):
        assert '{"since": "30d"}' in CONNECTOR_TOOLS[tool].description
    for spec in CONNECTOR_TOOLS.values():
        assert "Chairman" not in spec.description
        assert "Zaaheen" not in spec.description


# --- github.read: a pull request or a file ------------------------------------------------------


def test_a_pull_request_is_handed_over_with_each_files_change_and_what_was_left_out() -> None:
    code = Code()
    text = run(tools(code=code), GITHUB_READ, {"pr": 12})
    assert code.asked == [("eva", 12)]
    assert text.startswith(f"Project: Eva ({REPO}), pull request #12: open, from feature/checkout into main")
    assert "Title: Add checkout" in text
    assert "--- src/pay.py (modified, +2 -1)\n+a\n-b" in text
    assert f"[this change was cut at {MAX_PATCH_CHARS} characters]" in text
    assert ".env (modified, +1 -1): a file that may hold secrets" in text
    assert "logo.png (added, +0 -0): no change shown" in text
    assert '{"path": "src/late.py", "ref": "feature/checkout"}' in text
    assert "Changed files: 4 (all listed)" in text


def test_a_changed_line_has_its_number_and_the_tests_among_the_files_are_named() -> None:
    patch = "@@ -10,2 +10,3 @@\n def pay():\n+    log(token)\n     send()"
    files = (
        ChangedFile(path="src/pay.py", change="modified", additions=1, deletions=0, patch=patch),
        ChangedFile(
            path="tests/test_pay.py", change="added", additions=1, deletions=0, patch="@@ -0,0 +1 @@\n+x"
        ),
    )
    text = pull_request_text("Eva", _pr(files=files, changed_files=2))
    assert "\n10  def pay():\n11 +    log(token)\n12      send()\n" in text
    assert "Test files among the changed files: tests/test_pay.py\n" in text
    assert "its line number in the new file" in text
    assert "Test files among the changed files: none" in pull_request_text("Eva", _pr(files=files[:1]))


def test_the_line_numbers_stay_inside_the_reading_limit() -> None:
    patch = ("@@ -0,0 +1,2990 @@\n" + "+\n" * 2_990)[:MAX_PATCH_CHARS]
    files = tuple(
        ChangedFile(path=f"src/a{n}.py", change="added", additions=2_990, deletions=0, patch=patch)
        for n in range(4)
    )
    text = pull_request_text("Eva", _pr(files=files))
    assert len(text) < 4 * MAX_PATCH_CHARS + 2_000
    assert text.count("[this change was cut") == 4


def test_many_short_lines_in_many_files_stay_inside_the_whole_limit() -> None:
    patch = "@@ -0,0 +1,1100 @@\n" + "+\n" * 1_100
    files = tuple(
        ChangedFile(path=f"src/a{n}.py", change="added", additions=1_100, deletions=0, patch=patch)
        for n in range(10)
    )
    text = pull_request_text("Eva", _pr(files=files, changed_files=10))
    assert len(text) < MAX_PATCHES_CHARS + 2_500
    assert (
        'src/a9.py (added, +1100 -0): not shown (the reading limit was reached); read it with {"path"' in text
    )


def test_a_cut_description_and_more_files_than_listed_are_said() -> None:
    text = pull_request_text("Eva", _pr(body="", body_cut=True, changed_files=80))
    assert "Description (cut short):\n(none)" in text
    assert "Changed files: 80 (the first 5 listed; the rest are not shown)" in text
    odd = pull_request_text("Eva", _pr(head="(a branch whose name is not shown)"))
    assert '{"path": "src/late.py"}' in odd


CHECKS_HEAD = "Checks (GitHub Actions workflows only, the newest run of each, commit abc1234)"


def test_a_pull_request_says_how_each_workflow_ended_and_a_total() -> None:
    found = _checks(
        ("Lint", "failed"), ("E2E", "running"), ("Old", "cancelled"), ("Odd", "no_verdict"),
        ("Docs", "skipped"), ('Say "ok": passed', "passed"),
    )  # fmt: skip
    text = pull_request_text("Eva", _pr(checks=found))
    assert (
        f'{CHECKS_HEAD}:\n- "Lint": failed\n- "E2E": still running\n- "Old": cancelled\n'
        '- "Odd": finished with no verdict\n- "Docs": skipped\n- "Say \'ok\': passed": passed\n'
        "Total: 6 runs: 1 passed, 1 failed, 1 cancelled, 1 skipped, 1 finished with no verdict, "
        "1 still running.\nChanged files:"
    ) in text


def test_checks_that_could_not_be_read_or_do_not_exist_are_never_said_as_passed() -> None:
    unread = pull_request_text("Eva", _pr(checks=None))
    assert "its checks could not be read" in unread
    assert "Title: Add checkout" in unread  # the pull request itself is still handed over
    none = pull_request_text("Eva", _pr(checks=_checks()))
    assert f"{CHECKS_HEAD}: no workflow runs found for this commit." in none
    for text in (unread, none):
        assert ": passed" not in text


def test_workflows_not_listed_or_not_read_are_said() -> None:
    text = pull_request_text("Eva", _pr(checks=_checks(("CI", "passed"), more=4, all_read=False)))
    assert "[4 more not listed, counted in the total]\nTotal: 5 runs: 5 passed." in text
    assert "[not every run was read: a workflow may be missing here]" in text
    one = pull_request_text("Eva", _pr())
    assert "Total: 1 run: 1 passed.\nChanged files" in one


def test_a_file_is_handed_over_or_said_to_be_not_text() -> None:
    code = Code()
    text = run(tools(code=code), GITHUB_READ, {"path": "src/app.py", "ref": "dev"})
    assert code.asked == [("eva", ("src/app.py", "dev"))]
    assert text == f"Project: Eva ({REPO}), file src/app.py at dev:\nprint(1)\n"
    cut = CodeFileRead(repo=REPO, path="a.py", text="x", cut=True)
    assert code_file_text("Eva", cut).endswith(f"[the file was cut at {MAX_CODE_CHARS} characters]")
    assert "at the main branch" in code_file_text("Eva", cut)
    binary = CodeFileRead(repo=REPO, path="logo.png", text=None)
    assert code_file_text("Eva", binary).endswith(
        "its text is not shown (not text, or larger than an agent may read)."
    )


def test_a_project_without_github_is_told_so() -> None:
    asks: tuple[dict[str, object], ...] = ({"pr": 1}, {"path": "a.py"})
    for args in asks:
        assert "GitHub is not connected to this app for Eva" in run(
            tools(code=Code(connected=False)), GITHUB_READ, args
        )


def test_a_missing_pull_request_or_file_is_said_and_other_failures_reach_the_door() -> None:
    missing = Code(error=NetError(NetErrorCode.CLIENT_ERROR, "refused", status=404))
    assert "GitHub has no such pull request in Eva's repository" in run(
        tools(code=missing), GITHUB_READ, {"pr": 9}
    )
    assert "GitHub has no such file" in run(tools(code=missing), GITHUB_READ, {"path": "nope.py"})
    down = Code(error=NetError(NetErrorCode.SERVER_ERROR, "down", status=502))
    with pytest.raises(SourceError):
        run(tools(code=down), GITHUB_READ, {"pr": 9})


def test_without_a_code_reader_only_the_card_works() -> None:
    reads = tools()
    assert "Pull requests and files cannot be read here" in run(reads, GITHUB_READ, {"pr": 1})
    assert "Open issues: 7" in run(reads, GITHUB_READ, {})


def test_a_bad_argument_never_reaches_github() -> None:
    code = Code()
    for path in (".env", "../x"):
        with pytest.raises(SourceError):
            run(tools(code=code), GITHUB_READ, {"path": path})
    assert code.asked == []


# --- paddle.read and supabase.read: day by day ------------------------------------------------------


def test_the_daily_numbers_come_oldest_first_with_the_days_that_have_none() -> None:
    kept = Kept(
        [
            _row(TODAY, _summary(TODAY, sources=[_revenue(5000_00, 50)])),
            _row(TODAY - timedelta(days=1), _summary(TODAY - timedelta(days=1))),
            _row(
                TODAY - timedelta(days=2),
                _summary(TODAY - timedelta(days=2), unread=[Unread(title="Revenue", reason="source.auth")]),
            ),
            _row(TODAY - timedelta(days=3), {"not": "a summary"}),
            _row(
                TODAY - timedelta(days=6),
                _summary(TODAY - timedelta(days=6), sources=[_revenue(4000_00, 40)]),
            ),
            _row(TODAY - timedelta(days=9), _summary(TODAY - timedelta(days=9), sources=[_revenue(1, 1)])),
        ]
    )
    text = run(tools(kept=kept), PADDLE_READ, {"since": "7d"})
    assert kept.asked == [("eva", TODAY, 8)]
    lines = text.splitlines()
    assert lines[0] == (
        "Project: Eva, Paddle totals as each daily summary kept them, 2026-12-15 to 2026-12-21 "
        "(oldest first; totals only; "
        "one reading a day, at the time shown, never the whole day's number):"
    )
    assert lines[1:] == [
        "2026-12-15 at 05:00 UTC: MRR: USD 4000.00 | Active subscribers: 40",
        "2026-12-18: that day's summary can no longer be read",
        "2026-12-19: could not be read (source.auth)",
        "2026-12-20: no real numbers that day",
        "2026-12-21 at 05:00 UTC: MRR: USD 5000.00 | Active subscribers: 50",
        "Days with numbers: 2 of the 7 days asked for (Paddle, 2026-12-15 to 2026-12-21), "
        "the first 2026-12-15 and the last 2026-12-21.",
        "Change from 2026-12-15 to 2026-12-21, worked out for you:",
        "- MRR: up by 25%, from USD 4000.00 to USD 5000.00 (last changed 2026-12-21)",
        "- Active subscribers: up by 25%, from 40 to 50 (last changed 2026-12-21)",
    ]
    assert "USD 0.01" not in text  # older than the window asked for


def _days(*values: Value) -> list[tuple[date, list[Metric]]]:
    return [(date(2026, 1, n), [Metric(label="Thing", value=v)]) for n, v in enumerate(values, start=1)]


@pytest.mark.parametrize(
    ("values", "said"),
    [
        (
            (Count(value=1), Count(value=2), Count(value=2)),
            "up by 100%, from 1 to 2 (last changed 2026-01-02)",
        ),
        ((Count(value=4), Count(value=3)), "down by 25%, from 4 to 3 (last changed 2026-01-02)"),
        ((Count(value=0), Count(value=3)), "up, from 0 to 3 (last changed 2026-01-02)"),
        ((Count(value=3), Count(value=3)), "3, the same every day read"),
        (
            (Count(value=3), Count(value=1), Count(value=3)),
            "3 at both ends, but it changed in between (last on 2026-01-03)",
        ),
        (
            (Percent(basis_points=1000), Percent(basis_points=1550)),
            "up, from 10.00% to 15.50% (last changed 2026-01-02)",
        ),
    ],
)
def test_the_change_over_the_days_is_worked_out_in_code(values: tuple[Value, ...], said: str) -> None:
    assert changes_text(_days(*values)) == [
        f"Change from 2026-01-01 to {date(2026, 1, len(values)).isoformat()}, worked out for you:",
        f"- Thing: {said}",
    ]


def test_a_number_that_starts_later_says_when_and_unlike_ones_are_never_compared() -> None:
    days = _days(Count(value=1), Count(value=1), Count(value=1))
    days[0] = (days[0][0], [])
    assert changes_text(days)[1] == "- Thing: 1, the same every day read [first kept 2026-01-02]"
    usd, eur = Money(minor=100, currency="USD"), Money(minor=200, currency="EUR")
    assert changes_text(_days(usd, eur)) == []
    assert changes_text(_days(usd)) == []  # one day is no change


def test_no_kept_summary_says_there_is_no_history() -> None:
    text = run(tools(kept=Kept([])), SUPABASE_READ, {"since": "30d"})
    assert text.endswith("no daily summary was kept in those 30 days, so there is no history to compare.")


def test_thirty_days_asks_for_at_most_the_stores_limit() -> None:
    kept = Kept([])
    run(tools(kept=kept), SUPABASE_READ, {"since": "30d"})
    assert kept.asked == [("eva", TODAY, 31)]


def test_without_kept_summaries_only_the_newest_totals_work() -> None:
    reads = tools()
    assert "Day-by-day numbers cannot be read here" in run(reads, PADDLE_READ, {"since": "7d"})
    assert "MRR: USD 4242.00" in run(reads, PADDLE_READ, {})


# --- the open pull requests, by number (30 Dec 2026) --------------------------------------------------


def test_github_read_lists_the_open_pull_requests_by_number() -> None:
    said = run(tools(code=Code()), GITHUB_READ, {})
    assert "evil.example" not in said  # anyone may write a title: a link there is never a source
    assert "- #41 (updated 2026-12-28): Add export" in said
    assert "- #39 (updated 2026-12-20, a draft): Try a new cache [link]" in said


def test_a_list_that_cannot_be_read_is_said_and_the_card_still_comes() -> None:
    said = run(tools(code=Code(error=NetError(NetErrorCode.TIMEOUT, "slow"))), GITHUB_READ, {})
    assert "could not be read: say so" in said
    assert "Project: Eva" in said


def test_no_open_pull_request_and_more_than_listed_are_said() -> None:
    assert "none, so there is no proposed change" in open_pulls_text(
        OpenPulls(repo=REPO, listed=(), more=False)
    )
    one = OpenPull(number=1, title="T", draft=False, updated=TODAY)
    assert "there are more" in open_pulls_text(OpenPulls(repo=REPO, listed=(one,), more=True))


def test_a_merged_pull_request_is_said_to_be_no_proposed_change() -> None:
    assert "already merged, so it is not a proposed change" in pull_request_text("Shop", _pr(state="merged"))
    assert "not a proposed change" not in pull_request_text("Shop", _pr())
