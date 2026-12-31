"""The chat's "what happened" block: yesterday, today, what waits for you and revenue, in counts only.

Every name, number and date here is made up.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.api.emails_waiting import EmailsWaitingOut
from agentzaaheen.core.api.home_facts import (
    MAX_LINE,
    HomeFacts,
    Project,
    Waiting,
    agents_lines,
    home_facts_text,
    revenue_lines,
    summary_counts,
    today_lines,
    waiting_lines,
    yesterday_lines,
)
from agentzaaheen.core.api.summary import (
    AgentsFact,
    AlertsFact,
    BoardWeekFact,
    DailySummary,
    InboxFact,
    SourceFact,
    Unread,
)
from agentzaaheen.core.api.summary import Change as SummaryChange
from agentzaaheen.core.api.views import (
    Card,
    Count,
    Entry,
    Health,
    Metric,
    Money,
    NotKnown,
    Percent,
    ProjectDetail,
    ProjectSummary,
    Tone,
)
from agentzaaheen.core.metrics import Freshness
from agentzaaheen.core.policy.agents import AgentView, WorkspaceAgents
from agentzaaheen.core.policy.proposals import ProposalView
from agentzaaheen.core.store import AgentRow, Change, StoreError, StoreErrorCode, SummaryRow, WorkspaceRow

NOW = datetime(2030, 1, 2, 5, 0, tzinfo=UTC)
DAY = date(2030, 1, 2)
# Text that must never reach the block: an email's subject, its sender, a customer's name.
SECRET_SUBJECT = "Refund request for order 4471"
SECRET_SENDER = "someone@customer.example"
SECRET_CUSTOMER = "Hypothetical Customer Ltd"
SECRETS = (SECRET_SUBJECT, SECRET_SENDER, SECRET_CUSTOMER)


def project(
    slug: str,
    name: str,
    *,
    health: Health = Health.OK,
    escalations: int = 0,
    cards: Sequence[Card] = (),
) -> Project:
    summary = ProjectSummary(
        id=slug, name=name, summary="Made-up project", health=health, escalations=escalations, sample=False
    )
    row = WorkspaceRow(workspace_id=uuid4(), slug=slug, name=name)
    return Project(summary, row, ProjectDetail(project=summary, cards=tuple(cards)))


def revenue_card(*, sample: bool = False, freshness: Freshness = Freshness.FRESH) -> Card:
    never = freshness is Freshness.NEVER
    money: Money | NotKnown = (
        NotKnown(reason="source.not_connected") if never else Money(minor=12_345, currency="USD")
    )
    return Card(
        id="paddle",
        title="Revenue",
        source="Paddle",
        freshness=freshness,
        last_success_at=None if never else NOW,
        sample=sample,
        metrics=(
            Metric(label="MRR", value=money),
            Metric(label="Active subscribers", value=NotKnown(reason="x.y") if never else Count(value=7)),
            Metric(label="Revenue excl. tax", value=money, detail="This month"),
        ),
        entries=(Entry(text=f"Paid by {SECRET_CUSTOMER}", tone=Tone.INFO),),
    )


def heavy_summary(slug: str, name: str) -> DailySummary:
    """A day with something in every part, to bound the block's size."""
    source = SourceFact(
        card="paddle",
        title="Revenue",
        metrics=(Metric(label="MRR", value=Count(value=1)),),
        flagged=(Entry(text="Look at this", tone=Tone.WARN), Entry(text="And this", tone=Tone.ALERT)),
    )
    return DailySummary(
        workspace=slug,
        name=name,
        day=DAY,
        made_at=NOW,
        window_start=NOW - timedelta(days=1),
        health=Health.ALERT,
        unread=(Unread(title="Uptime", reason="source.timeout"),),
        sources=(source,),
        sample_left_out=(),
        changes=(),
        alerts=AlertsFact(opened=3, closed=2, counted_since=NOW - timedelta(days=1)),
        agents=AgentsFact(
            agents=12, on=10, workspace_on=True, spent_minor=100, missed_count=4, skipped_count=2
        ),
        inbox=InboxFact(severe=3, high=14, other=120, drafts=5, waiting=17),
        board=BoardWeekFact(
            since=NOW - timedelta(days=7),
            messages=40,
            conversations=6,
            started=2,
            waiting=1,
            full=0,
            customer_side=0,
            chairman=1,
        ),
    )


def row(summary: DailySummary) -> SummaryRow:
    return SummaryRow(day=summary.day, made_at=summary.made_at, facts=summary.model_dump(mode="json"))


SIX = (
    ("alpha", "Alpha Vault"),
    ("bravo-kin", "Bravo Kin"),
    ("charlie", "Charlie Platform"),
    ("delta", "Delta Agent"),
    ("echo-check", "Echo Check-in"),
    ("foxtrot", "Foxtrot Studio"),
)


def busy_portfolio() -> tuple[
    list[Project], dict[str, SummaryRow], dict[str, list[Change]], dict[str, Waiting]
]:
    projects = [
        project(slug, name, health=Health.ALERT, escalations=3, cards=(revenue_card(),)) for slug, name in SIX
    ]
    newest = {slug: row(heavy_summary(slug, name)) for slug, name in SIX}
    changes = {
        slug: [
            Change(at=NOW, kind="site.down", from_state="up", to_state="down", line=SECRET_SUBJECT),
            Change(at=NOW, kind="site.up", from_state="down", to_state="up", line="back"),
            Change(at=NOW, kind="health.changed", from_state="ok", to_state="warn", line="worse"),
        ]
        for slug, _ in SIX
    }
    waiting = {slug: Waiting(emails=277, severe=3, proposals=2) for slug, _ in SIX}
    return projects, newest, changes, waiting


# --- the size bound and what must never be in it -----------------------------------------------------


def test_the_worst_day_for_six_projects_stays_bounded() -> None:
    projects, newest, changes, waiting = busy_portfolio()
    text = home_facts_text(projects, newest=newest, changes=changes, today=DAY, waiting=waiting, requests=2)
    assert len(text) <= 2_800, len(text)  # every part of every project has something: never in practice
    assert all(len(line) <= MAX_LINE for line in text.splitlines())


def usual_summary(slug: str, name: str, emails: int) -> DailySummary:
    return DailySummary(
        workspace=slug,
        name=name,
        day=DAY,
        made_at=NOW,
        window_start=NOW - timedelta(days=1),
        health=Health.WARN if emails else Health.OK,
        unread=(),
        sources=(),
        sample_left_out=(),
        changes=(),
        alerts=AlertsFact(opened=1, closed=1, counted_since=NOW - timedelta(days=1)),
        inbox=InboxFact(severe=1, high=4, other=emails, drafts=2) if emails else None,
    )


def test_a_usual_day_for_six_projects_is_within_1500_characters() -> None:
    projects = [project(slug, name, cards=(revenue_card(),) if slug < "d" else ()) for slug, name in SIX]
    newest = {slug: row(usual_summary(slug, name, 40 if slug < "c" else 0)) for slug, name in SIX}
    down = Change(at=NOW, kind="site.down", from_state="up", to_state="down", line="x")
    changes = {"alpha": [down, down], "charlie": [down]}
    waiting = {
        "alpha": Waiting(emails=277, severe=3, proposals=1),
        "bravo-kin": Waiting(emails=12, severe=0, proposals=2),
    }
    text = home_facts_text(projects, newest=newest, changes=changes, today=DAY, waiting=waiting, requests=1)
    assert len(text) <= 1_500, len(text)


def test_a_backends_change_is_named_as_one_never_as_a_site_down() -> None:
    projects = [project("alpha", "Alpha")]
    paused = Change(at=NOW, kind="backend.changed", from_state="fine", to_state="paused", line="x")
    text = home_facts_text(
        projects, newest={}, changes={"alpha": [paused]}, today=DAY, waiting={}, requests=0
    )
    assert "Alpha: backend changed 1x" in text
    assert "site down" not in text


def test_no_email_subject_sender_or_customer_name_can_reach_it() -> None:
    projects, newest, changes, waiting = busy_portfolio()
    text = home_facts_text(projects, newest=newest, changes=changes, today=DAY, waiting=waiting, requests=0)
    assert not any(secret in text for secret in SECRETS)


class FakeSummaries:
    def __init__(self, newest: Mapping[str, SummaryRow] | StoreError) -> None:
        self._newest = newest

    async def newest(self) -> Mapping[str, SummaryRow]:
        if isinstance(self._newest, StoreError):
            raise self._newest
        return self._newest


class FakeTimeline:
    def __init__(self, changes: Mapping[str, Sequence[Change]], *, fail_today: bool = False) -> None:
        self._changes = changes
        self._fail_today = fail_today

    async def today(self) -> date:
        if self._fail_today:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return DAY

    async def board_day(self, day: date) -> Mapping[str, Sequence[Change]]:
        assert day == DAY
        return self._changes


class FakeProposals:
    """Proposals whose arguments hold an email's words: only their count may be used."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    async def listed(self, workspace_id: UUID, *, limit: int = 50) -> list[ProposalView]:
        if self.fail:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        args: dict[str, object] = {"subject": SECRET_SUBJECT, "to": SECRET_SENDER, "body": SECRET_CUSTOMER}
        return [self._one(args, "proposed"), self._one(args, "proposed"), self._one(args, "approved")]

    @staticmethod
    def _one(arguments: dict[str, object], status: str) -> ProposalView:
        return ProposalView(
            id=uuid4(),
            run_id=uuid4(),
            tool="send_email",
            server=None,
            server_tool=None,
            arguments=arguments,
            status=status,
            held=False,
            tainted=False,
            approved_at=None,
            finished_at=None,
            outcome=None,
            created_at=NOW,
            reached=None,
        )


class FakeEmails:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    async def count(self, workspace_id: UUID) -> EmailsWaitingOut:
        if self.fail:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return EmailsWaitingOut(waiting=4, severe=1)


def test_read_from_every_source_it_counts_and_never_copies_words() -> None:
    projects, newest, changes, _ = busy_portfolio()

    async def requests() -> int:
        return 3

    facts = HomeFacts(
        summaries=FakeSummaries(newest),
        timeline=FakeTimeline(changes),
        proposals=FakeProposals(),
        emails=FakeEmails(),
    )
    text = asyncio.run(facts.text(projects[:1], requests))
    assert (
        "  - Alpha Vault: urgent health; 3 escalated for review; 2 proposals to approve; "
        "4 emails need a person (1 severe)\n  - 3 Customize requests to approve"
    ) in text
    assert (
        "Changes today (2030-01-02):\n  - Alpha Vault: health changed 1x, site down 1x, site back up 1x"
        in text
    )
    yesterday = "Yesterday's actions and events (daily summary of 2030-01-02; counts only):"
    assert f"{yesterday}\n  - Alpha Vault: needs you now" in text
    assert "Revenue (no weekly figure is kept" in text
    assert not any(secret in text for secret in SECRETS)


def test_a_projects_chat_has_no_revenue_section_and_no_customize_requests() -> None:
    projects, *_ = busy_portfolio()
    text = asyncio.run(HomeFacts().text(projects[:1], revenue=False))
    assert text == (
        "Yesterday's actions and events:\n  - Alpha Vault: no summary yet\nChanges today: none\n"
        "Escalated to you (Action required; emails from the last 7 days):\n"
        "  - Alpha Vault: urgent health; 3 escalated for review"
    )


def test_a_source_that_cannot_be_read_says_so_and_is_logged(capsys: pytest.CaptureFixture[str]) -> None:
    projects, *_ = busy_portfolio()

    async def requests() -> int:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    facts = HomeFacts(
        summaries=FakeSummaries(StoreError(StoreErrorCode.UNAVAILABLE, "down")),
        timeline=FakeTimeline({}, fail_today=True),
        proposals=FakeProposals(fail=True),
        emails=FakeEmails(fail=True),
    )
    text = asyncio.run(facts.text(projects[:1], requests))
    assert "Yesterday's actions and events (daily summaries): could not check" in text
    assert "Changes today: could not check" in text
    assert "proposals could not check; emails could not check" in text
    assert "Customize requests: could not check" in text
    said = capsys.readouterr().err
    assert said.count("home_facts_not_read") == 5
    assert "Could not read the daily summaries" in said


# --- each section --------------------------------------------------------------------------------------


def test_summary_counts_in_plain_words() -> None:
    assert summary_counts(heavy_summary("alpha", "Alpha")) == (
        "needs you now; 1 unread; 2 flagged; 3 alerts (2 back up); agent runs: 4 missed, 2 skipped; "
        "137 emails (3 severe, 14 high), 5 drafts"
    )
    quiet = DailySummary(
        workspace="alpha",
        name="Alpha",
        day=DAY,
        made_at=NOW,
        window_start=NOW,
        health=Health.OK,
        unread=(),
        sources=(),
        sample_left_out=(),
        changes=(Change_(),),
        agents=AgentsFact(agents=2, on=2, workspace_on=True, spent_minor=0, skipped_count=1),
        inbox=InboxFact(severe=0, high=0, other=1),
    )
    assert summary_counts(quiet) == "all fine; 1 number moved; agent runs: 1 skipped; 1 email"


def Change_() -> SummaryChange:  # noqa: N802  # one moved number, for the summary above
    return SummaryChange(title="Revenue", label="MRR", before=Count(value=1), after=Count(value=2))


def test_yesterday_says_when_a_summary_is_missing_unreadable_or_older() -> None:
    first, second, third = project("alpha", "Alpha"), project("bravo", "Bravo"), project("charlie", "Charlie")
    broken = SummaryRow(day=DAY, made_at=NOW, facts={"not": "a summary"})
    older = heavy_summary("charlie", "Charlie").model_copy(update={"day": DAY - timedelta(days=3)})
    lines = yesterday_lines([first, second, third], {"alpha": broken, "charlie": row(older)})
    assert lines[0] == "Yesterday's actions and events (daily summary of 2030-01-02; counts only):"
    assert lines[1:3] == ["  - Alpha: unreadable", "  - Bravo: no summary yet"]
    assert lines[3].startswith("  - Charlie (2029-12-30): needs you now")


def test_a_long_line_is_cut() -> None:
    currencies = ("USD", "EUR", "GBP", "AED", "SAR", "CAD", "AUD")
    card = Card(
        id="stripe",
        title="Revenue",
        source="Stripe",
        freshness=Freshness.FRESH,
        sample=False,
        metrics=tuple(
            Metric(label=f"MRR ({c})", value=Money(minor=123_456_789, currency=c)) for c in currencies
        ),
    )
    lines = revenue_lines([project("alpha", "N" * 40, cards=(card,))])
    assert len(lines[1]) == MAX_LINE
    assert lines[1].endswith("...")


def test_today_lists_only_projects_with_changes_and_names_other_kinds() -> None:
    first, second = project("alpha", "Alpha"), project("bravo", "Bravo")
    changes = {"alpha": [Change(at=NOW, kind="deploy.done", from_state=None, to_state="ok", line="x")] * 2}
    assert today_lines([first, second], changes, DAY) == [
        "Changes today (2030-01-02):",
        "  - Alpha: other 2x",
    ]
    assert today_lines([first], {}, None) == ["Changes today: none"]
    assert today_lines([first], None, DAY) == ["Changes today: could not check"]


def test_nothing_waiting_is_said_in_one_line() -> None:
    assert waiting_lines([project("alpha", "Alpha")], {}, 0) == [
        "Escalated to you (Action required): nothing"
    ]


def test_revenue_takes_only_money_numbers_and_tags_sample_stale_and_unread_cards() -> None:
    other = Card(
        id="uptime",
        title="Uptime",
        source="Checker",
        freshness=Freshness.FRESH,
        sample=False,
        metrics=(Metric(label="Revenue-ish", value=Percent(basis_points=9_990)),),
    )
    no_money = Card(
        id="rc",
        title="Revenue",
        source="RevenueCat",
        freshness=Freshness.FRESH,
        sample=False,
        metrics=(
            Metric(label="Trials", value=Count(value=2)),
            Metric(label="Revenue this month", value=Money(minor=500, currency="USD"), detail="Tax included"),
        ),
    )
    stale = Card(
        id="stripe",
        title="Revenue",
        source="Stripe",
        freshness=Freshness.STALE,
        last_success_at=NOW,
        sample=False,
        metrics=(Metric(label="MRR", value=NotKnown(reason="freshness.stale")),),
    )
    projects = [
        project("alpha", "Alpha", cards=(revenue_card(), other, no_money)),
        project("bravo", "Bravo", cards=(revenue_card(sample=True),)),
        project("charlie", "Charlie", cards=(revenue_card(freshness=Freshness.NEVER), stale)),
    ]
    assert revenue_lines(projects)[1:] == [
        "  - Alpha (Paddle): MRR USD 123.45; Revenue excl. tax USD 123.45",
        "  - Alpha (RevenueCat): Revenue this month USD 5.00 (Tax included)",
        "  - Bravo (Paddle; SAMPLE (made-up numbers)): MRR USD 123.45; Revenue excl. tax USD 123.45",
        "  - Charlie (Paddle): not read yet",
        "  - Charlie (Stripe; data stale): MRR unknown (freshness.stale)",
    ]
    bare = Project(projects[0].summary, projects[0].workspace, None)
    assert revenue_lines([bare]) == ["Revenue: no revenue source is connected"]


# --- the agents ----------------------------------------------------------------------------------------


def agent(role_id: str, title: str, *, on: bool, cap: int | None = 500, spent: int = 0) -> AgentView:
    row = AgentRow(
        agent_id=uuid4(),
        role_id=role_id,
        version="1",
        enabled=on,
        model="local",
        cap_minor=cap,
        created_by="owner",
        created_at=NOW,
        changed_by="owner",
        changed_at=NOW,
        step_up_at=None,
    )
    return AgentView(agent=row, title=title, spent_minor=spent, newer_version=False)


def agents_of(
    *agents: AgentView, on: bool = True, cap: int | None = 1_000, spent: int = 0
) -> WorkspaceAgents:
    return WorkspaceAgents(enabled=on, cap_minor=cap, spent_minor=spent, agents=agents)


def test_each_agent_is_one_line_with_its_title_role_and_switch() -> None:
    first, second, third, fourth = (project(s, n) for s, n in SIX[:4])
    seen: dict[str, WorkspaceAgents | None] = {
        "alpha": agents_of(
            agent("analytics", "Analytics", on=True),
            agent("researcher", "Researcher", on=False, cap=None),
            agent("writer", "Writer", on=True, cap=200, spent=200),
        ),
        "bravo-kin": agents_of(agent("analytics", "Analytics", on=True), on=False, cap=None),
        "charlie": agents_of(),
        "delta": None,
    }
    assert agents_lines([first, second, third, fourth, project("echo", "Echo")], seen) == [
        "Agents (an agent runs only when it and its project's switch are on and both have a cap left):",
        "  - Alpha Vault: agents switch on",
        "    - Analytics (role analytics): on",
        "    - Researcher (role researcher): off; no monthly cap set",
        "    - Writer (role writer): on; this month's cap used up",
        "  - Bravo Kin: agents switch off; no monthly cap set",
        "    - Analytics (role analytics): on",
        "  - Charlie Platform: no agents",
        "  - Delta Agent: could not check",
    ]
    assert agents_lines([first], {}) == []


def test_the_agents_lines_name_no_spend_so_they_stay_the_same_while_nothing_is_switched() -> None:
    first = project("alpha", "Alpha")
    before = agents_lines([first], {"alpha": agents_of(agent("analytics", "Analytics", on=True, spent=1))})
    after = agents_lines([first], {"alpha": agents_of(agent("analytics", "Analytics", on=True, spent=99))})
    assert before == after
    assert not any(ch.isdigit() for ch in "".join(before))


class FakeAgents:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.asked: list[UUID] = []

    async def view(self, workspace_id: UUID) -> WorkspaceAgents:
        self.asked.append(workspace_id)
        if self.fail:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return agents_of(agent("analytics", "Analytics", on=True))


def test_the_agents_come_first_for_each_project_asked_about() -> None:
    projects, *_ = busy_portfolio()
    found = FakeAgents()
    text = asyncio.run(HomeFacts(agents=found).text(projects[:2], revenue=False))
    assert text.startswith(
        "Agents (an agent runs only when it and its project's switch are on and both have a cap left):\n"
        "  - Alpha Vault: agents switch on\n    - Analytics (role analytics): on\n"
        "  - Bravo Kin: agents switch on\n    - Analytics (role analytics): on\n"
        "Yesterday's actions"
    )
    assert found.asked == [p.workspace.workspace_id for p in projects[:2]]


def test_agents_that_cannot_be_read_say_so_and_are_logged(capsys: pytest.CaptureFixture[str]) -> None:
    projects, *_ = busy_portfolio()
    text = asyncio.run(HomeFacts(agents=FakeAgents(fail=True)).text(projects[:1], revenue=False))
    assert "  - Alpha Vault: could not check\n" in text
    assert "home_facts_not_read" in capsys.readouterr().err


def test_six_projects_with_their_agents_stay_bounded() -> None:
    projects, newest, changes, waiting = busy_portfolio()
    crew = tuple(agent(f"role-{n}", f"Role number {n}", on=n % 2 == 0) for n in range(4))
    seen: dict[str, WorkspaceAgents | None] = {p.workspace.slug: agents_of(*crew) for p in projects}
    alone = "\n".join(agents_lines(projects, seen))
    assert len(alone) <= 1_500, len(alone)  # four agents in each of six projects
    text = home_facts_text(
        projects, newest=newest, changes=changes, today=DAY, waiting=waiting, requests=2, agents=seen
    )
    assert all(len(line) <= MAX_LINE for line in text.splitlines())
