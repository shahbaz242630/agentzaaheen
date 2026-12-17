"""LivePortfolio: real cards added or swapped in, "Not connected" where nothing is, an exact live flag."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pytest

from agentzaaheen.core.api import SamplePortfolio
from agentzaaheen.core.api.live import (
    LIVE_SUMMARY,
    NO_DATA,
    LivePortfolio,
    Offer,
    build_card,
    health_of,
    heartbeat_card,
    month_start,
)
from agentzaaheen.core.api.views import (
    Card,
    Count,
    Entry,
    Health,
    Metric,
    Money,
    NotKnown,
    ProjectSummary,
    Tone,
)
from agentzaaheen.core.metrics import Freshness
from agentzaaheen.core.sdk import (
    BackendHealth,
    BuildState,
    CardRecipe,
    CheckStatus,
    HeartbeatCheck,
    HeartbeatReport,
    ProjectState,
    RepoHealth,
    RevenueBatch,
    SiteRule,
    StatusAnswer,
    UptimeReport,
    check_site,
)

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
STRIPE = Offer("stripe", "Stripe", "revenue", "any")
GITHUB = Offer("github", "GitHub", "github", ("eva",))
RECIPE = CardRecipe(card_id="revenue", title="Revenue", source_label="Stripe (live)", currency="GBP")
CLIENTS = CardRecipe(card_id="clients", title="Clients", source_label="Stripe (live)", kind="clients")


class Clock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class Empty:
    """A base with no projects at all (a customer's server before anything is shown)."""

    def projects(self) -> tuple[ProjectSummary, ...]:
        return ()

    def project(self, project_id: str) -> None:
        return None

    def models(self):  # type: ignore[no-untyped-def]
        return SamplePortfolio(NOW).models()


def _batch(at: datetime = NOW) -> RevenueBatch:
    return RevenueBatch(source="stripe", fetched_at=at)


def _real(card_id: str = "revenue", *, fresh: bool = True) -> Card:
    value = Count(value=5) if fresh else NotKnown(reason="freshness.stale")
    return Card(
        id=card_id,
        title="Revenue",
        source="Stripe",
        freshness=Freshness.FRESH if fresh else Freshness.STALE,
        last_success_at=NOW,
        sample=False,
        metrics=(Metric(label="Active subscribers", value=value),),
    )


def _names() -> dict[str, str]:
    return {"acme": "Acme"}


# --- adding, replacing, not connected ------------------------------------------------------------


def test_a_new_project_with_nothing_connected_shows_not_connected_and_is_not_live() -> None:
    portfolio = LivePortfolio(Empty(), offers=[STRIPE, GITHUB], names=_names)
    detail = portfolio.project("acme")
    assert detail is not None
    assert [card.id for card in detail.cards] == ["revenue"]  # GitHub applies only to eva
    card = detail.cards[0]
    assert card.freshness is Freshness.NEVER
    assert card.sample is False
    assert card.metrics == ()
    assert card.entries[0].text.startswith("Not connected: Connect Stripe")
    assert detail.project.summary == NO_DATA
    assert detail.project.health is Health.UNKNOWN
    assert detail.project.live is False
    assert detail.project.sample is False


def test_adds_a_card_the_base_has_none_for_and_the_project_turns_live() -> None:
    clock = Clock()
    portfolio = LivePortfolio(Empty(), offers=[STRIPE], names=_names, clock=clock)
    portfolio.show("acme", "stripe", RECIPE, _batch(), read_at=NOW, schedule=HOUR)
    detail = portfolio.project("acme")
    assert detail is not None
    (card,) = detail.cards  # the real card took the place of "Not connected"
    assert (card.id, card.title, card.source, card.sample) == ("revenue", "Revenue", "Stripe (live)", False)
    assert card.freshness is Freshness.FRESH
    assert card.metrics[0].value == Money(minor=0, currency="GBP")  # MRR of zero, labelled by the recipe
    assert detail.project.live is True
    assert detail.project.summary == LIVE_SUMMARY
    assert portfolio.projects()[0].live is True


def test_freshness_is_judged_when_shown_and_an_old_read_is_not_live() -> None:
    clock = Clock()
    portfolio = LivePortfolio(Empty(), offers=[STRIPE], names=_names, clock=clock)
    portfolio.show("acme", "stripe", RECIPE, _batch(), read_at=NOW, schedule=HOUR)
    clock.now = NOW + timedelta(hours=5)
    detail = portfolio.project("acme")
    assert detail is not None
    assert detail.cards[0].freshness is not Freshness.FRESH
    assert all(isinstance(m.value, NotKnown) for m in detail.cards[0].metrics)
    assert detail.project.live is False


def test_replaces_a_base_card_and_hides_sample_cards_unless_demo() -> None:
    base = SamplePortfolio(NOW)
    real = LivePortfolio(base, clock=Clock())
    real.put("zaaheen", "paddle", lambda: _real("paddle"))
    detail = real.project("zaaheen")
    assert detail is not None
    assert [card.id for card in detail.cards] == ["paddle"]  # the sample cards are left out
    assert detail.project.sample is False
    assert detail.project.live is True
    assert detail.project.summary == LIVE_SUMMARY  # the sample's words are not kept

    demo = LivePortfolio(base, demo=True, clock=Clock())
    demo.put("zaaheen", "paddle", lambda: _real("paddle"))
    shown = demo.project("zaaheen")
    assert shown is not None
    sample_ids = [card.id for card in base.project("zaaheen").cards]  # type: ignore[union-attr]
    assert [card.id for card in shown.cards] == sample_ids  # same order, the real one in place
    assert shown.project.sample is True
    assert shown.project.live is True


def test_demo_keeps_a_sample_card_where_a_service_is_not_connected() -> None:
    offer = Offer("paddle", "Paddle", "paddle", "any")
    demo = LivePortfolio(SamplePortfolio(NOW), offers=[offer], demo=True).project("zaaheen")
    assert demo is not None
    paddle = [card for card in demo.cards if card.id == "paddle"]
    assert len(paddle) == 1
    assert paddle[0].sample is True
    plain = LivePortfolio(SamplePortfolio(NOW), offers=[offer]).project("zaaheen")
    assert plain is not None
    assert [card.id for card in plain.cards] == ["paddle"]
    assert plain.cards[0].entries[0].text.startswith("Not connected")


def test_hide_brings_back_not_connected() -> None:
    portfolio = LivePortfolio(Empty(), offers=[STRIPE], names=_names, clock=Clock())
    portfolio.show("acme", "stripe", RECIPE, _batch(), read_at=NOW, schedule=HOUR)
    portfolio.hide("acme", "stripe")
    detail = portfolio.project("acme")
    assert detail is not None
    assert detail.cards[0].entries[0].text.startswith("Not connected")
    assert not detail.project.live


def test_a_connector_moving_to_another_card_leaves_no_old_card_behind() -> None:
    portfolio = LivePortfolio(Empty(), names=_names, clock=Clock())
    portfolio.show("acme", "stripe", RECIPE, _batch(), read_at=NOW, schedule=HOUR)
    other = RECIPE.model_copy(update={"card_id": "money"})
    portfolio.show("acme", "stripe", other, _batch(), read_at=NOW, schedule=HOUR)
    detail = portfolio.project("acme")
    assert detail is not None
    assert [card.id for card in detail.cards] == ["money"]


def test_a_failed_first_read_says_why_and_a_later_failure_keeps_the_last_good_read() -> None:
    portfolio = LivePortfolio(Empty(), offers=[STRIPE], names=_names, clock=Clock())
    portfolio.fail("acme", "stripe", "source.auth")
    detail = portfolio.project("acme")
    assert detail is not None
    (card,) = detail.cards
    assert card.id == "revenue"
    assert card.freshness is Freshness.NEVER
    assert not card.entries[0].text.startswith("Not connected")
    portfolio.show("acme", "stripe", RECIPE, _batch(), read_at=NOW, schedule=HOUR)
    portfolio.fail("acme", "stripe", "source.unavailable")
    kept = portfolio.project("acme")
    assert kept is not None
    assert kept.cards[0].freshness is Freshness.FRESH
    assert kept.project.live is True


def test_one_read_can_fill_two_cards_on_any_project_and_they_come_and_go_together() -> None:
    clock = Clock()
    portfolio = LivePortfolio(
        Empty(), offers=[STRIPE], names=lambda: {"acme": "Acme", "beta": "Beta"}, clock=clock
    )
    portfolio.show("beta", "stripe", (RECIPE, CLIENTS), _batch(), read_at=NOW, schedule=HOUR)
    detail = portfolio.project("beta")
    assert detail is not None
    revenue, clients = detail.cards
    assert (clients.id, clients.title, clients.source, clients.sample) == (
        "clients",
        "Clients",
        "Stripe (live)",
        False,
    )
    assert revenue.last_success_at == clients.last_success_at == NOW  # the same read, the same age
    assert [m.label for m in clients.metrics] == [
        "Paying customers",
        "Ever subscribed",
        "New this week",
        "Cancelled",
    ]
    # No subscriptions in the read: the counts are unknown, never 0.
    assert all(m.value == NotKnown(reason="clients.no_subscriptions") for m in clients.metrics)
    acme = portfolio.project("acme")
    assert acme is not None
    assert [card.id for card in acme.cards] == ["revenue"]  # only "Not connected" where nothing is
    assert acme.cards[0].entries[0].text.startswith("Not connected")

    portfolio.fail("beta", "stripe", "source.unavailable")  # a failed read keeps both cards
    kept = portfolio.project("beta")
    assert kept is not None
    assert [card.id for card in kept.cards] == ["revenue", "clients"]

    portfolio.show("beta", "stripe", RECIPE, _batch(), read_at=NOW, schedule=HOUR)  # one card now
    one = portfolio.project("beta")
    assert one is not None
    assert [card.id for card in one.cards] == ["revenue"]

    portfolio.show("beta", "stripe", [RECIPE, CLIENTS], _batch(), read_at=NOW, schedule=HOUR)
    portfolio.hide("beta", "stripe")
    hidden = portfolio.project("beta")
    assert hidden is not None
    assert [card.id for card in hidden.cards] == ["revenue"]
    assert hidden.cards[0].entries[0].text.startswith("Not connected")


def test_a_connected_clients_card_replaces_a_base_clients_card_and_never_doubles_it() -> None:
    base = LivePortfolio(Empty(), names=_names, clock=Clock())  # as if an env key had set both cards
    base.put("acme", "revenue", lambda: _real("revenue"))
    base.put("acme", "clients", lambda: _real("clients"))
    portfolio = LivePortfolio(base, offers=[STRIPE], clock=Clock())
    portfolio.show("acme", "stripe", (RECIPE, CLIENTS), _batch(), read_at=NOW, schedule=HOUR)
    detail = portfolio.project("acme")
    assert detail is not None
    assert [card.id for card in detail.cards] == ["revenue", "clients"]
    assert {card.source for card in detail.cards} == {"Stripe (live)"}  # both from the connection


def test_a_clients_card_is_counted_from_a_revenue_batch_only() -> None:
    report = HeartbeatReport(fetched_at=NOW, checks=())
    with pytest.raises(TypeError, match="revenue batch only"):
        build_card(CLIENTS, report, read_at=NOW, schedule=HOUR, now=NOW)


def test_unknown_projects_stay_unknown() -> None:
    portfolio = LivePortfolio(Empty(), offers=[STRIPE], names=_names)
    assert portfolio.project("nobody") is None
    assert [p.id for p in portfolio.projects()] == ["acme"]


def test_swap_replaces_every_direct_card_and_keeps_connector_cards() -> None:
    portfolio = LivePortfolio(Empty(), names=_names, clock=Clock())
    portfolio.show("acme", "stripe", RECIPE, _batch(), read_at=NOW, schedule=HOUR)
    portfolio.swap({("acme", "a"): lambda: _real("a")})
    portfolio.swap({("acme", "b"): lambda: _real("b")})
    detail = portfolio.project("acme")
    assert detail is not None
    assert sorted(card.id for card in detail.cards) == ["b", "revenue"]


def test_a_maker_that_returns_another_card_is_refused() -> None:
    portfolio = LivePortfolio(Empty(), names=_names)
    portfolio.put("acme", "a", lambda: _real("b"))
    with pytest.raises(ValueError, match="returned 'b'"):
        portfolio.project("acme")


def test_offers_can_be_replaced() -> None:
    portfolio = LivePortfolio(Empty(), names=_names)
    portfolio.set_offers([STRIPE])
    detail = portfolio.project("acme")
    assert detail is not None
    assert len(detail.cards) == 1
    portfolio.set_offers([])
    after = portfolio.project("acme")
    assert after is not None
    assert after.cards == ()


def test_offer_from_a_connect_block() -> None:
    class Spec:
        display_name = "Stripe"
        cards = ("revenue", "payments")
        applies_to = ("zaaheen",)

    offer = Offer.from_spec("stripe", Spec())  # type: ignore[arg-type]
    assert offer == Offer("stripe", "Stripe", "revenue", ("zaaheen",))
    assert offer.applies("zaaheen")
    assert not offer.applies("eva")


def test_models_come_from_the_base() -> None:
    assert LivePortfolio(SamplePortfolio(NOW)).models() == SamplePortfolio(NOW).models()


# --- concurrency -----------------------------------------------------------------------------------


def test_a_page_never_sees_half_of_a_swap() -> None:
    portfolio = LivePortfolio(Empty(), names=_names)
    pairs = [{("acme", "a"): lambda: _real("a"), ("acme", "b"): lambda: _real("b")}, {}]
    stop = threading.Event()
    seen: list[tuple[str, ...]] = []
    errors: list[BaseException] = []

    def swapper() -> None:
        i = 0
        while not stop.is_set():
            portfolio.swap(pairs[i % 2])
            i += 1

    def reader() -> None:
        try:
            for _ in range(2000):
                detail = portfolio.project("acme")
                assert detail is not None
                seen.append(tuple(card.id for card in detail.cards))
        except BaseException as exc:  # noqa: BLE001  # carried back to the test thread
            errors.append(exc)

    threads = [threading.Thread(target=swapper), *(threading.Thread(target=reader) for _ in range(3))]
    for thread in threads:
        thread.start()
    for thread in threads[1:]:
        thread.join()
    stop.set()
    threads[0].join()
    assert errors == []
    assert set(seen) <= {("a", "b"), ()}


def test_shows_and_hides_from_many_threads_lose_nothing() -> None:
    portfolio = LivePortfolio(Empty(), names=lambda: {f"p{i}": f"P{i}" for i in range(8)}, clock=Clock())

    def work(i: int) -> None:
        for _ in range(50):
            portfolio.show(f"p{i}", "stripe", RECIPE, _batch(), read_at=NOW, schedule=HOUR)
            portfolio.hide(f"p{i}", "stripe")
        portfolio.show(f"p{i}", "stripe", RECIPE, _batch(), read_at=NOW, schedule=HOUR)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert all(p.live for p in portfolio.projects())
    assert len(portfolio.projects()) == 8


# --- building cards from a recipe -----------------------------------------------------------------


def test_builds_a_code_card_under_the_recipes_name() -> None:
    health = RepoHealth(
        source="github",
        repo="acme/site",
        default_branch="main",
        open_issues=3,
        open_pull_requests=1,
        build=BuildState.NONE,
        fetched_at=NOW,
    )
    recipe = CardRecipe(card_id="code", title="Code", source_label="GitHub (live)")
    card = build_card(recipe, health, read_at=NOW, schedule=HOUR, now=NOW)
    assert (card.id, card.source, card.freshness) == ("code", "GitHub (live)", Freshness.FRESH)
    assert card.metrics[0].value == Count(value=3)


def test_builds_a_backend_card() -> None:
    health = BackendHealth(
        source="supabase",
        project_ref="abcdefghijklmnopqrst",
        state=ProjectState.UNKNOWN,
        services=(),
        fetched_at=NOW,
    )
    recipe = CardRecipe(card_id="backend", title="Backend", source_label="Supabase (live)")
    card = build_card(recipe, health, read_at=NOW, schedule=HOUR, now=NOW + timedelta(hours=5))
    assert card.id == "backend"
    assert card.freshness is not Freshness.FRESH


def test_heartbeat_card_counts_checks() -> None:
    report = HeartbeatReport(
        checks=(
            HeartbeatCheck(slug="a", status=CheckStatus.UP),
            HeartbeatCheck(slug="b", status=CheckStatus.DOWN),
            HeartbeatCheck(slug="c", status=CheckStatus.GRACE),
            HeartbeatCheck(slug="d", status=CheckStatus.UP),
        ),
        fetched_at=NOW,
    )
    card = heartbeat_card(report, schedule=HOUR, now=NOW)
    assert [m.value for m in card.metrics] == [Count(value=2), Count(value=1), Count(value=1)]
    old = heartbeat_card(report, schedule=HOUR, now=NOW + timedelta(days=1))
    assert all(isinstance(m.value, NotKnown) for m in old.metrics)
    recipe = CardRecipe(card_id="pings", title="Pings", source_label="Healthchecks (live)")
    assert build_card(recipe, report, read_at=NOW, schedule=HOUR, now=NOW).id == "pings"


def test_month_start() -> None:
    assert month_start(NOW) == datetime(2026, 12, 1, tzinfo=UTC)


# --- health from the connected cards (11 Dec: no more "Unknown" beside a project that reads fine) -----------


def test_a_fresh_connected_card_with_nothing_wrong_is_all_good() -> None:
    portfolio = LivePortfolio(Empty(), offers=[STRIPE], names=_names, clock=Clock())
    portfolio.show("acme", "stripe", RECIPE, _batch(), read_at=NOW, schedule=HOUR)
    detail = portfolio.project("acme")
    assert detail is not None
    assert detail.project.health is Health.OK
    assert portfolio.projects()[0].health is Health.OK


def test_an_old_read_needs_a_look() -> None:
    clock = Clock()
    portfolio = LivePortfolio(Empty(), offers=[STRIPE], names=_names, clock=clock)
    portfolio.show("acme", "stripe", RECIPE, _batch(), read_at=NOW, schedule=HOUR)
    clock.now = NOW + timedelta(hours=5)
    detail = portfolio.project("acme")
    assert detail is not None
    assert detail.project.health is Health.WARN


def test_the_worst_line_on_a_connected_card_wins() -> None:
    fine = _real()
    warned = fine.model_copy(update={"entries": (Entry(text="A check is late", tone=Tone.WARN),)})
    urgent = fine.model_copy(update={"entries": (Entry(text="Build failing", tone=Tone.ALERT),)})
    assert health_of((fine,)) is Health.OK
    assert health_of((fine, warned)) is Health.WARN
    assert health_of((warned, urgent)) is Health.ALERT


def test_only_not_connected_or_sample_cards_stay_unknown() -> None:
    offered = _real().model_copy(
        update={"connected": False, "entries": (Entry(text="Build failing", tone=Tone.ALERT),)}
    )
    sample = _real().model_copy(update={"sample": True})
    assert health_of(()) is Health.UNKNOWN
    assert health_of((offered, sample)) is Health.UNKNOWN


# V1-REVIEW item 1, for uptime connected on the Customize page: one missed check needs a look, two are urgent.

UPTIME = CardRecipe(card_id="uptime", title="Uptime", source_label="Uptime (live)")
SHOP = "https://shop.example.com"


def _uptime(*, up: bool) -> UptimeReport:
    answer = StatusAnswer(status=200 if up else 503, elapsed_ms=40)
    return UptimeReport(sites=(check_site(SiteRule(url=SHOP), answer, NOW),), fetched_at=NOW)


def test_a_connected_uptime_is_urgent_only_after_two_misses_in_a_row() -> None:
    portfolio = LivePortfolio(SamplePortfolio(NOW), clock=Clock())

    def health_after(*, up: bool) -> Health:
        portfolio.show("acme", "uptime", UPTIME, _uptime(up=up), read_at=NOW, schedule=HOUR)
        detail = portfolio.project("acme")
        assert detail is not None
        return health_of(detail.cards)

    assert health_after(up=False) is Health.WARN  # one miss: needs a look
    assert health_after(up=False) is Health.ALERT  # two in a row: urgent
    assert health_after(up=True) is Health.OK  # it answered: the count starts again
    assert health_after(up=False) is Health.WARN
    portfolio.hide("acme", "uptime")  # stopping the connection forgets its count
    assert health_after(up=False) is Health.WARN


def test_wiring_names_every_workspace_each_connected_service_feeds() -> None:
    portfolio = LivePortfolio(Empty(), offers=[STRIPE], names=_names, clock=Clock())
    portfolio.put("acme", "notes", lambda: _real("notes"))  # set directly: no connector, not wiring
    assert portfolio.wiring() == {}
    portfolio.show("acme", "stripe", (RECIPE, CLIENTS), _batch(), read_at=NOW, schedule=HOUR)
    portfolio.show("shop", "stripe", RECIPE, _batch(), read_at=NOW, schedule=HOUR)
    portfolio.fail("shop", "ledger", "net.timeout")  # no offer: the card it fills names it
    assert portfolio.wiring() == {"stripe": ("revenue", ("acme", "shop")), "ledger": ("ledger", ("shop",))}
    portfolio.hide("acme", "stripe")
    assert portfolio.wiring()["stripe"] == ("revenue", ("shop",))
