"""``revenue.read``: an agent gets its own project's revenue, whichever payment service that is.

Every number and project is made up.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
import yaml

from agentzaaheen.core.api.connector_reads import Statuses
from agentzaaheen.core.api.live import LivePortfolio, Offer
from agentzaaheen.core.api.payment_reads import REVENUE_TOOLS, PaymentReads, no_payment_service
from agentzaaheen.core.api.sample import SamplePortfolio
from agentzaaheen.core.api.summary import SourceFact, Unread
from agentzaaheen.core.api.views import Card, Count, Metric, Money, NotKnown
from agentzaaheen.core.metrics import Freshness
from agentzaaheen.core.policy import RunTools
from agentzaaheen.core.sdk import DataClass, ToolLevel, Trust, WrongRequestError
from agentzaaheen.core.sdk.revenue import PAYMENT_SERVICES, REVENUE_READ, PaymentService
from agentzaaheen.core.store import StoreError, StoreErrorCode, SummaryRow, WorkspaceRow
from tests.unit.test_connector_reads import EVA, OTHER, WORKSPACE, Cards, call, github_card
from tests.unit.test_connector_reads_more import Kept, _row, _summary

NOW = datetime(2026, 1, 21, 6, 0, tzinfo=UTC)
TODAY = NOW.date()
NONE = no_payment_service("Eva")


def card(service: str, minor: int = 100_00, currency: str = "USD", **more: object) -> Card:
    """A service's Revenue card, fresh and real unless said otherwise."""
    fields: dict[str, object] = {
        "id": service, "title": "Revenue", "source": f"{service.title()} (live)",
        "freshness": Freshness.FRESH,
        "last_success_at": NOW, "sample": False,
        "metrics": (Metric(label="MRR", value=Money(minor=minor, currency=currency)),), **more,
    }  # fmt: skip
    return Card.model_validate(fields)


def unread_card(service: str, freshness: Freshness = Freshness.STALE) -> Card:
    gone = (Metric(label="MRR", value=NotKnown(reason=f"freshness.{freshness.value}")),)
    at = None if freshness is Freshness.NEVER else NOW
    return card(service, freshness=freshness, last_success_at=at, metrics=gone)


def stand(found: Mapping[str, str]) -> Statuses:
    async def statuses(workspace: WorkspaceRow) -> Mapping[str, str]:
        assert workspace == WORKSPACE  # only ever asked about the agent's own workspace
        return found

    return statuses


async def broken(_workspace: WorkspaceRow) -> Mapping[str, str]:
    raise StoreError(StoreErrorCode.UNAVAILABLE, "no answer")


def ask(
    *cards: Card,
    statuses: Statuses | None = None,
    args: dict[str, object] | None = None,
    kept: Sequence[SummaryRow] | None = None,
    services: Sequence[PaymentService] = PAYMENT_SERVICES,
) -> str:
    portfolio = Cards("eva", *cards)
    reads = PaymentReads(
        lambda: portfolio,  # type: ignore[arg-type,return-value]
        lambda wid: WORKSPACE if wid == EVA else None,
        statuses=statuses,
        history=None if kept is None else Kept(kept),
        clock=None if kept is None else (lambda: NOW),
        services=services,
    )
    return call(asyncio.run(reads.tools_for(EVA)), REVENUE_READ, args)


def test_it_is_an_internal_untrusted_read_that_names_no_vendor() -> None:
    (spec,) = REVENUE_TOOLS.values()
    assert spec.name == REVENUE_READ
    assert (spec.level, spec.outbound, spec.target_kind) == (ToolLevel.READ, False, None)
    assert (spec.output_data_class, spec.result_trust) == (DataClass.INTERNAL, Trust.UNTRUSTED)
    assert '{"since": "30d"}' in spec.description
    assert not any(s.name.lower() in spec.description.lower() for s in PAYMENT_SERVICES)


@pytest.mark.parametrize(("service", "other"), [("paddle", "Stripe"), ("stripe", "Paddle")])
def test_it_answers_from_the_one_service_the_project_has(service: str, other: str) -> None:
    text = ask(github_card(), card(service), statuses=stand({service: "live", "github": "live"}))
    assert text.startswith(f"Project: Eva\nFrom {service.title()}:\nCard: Revenue (source {service.title()}")
    assert "MRR: USD 100.00" in text
    assert other not in text
    assert "Several" not in text
    assert "Open issues" not in text


def test_several_services_are_answered_apart_and_never_added() -> None:
    text = ask(card("paddle", 100_00), card("stripe", 250_00, "EUR"))
    first, second = text.split("From Stripe:")
    assert "MRR: USD 100.00" in first
    assert "MRR: EUR 250.00" in second
    assert "never add two services or two currencies together" in first
    assert "350" not in text


def test_no_payment_service_is_said_plainly() -> None:
    assert "No payment service is connected to this app for Eva" in NONE
    assert ask(github_card()) == NONE
    for status in ("disconnected", "removed"):
        assert ask(statuses=stand({"stripe": status, "github": "live"})) == NONE
    assert ask(args={"since": "7d"}, kept=[]) == NONE


def test_the_dashboards_not_connected_and_sample_cards_are_not_numbers() -> None:
    offers = [Offer(s.connector, s.name, s.card, "any") for s in PAYMENT_SERVICES]
    board = LivePortfolio(SamplePortfolio(NOW), offers=offers, names=lambda: {"eva": "Eva"})
    detail = board.project("eva")
    assert detail is not None
    assert {c.id for c in detail.cards} >= {"paddle", "stripe"}
    assert ask(*detail.cards) == NONE
    assert ask(card("paddle", sample=True)) == NONE


@pytest.mark.parametrize("freshness", [Freshness.STALE, Freshness.NEVER])
def test_a_failed_read_says_it_failed(freshness: Freshness) -> None:
    text = ask(unread_card("stripe", freshness))
    assert "Stripe is connected, but it could not be read" in text
    assert "not zero" in text
    assert "MRR: unknown" in text
    assert "No payment service" not in text


@pytest.mark.parametrize(
    ("status", "said"),
    [
        ("live", "there are no numbers from it now"),
        ("failing", "it could not be read"),
        ("refused_now_writes", "reading it was stopped"),
    ],
)
def test_a_connection_with_no_card_is_never_called_not_connected(status: str, said: str) -> None:
    text = ask(statuses=stand({"stripe": status}))
    assert "Stripe is connected, but" in text
    assert said in text
    assert "No payment service" not in text
    assert "Paddle" not in text


@pytest.mark.parametrize(
    ("cards", "statuses", "connected"),
    [
        ((), stand({"stripe": "live"}), True),
        ((card("paddle"),), broken, True),  # its own numbers are there: no need to ask
        ((), stand({"stripe": "disconnected", "github": "live"}), False),
        ((), broken, None),
    ],
)
def test_whether_the_project_has_a_payment_service(
    cards: tuple[Card, ...], statuses: Statuses, connected: bool | None
) -> None:
    portfolio = Cards("eva", *cards)
    reads = PaymentReads(
        lambda: portfolio,  # type: ignore[arg-type,return-value]
        lambda _: WORKSPACE,
        statuses=statuses,
    )
    assert asyncio.run(reads.connected(WORKSPACE)) is connected


def test_connections_that_could_not_be_checked_are_not_called_missing() -> None:
    for args in ({}, {"since": "7d"}):
        text = ask(statuses=broken, args=dict(args), kept=[])
        assert "Whether Paddle or Stripe or RevenueCat is connected could not be checked" in text
        assert "No payment service" not in text
    text = ask(card("paddle"), statuses=broken)
    assert "MRR: USD 100.00" in text
    assert "Whether Stripe or RevenueCat is connected could not be checked" in text


@pytest.mark.parametrize(
    "args",
    [{"project": "other"}, {"workspace": str(OTHER)}, {"since": "7d", "project": "other"}, {"since": "1y"},
     {"since": 7}, {"service": "stripe"}],
)  # fmt: skip
def test_a_call_that_does_not_fit_reads_nothing(args: dict[str, object]) -> None:
    with pytest.raises(WrongRequestError) as caught:
        ask(card("paddle"), args=args, kept=[])
    assert caught.value.advice.startswith("Not read: ")
    assert "Args:" in caught.value.advice
    assert "stripe" not in caught.value.advice


def test_two_workspaces_each_get_only_their_own() -> None:
    other = WorkspaceRow(OTHER, "shop", "Shop")
    mine = Cards("eva", card("paddle", 111_00))
    theirs = Cards("shop", card("stripe", 222_00))
    rows = {EVA: WORKSPACE, OTHER: other}

    class Both:
        def project(self, project_id: str) -> object:
            return mine.project(project_id) or theirs.project(project_id)

    async def statuses(workspace: WorkspaceRow) -> Mapping[str, str]:
        return {"paddle": "live"} if workspace == WORKSPACE else {"stripe": "live"}

    reads = PaymentReads(Both, rows.get, statuses=statuses)  # type: ignore[arg-type]
    first = call(asyncio.run(reads.tools_for(EVA)), REVENUE_READ)
    second = call(asyncio.run(reads.tools_for(OTHER)), REVENUE_READ)
    assert "111.00" in first
    assert "222.00" in second
    assert not any(word in first for word in ("222", "Stripe", "Shop"))
    assert not any(word in second for word in ("111", "Paddle", "Eva"))
    unknown = UUID("00000000-0000-4000-8000-0000000000ff")
    assert asyncio.run(reads.tools_for(unknown)) == RunTools()


def test_a_new_service_is_one_entry() -> None:
    added = (*PAYMENT_SERVICES, PaymentService(connector="till", card="till-card", name="Till"))
    text = ask(card("till-card", 5_00), services=added, statuses=stand({"till": "live"}))
    assert "From Till:" in text
    assert "USD 5.00" in text


# ---- day by day


def fact(service: str, subscribers: int) -> SourceFact:
    metrics = (Metric(label="Active subscribers", value=Count(value=subscribers)),)
    return SourceFact(card=service, title="Revenue", metrics=metrics, flagged=())


def day(ago: int, *sources: SourceFact, unread: Sequence[Unread] = ()) -> SummaryRow:
    at: date = TODAY - timedelta(days=ago)
    return _row(at, _summary(at, sources=sources, unread=unread))


SINCE: dict[str, object] = {"since": "7d"}
FAILED = Unread(title="Revenue", reason="source.auth")


def test_each_service_has_its_own_days_and_its_own_change() -> None:
    kept = [day(1, fact("paddle", 10), fact("stripe", 40)), day(0, fact("paddle", 20), fact("stripe", 30))]
    text = ask(card("paddle"), card("stripe"), args=SINCE, kept=kept)
    first, second = text.split("Project: Eva, Stripe totals")
    assert "Project: Eva, Paddle totals" in first
    assert "never add two services" in first
    assert "up by 100%, from 10 to 20" in first
    assert "down by 25%, from 40 to 30" in second


def test_a_day_that_failed_names_the_service_only_when_it_is_known() -> None:
    both = (card("paddle"), card("stripe"))
    known = ask(*both, args=SINCE, kept=[day(0, fact("paddle", 10), unread=[FAILED])])
    assert "2026-01-21: could not be read (source.auth)" in known.split("Stripe totals")[1]
    all_failed = ask(*both, args=SINCE, kept=[day(0, unread=[FAILED, FAILED])])
    assert all_failed.count("2026-01-21: could not be read (source.auth)") == 2
    unclear = ask(*both, args=SINCE, kept=[day(0, unread=[FAILED])])
    assert unclear.count("that day's summary does not say which") == 2
    never = ask(*both, args=SINCE, kept=[day(0, unread=[Unread(title="Stripe", reason="source.auth")])])
    paddle, stripe = never.split("Stripe totals")
    assert "no real numbers that day" in paddle
    assert "could not be read (source.auth)" in stripe


def test_days_kept_before_a_service_was_disconnected_are_still_shown_as_such() -> None:
    text = ask(statuses=stand({"stripe": "disconnected"}), args=SINCE, kept=[day(3, fact("stripe", 7))])
    assert text.startswith("Stripe is not connected now; these are the totals kept while it was.")
    assert "2026-01-18 at 05:00 UTC: Active subscribers: 7" in text
    old = ask(statuses=stand({}), args=SINCE, kept=[day(7, fact("stripe", 7)), _row(TODAY, {"not": "one"})])
    assert old == NONE  # before the days asked for


def test_a_connected_service_with_a_failed_read_says_so_above_its_days() -> None:
    text = ask(unread_card("stripe"), args=SINCE, kept=[])
    assert text.startswith("Stripe is connected, but it could not be read.")
    assert "no daily summary was kept in those 7 days" in text


def test_without_kept_summaries_only_the_newest_totals_work() -> None:
    assert "Day-by-day numbers cannot be read here" in ask(card("paddle"), args=SINCE)


def test_every_payment_connector_we_ship_is_one_the_tool_answers_from() -> None:
    """A new payment connector left out of the list would leave its projects without revenue numbers."""
    folder = Path(__file__).resolve().parents[2] / "src" / "agentzaaheen" / "plugins" / "connectors"
    shipped = {
        found["id"]
        for file in folder.glob("*/plugin.yaml")
        if (found := yaml.safe_load(file.read_text(encoding="utf-8")))["interface"]["category"] == "Revenue"
    }
    assert shipped == {service.connector for service in PAYMENT_SERVICES}
