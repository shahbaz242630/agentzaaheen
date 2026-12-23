"""One suite, two implementations: the fake RevenueCat source and the real one (Rulebook §2.3, §5.4).

The real ``RevenueCatSource`` runs through the core's real ``JsonClient``
against ``RevenueCatWorld`` (a pretend RevenueCat on ``httpx.MockTransport``).
No real RevenueCat account has been read: the shapes are the API reference's.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.net import JsonClient, NetPolicy
from agentzaaheen.core.sdk import MoneyTotal, RevenueTotals, SourceError, SourceErrorCode
from agentzaaheen.plugins.connectors.revenuecat import (
    ALLOWED_HOSTS,
    BASE_URL,
    FakeRevenueCatSource,
    RevenueCatSource,
)
from tests.fixtures import revenuecat_world as world

FAKE_KEY = "sk" + "_" + "z" * 24  # built here, never a real key

Fetch = Callable[[datetime], RevenueTotals]


def read(
    serve: Callable[[httpx.Request], httpx.Response], now: datetime = world.NOW, project: str = world.PROJECT
) -> RevenueTotals:
    async def body() -> RevenueTotals:
        async with JsonClient(
            BASE_URL,
            policy=NetPolicy(allowed_hosts=ALLOWED_HOSTS, base_delay_s=0.0, max_delay_s=0.0),
            secret_headers={"Authorization": SecretStr(f"Bearer {FAKE_KEY}")},
            transport=httpx.MockTransport(serve),
        ) as http:
            return await RevenueCatSource(http, project).fetch(now=now)

    return asyncio.run(body())


def _real_fetch(now: datetime) -> RevenueTotals:
    return read(world.RevenueCatWorld().serve, now)


def fake_source() -> FakeRevenueCatSource:
    known = world.EXPECTED
    return FakeRevenueCatSource(
        mrr=known.mrr,
        active_subscribers=known.active_subscribers,
        trials=known.trials,
        revenue=known.revenue,
        revenue_ex_tax=known.revenue_ex_tax,
    )


def _fake_fetch(now: datetime) -> RevenueTotals:
    return asyncio.run(fake_source().fetch(now=now))


@pytest.fixture(params=["real", "fake"])
def fetch(request: pytest.FixtureRequest) -> Fetch:
    return _real_fetch if request.param == "real" else _fake_fetch


# ---------------------------------------------------------------- the shared contract


def test_a_fetch_returns_every_total(fetch: Fetch) -> None:
    assert fetch(world.NOW) == world.EXPECTED


def test_the_period_is_this_month_in_utc(fetch: Fetch) -> None:
    # 1 November, 02:00 in Dubai is still 31 October in UTC.
    late = datetime(2026, 11, 1, 2, 0, tzinfo=timezone(timedelta(hours=4)))
    totals = fetch(late)
    assert totals.period_start == datetime(2026, 10, 1, tzinfo=UTC)
    assert totals.fetched_at == late


def test_no_vendor_words_survive_mapping(fetch: Fetch) -> None:
    assert world.WORDS not in fetch(world.NOW).model_dump_json()


# ---------------------------------------------------------------- the real adapter only


def test_the_real_source_sends_three_gets_to_the_one_project_only() -> None:
    pretend = world.RevenueCatWorld()
    read(pretend.serve)
    assert [(r.method, r.url.host, r.url.path) for r in pretend.requests] == [
        ("GET", "api.revenuecat.com", world.REVENUE),
        ("GET", "api.revenuecat.com", world.REVENUE),
        ("GET", "api.revenuecat.com", world.OVERVIEW),
    ]
    gross, net, overview = (dict(r.url.params) for r in pretend.requests)
    dates = {"start_date": "2026-10-01", "end_date": "2026-10-18"}
    assert gross == {**dates, "revenue_type": "revenue"}
    assert net == {**dates, "revenue_type": "revenue_net_of_taxes"}
    assert overview == {"currency": "EUR"}  # the project's own currency, so the card does not mix two
    assert all(r.headers["Authorization"] == f"Bearer {FAKE_KEY}" for r in pretend.requests)


def test_a_currency_the_overview_does_not_offer_is_not_asked_for() -> None:
    pretend = world.RevenueCatWorld(currency="AED")
    totals = read(pretend.serve)
    assert dict(pretend.requests[-1].url.params) == {}
    assert totals.revenue == MoneyTotal(minor=9_876, currency="AED")
    assert totals.mrr == MoneyTotal(minor=10_500, currency="USD")  # as RevenueCat said, never relabelled


def test_a_total_revenuecat_does_not_give_is_not_known_and_never_zero() -> None:
    totals = read(world.RevenueCatWorld(metrics=[]).serve)
    assert (totals.mrr, totals.active_subscribers, totals.trials) == (None, None, None)
    assert totals.revenue == world.EXPECTED.revenue


def test_a_real_zero_stays_a_zero() -> None:
    metrics = [world.metric("mrr", "MRR", 0), world.metric("active_trials", "Active Trials", 0)]
    totals = read(
        world.RevenueCatWorld(metrics=metrics, amounts={"revenue": 0, "revenue_net_of_taxes": 0}).serve
    )
    assert (totals.mrr, totals.trials) == (MoneyTotal(minor=0, currency="EUR"), 0)
    assert totals.active_subscribers is None  # left out, so not known
    assert totals.revenue == MoneyTotal(minor=0, currency="EUR")


@pytest.mark.parametrize(
    ("pretend", "where"),
    [
        (world.RevenueCatWorld(metrics="nope"), "read revenuecat overview"),
        (world.RevenueCatWorld(overview_currency="eur"), "read revenuecat overview"),
        (
            world.RevenueCatWorld(metrics=[world.metric("active_trials", "Active Trials", 1.5)]),
            "read revenuecat overview",
        ),
        (world.RevenueCatWorld(revenue_changes={"start_date": "2026-09-01"}), "read revenuecat revenue"),
        (world.RevenueCatWorld(revenue_changes={"revenue_type": "proceeds"}), "read revenuecat revenue"),
        (world.RevenueCatWorld(revenue_changes={"object": "list"}), "read revenuecat revenue"),
    ],
)
def test_an_unusable_answer_is_a_bad_response(pretend: world.RevenueCatWorld, where: str) -> None:
    with pytest.raises(SourceError) as caught:
        read(pretend.serve)
    assert caught.value.code is SourceErrorCode.BAD_RESPONSE
    assert caught.value.operation == where
    assert world.WORDS not in str(caught.value)


@pytest.mark.parametrize(
    ("status", "kind", "code"),
    [(401, "authentication_error", "net.auth"), (403, "authorization_error", "net.auth")],
)
def test_a_refused_key_surfaces_as_auth(status: int, kind: str, code: str) -> None:
    with pytest.raises(SourceError) as caught:
        read(lambda _r: world.error(kind, status))
    assert caught.value.code is SourceErrorCode.AUTH
    assert caught.value.reason_code == code
    assert caught.value.operation == f"GET {world.REVENUE}"
    assert FAKE_KEY not in str(caught.value)


def test_being_told_to_slow_down_is_waited_out() -> None:
    pretend = world.RevenueCatWorld()
    slow = [httpx.Response(429, headers={"Retry-After": "0"}, json={"type": "rate_limit_error"})]

    def serve(request: httpx.Request) -> httpx.Response:
        return slow.pop() if slow else pretend.serve(request)

    assert read(serve) == world.EXPECTED


@pytest.mark.parametrize("project", ["../other", "a/b/c", ""])
def test_a_project_id_can_never_climb_out_of_its_place(project: str) -> None:
    with pytest.raises(ValueError, match="cannot be placed"):
        read(world.RevenueCatWorld().serve, project=project)


# ---------------------------------------------------------------- the fake only


def test_the_fake_can_be_told_to_fail_and_records_calls() -> None:
    fake = fake_source()
    fake.fail_with = SourceErrorCode.UNAVAILABLE
    with pytest.raises(SourceError) as caught:
        asyncio.run(fake.fetch(now=world.NOW))
    assert caught.value.code is SourceErrorCode.UNAVAILABLE
    assert fake.calls == [world.NOW]
    assert fake.source == "revenuecat"
