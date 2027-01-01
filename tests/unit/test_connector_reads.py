"""An agent's connector reads (F15 slice 4): its own project's live card, never sample numbers."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import UUID

import pytest

from agentzaaheen.core.api.connector_reads import (
    CONNECTOR_TOOLS,
    GITHUB_READ,
    PADDLE_READ,
    SUPABASE_READ,
    ConnectorReads,
)
from agentzaaheen.core.api.views import (
    Card,
    Count,
    Entry,
    Health,
    Metric,
    Money,
    NotKnown,
    ProjectDetail,
    ProjectSummary,
    Tone,
)
from agentzaaheen.core.metrics import Freshness
from agentzaaheen.core.policy import RunTools
from agentzaaheen.core.sdk import DataClass, ToolLevel, Trust, WrongRequestError
from agentzaaheen.core.store import WorkspaceRow

NOW = datetime(2026, 12, 5, 6, 0, tzinfo=UTC)
EVA = UUID("00000000-0000-4000-8000-0000000000c2")
OTHER = UUID("00000000-0000-4000-8000-0000000000c3")


def github_card(*, sample: bool = False, fresh: bool = True) -> Card:
    if not fresh:
        return Card(
            id="github", title="Code", source="GitHub", freshness=Freshness.STALE, last_success_at=NOW,
            sample=sample, metrics=(Metric(label="Open issues", value=NotKnown(reason="github.stale")),),
        )  # fmt: skip
    return Card(
        id="github",
        title="Code",
        source="GitHub",
        freshness=Freshness.FRESH,
        last_success_at=NOW,
        sample=sample,
        metrics=(Metric(label="Open issues", value=Count(value=7)),),
        entries=(Entry(text="Newest build on main passed (abc1234)", tone=Tone.OK, at=NOW),),
    )


def paddle_card(*, sample: bool) -> Card:
    return Card(
        id="paddle",
        title="Revenue",
        source="Paddle",
        freshness=Freshness.FRESH,
        last_success_at=NOW,
        sample=sample,
        metrics=(Metric(label="MRR", value=Money(minor=4242_00, currency="USD")),),
    )


class Cards:
    """A portfolio with one project, ``slug``, holding the given cards."""

    def __init__(self, slug: str, *cards: Card) -> None:
        self.slug = slug
        self.cards = cards

    def projects(self) -> tuple[ProjectSummary, ...]:
        return (self._summary(),)

    def project(self, project_id: str) -> ProjectDetail | None:
        return ProjectDetail(project=self._summary(), cards=self.cards) if project_id == self.slug else None

    def models(self) -> object:  # pragma: no cover  # not used by the tools
        raise NotImplementedError

    def _summary(self) -> ProjectSummary:
        sample = any(c.sample for c in self.cards)
        return ProjectSummary(
            id=self.slug, name="Eva", summary="", health=Health.OK, escalations=0, sample=sample
        )


WORKSPACE = WorkspaceRow(EVA, "eva", "Eva")


def reads(*cards: Card, slug: str = "eva") -> ConnectorReads:
    portfolio = Cards(slug, *cards)
    return ConnectorReads(lambda: portfolio, lambda wid: WORKSPACE if wid == EVA else None)  # type: ignore[arg-type,return-value]


def call(found: RunTools, tool: str, args: dict[str, object] | None = None) -> str:
    async def go() -> str:
        return await found.runs[tool]({} if args is None else args, None)

    return asyncio.run(go())


def test_each_tool_is_an_internal_untrusted_read_that_never_goes_out() -> None:
    assert set(CONNECTOR_TOOLS) == {GITHUB_READ, PADDLE_READ, SUPABASE_READ}
    for spec in CONNECTOR_TOOLS.values():
        assert spec.level is ToolLevel.READ
        assert spec.output_data_class is DataClass.INTERNAL
        assert spec.result_trust is Trust.UNTRUSTED
        assert spec.outbound is False
        assert spec.target_kind is None
        assert "{}" in spec.description


def test_a_live_card_is_handed_over_as_the_chat_sees_it() -> None:
    found = asyncio.run(reads(github_card()).tools_for(EVA))
    text = call(found, GITHUB_READ)
    assert text.startswith("Project: Eva\nCard: Code (source GitHub; real; data fresh)")
    assert "Open issues: 7" in text
    assert "Newest build on main passed (abc1234)" in text


def test_money_is_written_by_code() -> None:
    text = call(asyncio.run(reads(paddle_card(sample=False)).tools_for(EVA)), PADDLE_READ)
    assert "MRR: USD 4242.00" in text


def test_a_sample_card_is_never_handed_over_as_numbers() -> None:
    text = call(asyncio.run(reads(paddle_card(sample=True)).tools_for(EVA)), PADDLE_READ)
    assert "Paddle is not connected to this app for Eva" in text
    assert "4242" not in text


def test_a_card_that_only_offers_to_connect_is_not_connected() -> None:
    offered = paddle_card(sample=False).model_copy(update={"connected": False, "metrics": ()})
    text = call(asyncio.run(reads(offered).tools_for(EVA)), PADDLE_READ)
    assert "Paddle is not connected to this app for Eva" in text


def test_a_project_without_the_card_or_unknown_to_the_portfolio_is_not_connected() -> None:
    found = asyncio.run(reads(github_card()).tools_for(EVA))
    assert "Supabase is not connected" in call(found, SUPABASE_READ)
    elsewhere = asyncio.run(reads(github_card(), slug="someone-else").tools_for(EVA))
    assert "GitHub is not connected" in call(elsewhere, GITHUB_READ)


def test_stale_numbers_stay_unknown_with_their_reason() -> None:
    text = call(asyncio.run(reads(github_card(fresh=False)).tools_for(EVA)), GITHUB_READ)
    assert "Open issues: unknown (github.stale)" in text
    assert "data stale" in text


def test_the_numbers_are_read_when_asked_not_when_the_run_starts() -> None:
    portfolio = Cards("eva", github_card(sample=True))
    tools = ConnectorReads(lambda: portfolio, lambda _wid: WORKSPACE)  # type: ignore[arg-type,return-value]
    found = asyncio.run(tools.tools_for(EVA))
    portfolio.cards = (github_card(),)  # the hourly read came in after the run began
    assert "Open issues: 7" in call(found, GITHUB_READ)


@pytest.mark.parametrize("tool", [GITHUB_READ, PADDLE_READ, SUPABASE_READ])
@pytest.mark.parametrize("args", [{"project": "zaaheen"}, {"q": "x"}, {"": ""}, {"repo": "other/repo"}])
def test_an_unknown_argument_reads_nothing_so_no_other_project_can_be_named(
    tool: str, args: dict[str, object]
) -> None:
    found = asyncio.run(reads(github_card(), paddle_card(sample=False)).tools_for(EVA))
    with pytest.raises(WrongRequestError) as caught:
        call(found, tool, args)
    assert caught.value.advice.startswith("Not read: 1 argument(s) this tool does not know")
    assert "Args:" in caught.value.advice  # what it takes, in plain words
    assert "other/repo" not in caught.value.advice


def test_only_runs_are_offered_never_specs_or_targets() -> None:
    found = asyncio.run(reads(github_card()).tools_for(EVA))
    assert found.specs == {}
    assert found.targets == frozenset()
    assert set(found.runs) == {GITHUB_READ, PADDLE_READ, SUPABASE_READ}


def test_an_unknown_or_archived_workspace_gets_nothing() -> None:
    assert asyncio.run(reads(github_card()).tools_for(OTHER)) == RunTools()


def test_the_dashboard_hands_a_run_every_sources_tools_together() -> None:
    from tools.dashboard import _workspace_tools  # noqa: PLC0415  # the dashboard's own helper

    async def folders(_wid: UUID) -> RunTools:
        return RunTools(specs=dict(CONNECTOR_TOOLS), runs={})

    async def go() -> RunTools:
        return await _workspace_tools(reads(github_card()).tools_for, folders)(EVA)

    merged = asyncio.run(go())
    assert set(merged.runs) == {GITHUB_READ, PADDLE_READ, SUPABASE_READ}
    assert set(merged.specs) == set(CONNECTOR_TOOLS)


def test_every_agent_tool_here_includes_the_connector_reads() -> None:
    from tools.dashboard import agent_tools  # noqa: PLC0415  # the dashboard is heavy to import

    for search in (True, False):
        tools = agent_tools(search=search)
        assert {GITHUB_READ, PADDLE_READ, SUPABASE_READ, "revenue.read"} <= set(tools)
        assert ("web.search" in tools) is search
        assert "web.read" in tools
        assert "uptime.read" in tools


def test_a_workspace_supplies_only_runs_of_our_read_tools_the_agent_holds() -> None:
    from agentzaaheen.core.runner import Runner  # noqa: PLC0415

    async def ours(_args: object, _target: object) -> str:
        return "ours"

    async def theirs(_args: object, _target: object) -> str:
        return "theirs"

    runner = object.__new__(Runner)
    runner._tools = {**CONNECTOR_TOOLS, "web.read": CONNECTOR_TOOLS[GITHUB_READ]}
    runner._tool_runs = {"web.read": ours}
    found = RunTools(runs={GITHUB_READ: theirs, PADDLE_READ: theirs, "web.read": theirs, "x.read": theirs})
    held = frozenset({GITHUB_READ, "web.read", "x.read"})
    assert set(runner._own_runs(found, held)) == {GITHUB_READ}


def test_one_failing_source_never_hides_the_others() -> None:
    from tools.dashboard import _workspace_tools  # noqa: PLC0415  # the dashboard's own helper

    async def broken(_wid: UUID) -> RunTools:
        raise RuntimeError("database busy")

    async def go() -> RunTools:
        return await _workspace_tools(broken, reads(github_card()).tools_for)(EVA)

    assert set(asyncio.run(go()).runs) == {GITHUB_READ, PADDLE_READ, SUPABASE_READ}
