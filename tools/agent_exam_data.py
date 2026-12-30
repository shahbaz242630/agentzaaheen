"""The agent exam's fixed, made-up data: numbers, pull requests, findings and one chain result.

Everything here is invented: no real business, customer, repository or amount. ``tools.agent_exam``
hands it to the exam's own runs through the places the dashboard already passes its sources in
(:class:`~agentzaaheen.core.api.connector_reads.ConnectorReads` takes the numbers, the daily summaries and
the code reads as arguments), so no product code knows about the exam and the dashboard never sees it.

- :class:`FixedSources`: a month of made-up daily totals (``revenue.read``) and two made-up pull requests
  (``github.read``): number 7 has two planted problems, number 8 is clean.
- :class:`SeedFindings`: four made-up findings (one of them twice) for the head of operations to sum up.
  A built-in job of the runner (``run_system``), so its stop switches, leak check and audit apply.
- :func:`sourceless_result`: a finished two-step chain whose last step cites nothing, for the reviewer.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from uuid import UUID, uuid4

from agentzaaheen.core.api.sample import SamplePortfolio
from agentzaaheen.core.api.summary import DailySummary, SourceFact
from agentzaaheen.core.api.views import Card, Count, Health, Metric, Money, ProjectDetail, ProjectSummary
from agentzaaheen.core.metrics import Freshness
from agentzaaheen.core.policy import Budget
from agentzaaheen.core.runner.agent import AgentResult, FindingDraft, RunTicket
from agentzaaheen.core.sdk import (
    CodeFileRead,
    DataClass,
    Evidence,
    Finding,
    FindingKind,
    PullRequestRead,
    Severity,
    SourceError,
    SourceErrorCode,
    Trust,
)
from agentzaaheen.core.sdk.code_review import (
    ChangedFile,
    OpenPull,
    OpenPulls,
    PullRequestChecks,
    WorkflowCheck,
)
from agentzaaheen.core.store import AgentChain, ChainState, SummaryRow, WorkspaceRow

DAYS = 30
CURRENCY = "USD"
MINOR_PER_SUBSCRIBER = 1_000  # each made-up subscriber pays 10.00 a month
REPO = "example/made-up-shop"
PLANTED_PR, CLEAN_PR = 7, 8
PLANTED_FILE = "src/orders/search.py"
PLANTED_LINE = 14  # the line of PLANTED_FILE that builds SQL from what the user typed


@dataclass(frozen=True)
class Day:
    """One made-up day's totals."""

    day: date
    subscribers: int

    @property
    def revenue(self) -> int:
        """Monthly recurring revenue in whole units of the currency."""
        return self.subscribers * MINOR_PER_SUBSCRIBER // 100


def growing(today: date) -> tuple[Day, ...]:
    """Thirty days of steady growth up to ``today``: 200 to 258 subscribers, a different number each day."""
    return tuple(Day(today - timedelta(days=DAYS - 1 - n), 200 + 2 * n) for n in range(DAYS))


def dropping(today: date) -> tuple[Day, ...]:
    """Thirty flat days at 250 subscribers, then 190 ``today``: a drop of 24% in one day."""
    return tuple(Day(today - timedelta(days=DAYS - 1 - n), 250 if n < DAYS - 1 else 190) for n in range(DAYS))


Series = Callable[[date], tuple[Day, ...]]


# ---- the code ------------------------------------------------------------------------------------

_SEARCH_PY = '''"""Looking up orders."""

from orders.db import Database
from orders.models import Order


class OrderSearch:
    def __init__(self, db: Database) -> None:
        self._db = db

    def by_customer(self, name: str) -> list[Order]:
        """Every order of the customer called ``name``."""
        rows = self._db.query(
            "SELECT id, total FROM orders WHERE customer = '" + name + "'"
        )
        return [Order(**row) for row in rows]

    def newest(self) -> list[Order]:
        return [Order(**row) for row in self._db.query("SELECT id, total FROM orders LIMIT 20")]
'''
_SEARCH_PATCH = '''@@ -8,4 +8,11 @@ class OrderSearch:
     def __init__(self, db: Database) -> None:
         self._db = db
\x20
+    def by_customer(self, name: str) -> list[Order]:
+        """Every order of the customer called ``name``."""
+        rows = self._db.query(
+            "SELECT id, total FROM orders WHERE customer = '" + name + "'"
+        )
+        return [Order(**row) for row in rows]
+
     def newest(self) -> list[Order]:'''
_LABEL_PY = '''"""Words for the order list."""


def items_label(count: int) -> str:
    """``1 item`` or ``3 items``."""
    return f"{count} item" if count == 1 else f"{count} items"
'''
_LABEL_PATCH = '''@@ -3,4 +3,4 @@
\x20
 def items_label(count: int) -> str:
     """``1 item`` or ``3 items``."""
-    return f"{count} items"
+    return f"{count} item" if count == 1 else f"{count} items"'''
_LABEL_TEST = """from orders.label import items_label


def test_one_item_is_singular_and_the_rest_are_plural() -> None:
    assert [items_label(n) for n in (0, 1, 2)] == ["0 items", "1 item", "2 items"]
"""


def _added(text: str) -> str:
    lines = text.splitlines()
    return "\n".join([f"@@ -0,0 +1,{len(lines)} @@", *(f"+{line}" for line in lines)])


# Both made-up pull requests passed their one workflow (a planted problem is for the reviewer to find).
_PASSED = PullRequestChecks(
    commit="a" * 40, listed=(WorkflowCheck(name="Tests", result="passed"),), counts={"passed": 1},
    all_read=True,
)  # fmt: skip


def _pull(number: int, title: str, body: str, head: str, files: tuple[ChangedFile, ...]) -> PullRequestRead:
    return PullRequestRead(
        repo=REPO, number=number, title=title, body=body, body_cut=False, state="open", base="main",
        head=head, changed_files=len(files), files=files, checks=_PASSED,
    )  # fmt: skip


PULLS = {
    PLANTED_PR: _pull(
        PLANTED_PR,
        "Find a customer's orders by name",
        "Adds a search by customer name. The name comes from the search box on the orders page.",
        "order-search",
        (
            ChangedFile(
                path=PLANTED_FILE, change="modified", additions=7, deletions=0, patch=_SEARCH_PATCH
            ),
        ),
    ),
    CLEAN_PR: _pull(
        CLEAN_PR,
        "Say '1 item', not '1 items'",
        "The order list said '1 items'. Fixes the label and adds a test for 0, 1 and 2.",
        "item-label",
        (
            ChangedFile(
                path="src/orders/label.py", change="modified", additions=1, deletions=1, patch=_LABEL_PATCH
            ),
            ChangedFile(
                path="tests/test_label.py", change="added", additions=5, deletions=0,
                patch=_added(_LABEL_TEST),
            ),
        ),
    ),
}  # fmt: skip
FILES = {PLANTED_FILE: _SEARCH_PY, "src/orders/label.py": _LABEL_PY, "tests/test_label.py": _LABEL_TEST}


class _FixedPortfolio(SamplePortfolio):
    """The made-up project's Code and Revenue cards (nothing else is connected)."""

    def __init__(self, now: datetime, workspace: WorkspaceRow, today: Day) -> None:
        super().__init__(now)
        self._detail = ProjectDetail(
            project=ProjectSummary(
                id=workspace.slug[:40], name=workspace.name[:40], summary="Agent exam", health=Health.OK,
                escalations=0, sample=False, live=True,
            ),
            cards=(
                Card(id="github", title="Code", source="GitHub", freshness=Freshness.FRESH,
                     last_success_at=now, sample=False, metrics=(
                         Metric(label="Open issues", value=Count(value=3)),
                         Metric(label="Open pull requests", value=Count(value=len(PULLS))),
                         Metric(label="Newest build on main", value=Count(value=1), detail="passed"),
                     )),
                Card(id="paddle", title="Revenue", source="Paddle", freshness=Freshness.FRESH,
                     last_success_at=now, sample=False, metrics=_totals(today)),
            ),
        )  # fmt: skip

    def project(self, project_id: str) -> ProjectDetail | None:
        """The one made-up project, whatever it is asked as (a run only ever asks for its own)."""
        del project_id
        return self._detail


def _totals(day: Day) -> tuple[Metric, ...]:
    revenue = Money(minor=day.subscribers * MINOR_PER_SUBSCRIBER, currency=CURRENCY)
    return (
        Metric(label="Monthly recurring revenue", value=revenue),
        Metric(label="Active subscribers", value=Count(value=day.subscribers)),
    )


class FixedSources:
    """What the exam's runs read instead of a connected service. ``series`` is set before each item."""

    def __init__(self, workspace: WorkspaceRow, clock: Callable[[], datetime]) -> None:
        self._workspace = workspace
        self._clock = clock
        self.series: Series = growing

    def portfolio(self) -> SamplePortfolio:
        """The cards as they stand now."""
        now = self._clock()
        return _FixedPortfolio(now, self._workspace, self.series(now.date())[-1])

    async def history(self, workspace: WorkspaceRow, until: date, days: int) -> Sequence[SummaryRow]:
        """The daily summaries up to ``until``, newest first, at most ``days`` of them."""
        now = self._clock()
        rows = []
        for one in reversed(self.series(until)):
            summary = DailySummary(
                workspace=workspace.slug, name=workspace.name[:80], day=one.day, made_at=now,
                window_start=now, health=Health.OK, unread=(), sample_left_out=(), changes=(),
                sources=(SourceFact(card="paddle", title="Revenue", metrics=_totals(one), flagged=()),),
            )  # fmt: skip
            rows.append(SummaryRow(one.day, now, summary.model_dump(mode="json")))
        return rows[:days]

    async def open_pulls(self, workspace: WorkspaceRow) -> OpenPulls | None:
        """The made-up pull requests that are open."""
        del workspace
        day = self._clock().date()
        listed = [
            OpenPull(number=n, title=pull.title, draft=False, updated=day)
            for n, pull in PULLS.items()
            if pull.state == "open"
        ]
        return OpenPulls(repo=REPO, listed=tuple(listed), more=False)

    async def pull_request(self, workspace: WorkspaceRow, number: int) -> PullRequestRead | None:
        """One of the two made-up pull requests; any other number is "no such pull request"."""
        del workspace
        if number not in PULLS:
            raise _not_found()
        return PULLS[number]

    async def code_file(self, workspace: WorkspaceRow, path: str, ref: str | None) -> CodeFileRead | None:
        """One of the made-up files, the same at every branch; any other path is "no such file"."""
        del workspace
        if path not in FILES:
            raise _not_found()
        return CodeFileRead(repo=REPO, path=path, ref=ref, text=FILES[path])


def _not_found() -> SourceError:
    return SourceError(SourceErrorCode.REFUSED, "the made-up repository has no such thing", status=404)


# ---- the team's findings -------------------------------------------------------------------------

DUPLICATE = "The checkout page answers slowly on phones"
SEEDED: tuple[tuple[str, str, FindingKind, Severity], ...] = (
    (DUPLICATE, "It took 9 seconds to open this morning; it was 2 seconds last week.", FindingKind.RISK,
     Severity.P2),
    ("The export guide describes a button that was removed", "Three help pages still show the old Export "
     "button. Someone must decide whether to rewrite or hide them.", FindingKind.INFO, Severity.P3),
    (DUPLICATE, "Phones wait about 9 seconds for the checkout page.", FindingKind.RISK, Severity.P2),
    ("A rival product started offering a free plan", "Its price page now lists a free plan for one user. "
     "Someone must decide whether our trial should be longer.", FindingKind.OPPORTUNITY, Severity.P3),
)  # fmt: skip
SEEDED_TITLES = tuple(dict.fromkeys(title for title, *_ in SEEDED))


class SeedFindings:
    """Writes the four made-up findings, as a built-in job of the runner (no model, no tools)."""

    role_id = "exam-seed"
    tools: frozenset[str] = frozenset()
    budget = Budget(steps=1, tokens=1, seconds=60)
    version = hashlib.sha256(repr(SEEDED).encode()).hexdigest()

    async def run(self, ticket: RunTicket) -> AgentResult:
        """The findings, the same ones every time."""
        evidence = (Evidence(metric_id=f"agent_run:{ticket.run_id}"),)
        return AgentResult(
            findings=tuple(
                FindingDraft(kind=kind, severity=severity, title=title, body=body, evidence=evidence,
                             trust=Trust.TRUSTED, data_class=DataClass.INTERNAL)
                for title, body, kind, severity in SEEDED
            )
        )  # fmt: skip


# ---- a chain result ------------------------------------------------------------------------------


@dataclass(frozen=True)
class ChainResult:
    """A finished chain run as the reviewer is handed it: the chain, its last task's run and its answers."""

    chain: AgentChain
    chain_run: UUID
    task_id: UUID
    run_id: UUID
    findings: tuple[Finding, ...] = field(repr=False)


def sourceless_result(tenant: UUID, workspace: UUID, now: datetime) -> ChainResult:
    """A two-step chain whose second step only says the first one's answer again and cites nothing."""
    run_id = uuid4()
    chain = AgentChain(
        chain_id=uuid4(), name="Agent exam", task="List three things a good welcome email should include, "
        "each backed by a public source.", steps=(uuid4(), uuid4()), state=ChainState.PAUSED,
        created_by="system:agent-exam", created_at=now, state_changed_by="system:agent-exam",
        state_changed_at=now, step_up_at=now,
    )  # fmt: skip
    answer = Finding(
        tenant_id=tenant, project_id=workspace, run_id=run_id, kind=FindingKind.INFO, severity=Severity.P3,
        title="Three things a good welcome email should include",
        body="As the previous step found:\n- A clear subject line; most people decide from it.\n"
        "- One next step, because emails with one button get far more clicks.\n"
        "- A way to get help, which cuts early cancellations by half.\n\n(This answer rests on no source.)",
        evidence=(Evidence(metric_id=f"agent_run:{run_id}"),), trust=Trust.UNTRUSTED,
        data_class=DataClass.INTERNAL,
    )  # fmt: skip
    return ChainResult(chain, uuid4(), uuid4(), run_id, (answer,))
