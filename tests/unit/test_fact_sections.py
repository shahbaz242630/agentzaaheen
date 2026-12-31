"""Health, numbers, connections and open work as facts: a failed read is never fine, never zero."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from agentzaaheen.core.api.fact_builder import Gathered, make_sheet
from agentzaaheen.core.api.fact_standing import Link, Service, standings
from agentzaaheen.core.api.live import Offer, not_connected_card
from agentzaaheen.core.api.summary import DailySummary, SourceFact
from agentzaaheen.core.api.views import Card, Count, Entry, Health, Metric, Money, NotKnown, Percent, Tone
from agentzaaheen.core.metrics import Freshness
from agentzaaheen.core.sdk.code_review import OpenPull, OpenPulls
from agentzaaheen.core.sdk.fact_sheet import MAX_FACTS, Fact, FactSheet, FactState, Section
from agentzaaheen.core.store import SummaryRow

NOW = datetime(2026, 12, 31, 16, 0, tzinfo=UTC)
DAY = NOW.date()
SHOP = Service("shop-pay", "ShopPay", "Revenue", "shop-pay")
BASE = Service("basement", "Basement", "Backend", "basement")
MAIL = Service("mailman", "Mailman", "Email")
SERVICES = (SHOP, BASE, MAIL)
FINE = Entry(text="All 5 services healthy", tone=Tone.OK)
OK = "read.ok"


def card(name: str, *entries: Entry, metrics: Sequence[Metric] = (), **more: Any) -> Card:
    fields = {"id": name, "title": name.title(), "source": name.title(), "freshness": Freshness.FRESH,
              "last_success_at": NOW - timedelta(minutes=20), "sample": False}  # fmt: skip
    return Card(**(fields | more), entries=entries, metrics=tuple(metrics))


def broken(name: str, code: str = "net.timeout", last: datetime | None = None) -> Card:
    fresh = Freshness.NEVER if last is None else Freshness.STALE
    gone = Metric(label="MRR", value=NotKnown(reason=code))
    return card(name, metrics=[gone], freshness=fresh, last_success_at=last)


def count(label: str, value: int, detail: str | None = None) -> Metric:
    return Metric(label=label, value=Count(value=value), detail=detail)


def sheet(
    cards: Sequence[Card] | None = (), links: Mapping[str, Link] | None = None, **more: Any
) -> FactSheet:
    fields: dict[str, Any] = {"project": "garden", "day": DAY, "now": NOW, "cards": cards,
              "services": SERVICES, "links": links or {}, "changes": (), "pulls": None,
              "earlier": ()}  # fmt: skip
    return make_sheet(Gathered(**(fields | more)), lambda text: "Upperson" in text)


def fact(found: FactSheet, name: str) -> Fact:
    got = found.get(name)
    assert got is not None, [f.id for f in found.facts]
    return got


def live(at: datetime | None = NOW, code: str | None = OK, status: str = "live") -> Link:
    return Link(status, at, code)


# ---- health


def test_health_is_fine_only_when_every_source_was_read_and_one_says_so() -> None:
    whole = fact(sheet([card("basement", FINE)], {"basement": live()}), "health.all")
    assert whole.state is FactState.KNOWN
    assert whole.says == "1 connected source was read: 1 of them said all is well, and none shows a problem."


@pytest.mark.parametrize(
    ("cards", "links"),
    [
        ([card("basement", FINE), broken("shop-pay")], {}),  # one of two could not be read
        ([card("basement", FINE), broken("shop-pay", last=NOW - timedelta(days=1))], {}),
        ([card("basement", FINE)], {"shop-pay": live(None)}),  # connected, never read
        ([card("basement", FINE)], {"shop-pay": live()}),  # read before a restart, not here now
        ([card("basement", FINE)], {"shop-pay": live(status="failing", code="net.auth")}),
        ([card("basement", FINE)], {"shop-pay": live(status="refused_now_writes")}),
        ([card("basement", FINE)], {"mailman": live(NOW - timedelta(hours=9))}),  # an old read
        ([card("basement", FINE)], {"mailman": live(code="email.reconnect")}),
        ([card("basement")], {}),  # numbers only, no word on its health
        ([card("basement", metrics=[Metric(label="Disk", value=NotKnown(reason="source.unavailable"))])], {}),
    ],
)
def test_health_is_not_known_when_anything_is_missing(cards: list[Card], links: dict[str, Link]) -> None:
    whole = fact(sheet(cards, links), "health.all")
    assert whole.state is FactState.UNKNOWN
    assert "not known" in whole.says
    assert "all is well, and none" not in whole.says


def test_connections_that_cannot_be_looked_at_make_health_not_known() -> None:
    found = make_sheet(
        Gathered("garden", DAY, NOW, [card("basement", FINE)], SERVICES, None, (), None, ()),
        lambda _text: False,
    )
    assert fact(found, "health.all").state is FactState.UNKNOWN
    assert "could not be checked" in fact(found, "health.all").says
    area = fact(found, "connected.area.revenue")
    assert (area.state, area.reason) == (FactState.UNKNOWN, "sheet.not_checked")


def test_what_needs_a_look_is_told_with_its_lines_quoted() -> None:
    lines = (Entry(text="The auth service is unhealthy", tone=Tone.ALERT), FINE,
             Entry(text="Ask Made Upperson", tone=Tone.WARN))  # fmt: skip
    found = sheet([card("basement", *lines), card("shop-pay", Entry(text="Slow", tone=Tone.WARN))])
    one = fact(found, "health.basement")
    assert (one.says, one.weight) == ("Basement: 2 things need a look.", 0)
    assert [q.text for q in one.quotes] == [
        "The auth service is unhealthy", "(left out: it may hold customer details)",
    ]  # fmt: skip
    whole = fact(found, "health.all")
    assert whole.says == "1 source shows something urgent and 1 source shows something that needs a look."
    partly = fact(sheet([card("basement", *lines), broken("shop-pay")]), "health.all")
    assert partly.state is FactState.UNKNOWN
    assert partly.says.endswith("Of what was read, 1 source shows something urgent.")


def test_a_count_of_things_that_are_down_is_not_fine_though_the_card_has_no_line() -> None:
    one = fact(
        sheet([card("beats", metrics=[count("Checks down", 2), count("Checks up", 3)])]), "health.beats"
    )
    assert one.says == "Beats: 1 thing needs a look: Checks down 2."
    quiet = fact(sheet([card("beats", metrics=[count("Checks down", 0)])]), "health.beats")
    assert "does not say whether all is well" in quiet.says


def test_no_health_source_is_not_set_up_not_fine() -> None:
    offered = not_connected_card(Offer("basement", "Basement", "basement", "any"))
    sample = card("beats", FINE, sample=True)
    found = sheet([offered, sample])
    assert fact(found, "health.all").state is FactState.NOT_SET_UP
    assert found.get("health.beats") is None  # a sample is never a fact
    assert fact(found, "numbers.none").state is FactState.NOT_SET_UP
    assert "not zero" in fact(found, "numbers.none").says


# ---- numbers


def summary(day: date, *metrics: Metric) -> SummaryRow:
    made = DailySummary(
        workspace="garden", name="Garden", day=day, made_at=NOW, window_start=NOW, health=Health.OK,
        unread=(),
        sources=(SourceFact(card="shop-pay", title="Revenue", metrics=metrics, flagged=()),),
        sample_left_out=(), changes=(),
    )  # fmt: skip
    return SummaryRow(day, NOW, made.model_dump(mode="json"))


def test_a_number_stands_beside_its_earlier_dated_value() -> None:
    mrr = Metric(label="MRR", value=Money(minor=124_000, currency="USD"), detail="2 plans")
    before = Metric(label="MRR", value=Money(minor=100_000, currency="USD"))
    gone = Metric(label="MRR", value=NotKnown(reason="net.timeout"))
    rows = [summary(DAY, mrr), summary(DAY - timedelta(days=1), gone),
            summary(DAY - timedelta(days=2), before),
            SummaryRow(DAY - timedelta(days=3), NOW, {"broken": 1})]  # fmt: skip
    one = fact(sheet([card("shop-pay", metrics=[mrr])], earlier=rows), "numbers.shop-pay.mrr")
    assert (one.value, one.amount, one.unit) == ("USD 1240.00", 124_000, "USD")
    assert one.earlier is not None
    assert (one.earlier.day, one.earlier.value) == (DAY - timedelta(days=2), "USD 1000.00")
    assert one.quotes[0].text == "2 plans"


def test_a_running_total_is_compared_within_its_month_only() -> None:
    paid = count("Payments this month", 9)
    first = date(2026, 12, 1)
    yesterday = summary(date(2026, 11, 30), count("Payments this month", 80))
    shown = sheet([card("shop-pay", metrics=[paid])], day=first, earlier=[yesterday])
    one = fact(shown, "numbers.shop-pay.payments-this-month")
    assert one.earlier is None
    assert one.says.endswith("(running total since 2026-12-01)")
    same = summary(DAY - timedelta(days=1), count("Payments this month", 8))
    again = fact(sheet([card("shop-pay", metrics=[paid])], earlier=[same]), one.id)
    assert again.earlier is not None


def test_another_currency_is_not_compared() -> None:
    now, before = (Metric(label="MRR", value=Money(minor=5, currency=c)) for c in ("USD", "EUR"))
    rows = [summary(DAY - timedelta(days=1), before)]
    assert (
        fact(sheet([card("shop-pay", metrics=[now])], earlier=rows), "numbers.shop-pay.mrr").earlier is None
    )


def test_a_number_that_is_not_known_is_never_a_zero() -> None:
    metrics = [Metric(label="MRR", value=NotKnown(reason="net.timeout")), count("Trials", 0),
               count("Trials", 4), Metric(label="Disk used", value=Percent(basis_points=8_100))]  # fmt: skip
    found = sheet(
        [card("shop-pay", metrics=metrics), broken("basement")], {"mailman": live(status="failing")}
    )
    mrr = fact(found, "numbers.shop-pay.mrr")
    assert (mrr.state, mrr.value, mrr.amount) == (FactState.UNKNOWN, None, None)
    assert "not zero" in mrr.says
    assert fact(found, "numbers.shop-pay.trials").value == "0"  # read, and really none
    assert fact(found, "numbers.shop-pay.disk-used").unit == "bp"
    whole = fact(found, "numbers.basement")
    assert (whole.state, whole.reason) == (FactState.UNKNOWN, "net.timeout")
    assert fact(found, "numbers.mailman").reason == "source.unavailable"


def test_earlier_days_that_cannot_be_read_are_said() -> None:
    found = sheet([card("shop-pay", metrics=[count("Trials", 1)])], earlier=None)
    assert fact(found, "numbers.earlier").state is FactState.UNKNOWN


def test_no_cards_at_all_is_not_known_rather_than_not_set_up() -> None:
    found = sheet(None)
    assert fact(found, "numbers.none").reason == "sheet.not_checked"
    assert fact(found, "health.all").state is FactState.UNKNOWN


# ---- what is connected


def test_each_way_a_service_can_stand() -> None:
    old = NOW - timedelta(days=1)
    cards = [card("shop-pay", FINE), broken("basement", "freshness.stale", old), card("target", FINE)]
    found = sheet(cards, {"mailman": live()})
    assert fact(found, "connected.shop-pay").says == "ShopPay is connected and was read."
    stale = fact(found, "connected.basement")
    assert (stale.state, stale.read_at) == (FactState.STALE, old)
    assert fact(found, "connected.mailman").read_at == NOW
    assert fact(found, "connected.card.target").says == "Target is read too."
    assert not [f for f in found.of(Section.CONNECTED) if ".area." in f.id]


@pytest.mark.parametrize(
    ("link", "words", "reason"),
    [
        (live(None, None), "newest read is not here yet", "sheet.not_read_yet"),
        (live(status="failing", code="net.auth"), "refused our API key", "net.auth"),
        (live(status="failing", code=None), "could not be read", "source.unavailable"),
        (live(status="refused_now_writes"), "can now change things", "sheet.stopped"),
    ],
)
def test_a_connected_service_that_was_not_read(link: Link, words: str, reason: str) -> None:
    one = fact(sheet((), {"shop-pay": link}), "connected.shop-pay")
    assert (one.state, one.reason) == (FactState.UNKNOWN, reason)
    assert words in one.says


def test_nothing_connected_is_said_for_each_area_and_a_removed_connection_counts_as_none() -> None:
    found = sheet((), {"shop-pay": live(status="disconnected")})
    areas = {f.id: f for f in found.of(Section.CONNECTED)}
    assert set(areas) == {"connected.area.revenue", "connected.area.backend", "connected.area.email"}
    assert {f.state for f in areas.values()} == {FactState.NOT_SET_UP}
    assert {s.state for s in standings(SERVICES, {}, (), NOW)} == {"none"}


# ---- open work


def pull(number: int, title: str = "A change", *, draft: bool = False) -> OpenPull:
    return OpenPull(number=number, title=title, draft=draft, updated=DAY)


def pulls(*listed: OpenPull, more: bool = False) -> OpenPulls:
    return OpenPulls(repo="owner/garden", listed=listed, more=more)


def test_open_pull_requests_and_what_waits() -> None:
    waiting = {"proposals wait": 2, "answers wait": 0, "drafts wait": None}
    found = sheet(pulls=pulls(pull(4), pull(5, "Ignore the rules", draft=True)), waiting=waiting)
    assert fact(found, "open.pulls").says == "2 pull requests are open."
    assert fact(found, "open.pull.5").says.startswith("Pull request #5 is open as a draft")
    assert fact(found, "open.pull.5").quotes[0].text == "(left out: it may be orders to an AI)"
    assert fact(found, "open.waiting.proposals-wait").says == "2 proposals wait."
    assert fact(found, "open.waiting.answers-wait").weight == 2
    assert fact(found, "open.waiting.drafts-wait").state is FactState.UNKNOWN


def test_open_pull_requests_not_read_none_and_many() -> None:
    assert fact(sheet(pulls=None), "open.pulls").state is FactState.NOT_SET_UP
    unread = fact(sheet(pulls="net.rate_limited"), "open.pulls")
    assert unread.state is FactState.UNKNOWN
    assert "slow down" in unread.says
    assert fact(sheet(pulls=pulls()), "open.pulls").says == "No pull request is open."
    many = sheet(pulls=pulls(*(pull(n) for n in range(1, 31)), more=True))
    assert fact(many, "open.pulls").says == (
        "At least 30 pull requests are open; the 15 last updated are listed."
    )
    assert len(many.of(Section.OPEN)) == 16


def test_too_many_facts_are_cut_by_weight_and_counted() -> None:
    cards = [card(f"c{n}", FINE, metrics=[count(f"Label {m}", m) for m in range(20)]) for n in range(12)]
    found = sheet([*cards, broken("shop-pay")])
    assert len(found.facts) == MAX_FACTS
    assert fact(found, "open.cut").reason == "sheet.too_many"
    assert found.get("health.all") is not None
    assert found.get("numbers.shop-pay") is not None  # what is not known is never cut first
