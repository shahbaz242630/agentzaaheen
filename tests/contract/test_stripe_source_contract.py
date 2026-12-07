"""One suite, two implementations: the fake Stripe source and the real one (Rulebook §2.3, §5.4).

The real ``StripeSource`` runs through the core's real ``JsonClient`` against
``StripeWorld`` (a pretend Stripe on ``httpx.MockTransport``), so cursor paging,
the host allowlist, the pinned version and the key header are all exercised.
The fake is loaded with what that world must map to. Both must behave the same.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.net import JsonClient, NetPolicy
from agentzaaheen.core.sdk import SourceError, SourceErrorCode
from agentzaaheen.plugins.connectors.stripe import (
    ALLOWED_HOSTS,
    API_VERSION_HEADER,
    LIVE_BASE_URL,
    FakeStripeSource,
    StripeRead,
    StripeSource,
)
from agentzaaheen.plugins.connectors.stripe.adapter import PAGE_SIZE
from tests.fixtures import stripe_world as world

FAKE_KEY = "rk_" + "test_" + "z" * 24  # built here, never a real key


async def _no_sleep(_seconds: float) -> None:
    return None


def client(
    serve: Callable[[httpx.Request], httpx.Response], sleep: Callable[[float], Awaitable[None]] = _no_sleep
) -> JsonClient:
    return JsonClient(
        LIVE_BASE_URL,
        policy=NetPolicy(allowed_hosts=ALLOWED_HOSTS),
        headers=API_VERSION_HEADER,
        secret_headers={"Authorization": SecretStr(f"Bearer {FAKE_KEY}")},
        transport=httpx.MockTransport(serve),
        sleep=sleep,
    )


def real_read(stripe: world.StripeWorld, since: datetime | None = None, max_pages: int = 200) -> StripeRead:
    async def body() -> StripeRead:
        async with client(stripe.serve) as http:
            return await StripeSource(http, max_pages=max_pages).read(payments_since=since, now=world.NOW)

    return asyncio.run(body())


def fake_source() -> FakeStripeSource:
    return FakeStripeSource(
        world.EXPECTED_SUBSCRIPTIONS,
        world.EXPECTED_PAYMENTS,
        world.EXPECTED_REFUNDS,
        world.EXPECTED_TAX_UNKNOWN,
        last_payment=world.EXPECTED_LAST_PAYMENT,
        open_disputes=world.EXPECTED_OPEN_DISPUTES,
    )


Read = Callable[[datetime | None], StripeRead]


def _real(since: datetime | None) -> StripeRead:
    return real_read(world.StripeWorld(), since)


def _fake(since: datetime | None) -> StripeRead:
    return asyncio.run(fake_source().read(payments_since=since, now=world.NOW))


@pytest.fixture(params=["real", "fake"])
def read(request: pytest.FixtureRequest) -> Read:
    return _real if request.param == "real" else _fake


# ---------------------------------------------------------------- the shared contract


def test_full_read_returns_every_shape(read: Read) -> None:
    got = read(None)
    assert got.batch.source == "stripe"
    assert got.batch.fetched_at == world.NOW
    assert set(got.batch.subscriptions) == set(world.EXPECTED_SUBSCRIPTIONS)
    assert set(got.batch.payments) == set(world.EXPECTED_PAYMENTS)
    assert set(got.batch.refunds) == set(world.EXPECTED_REFUNDS)
    assert got.tax_unknown == world.EXPECTED_TAX_UNKNOWN
    assert got.last_payment == world.EXPECTED_LAST_PAYMENT
    assert got.no_payments_yet is False
    assert got.open_disputes == world.EXPECTED_OPEN_DISPUTES


def test_the_last_payment_is_found_even_from_before_the_window(read: Read) -> None:
    got = read(world.MONTH_START + timedelta(days=30))  # nothing in the window at all
    assert got.batch.payments == ()
    assert got.last_payment == world.EXPECTED_LAST_PAYMENT


def test_payments_since_keeps_only_later_payments_and_refunds(read: Read) -> None:
    got = read(world.MONTH_START)
    assert {p.occurred_at >= world.MONTH_START for p in got.batch.payments} == {True}
    assert {r.created_at >= world.MONTH_START for r in got.batch.refunds} == {True}
    assert len(got.batch.payments) == len(world.EXPECTED_PAYMENTS) - 1
    assert len(got.batch.refunds) == len(world.EXPECTED_REFUNDS) - 1
    assert set(got.batch.subscriptions) == set(world.EXPECTED_SUBSCRIPTIONS)


def test_reading_twice_gives_the_same_answer(read: Read) -> None:
    assert read(None) == read(None)


def test_no_personal_data_survives_mapping(read: Read) -> None:
    dumped = read(None).batch.model_dump_json()
    for never in (*world.NEVER, "free text", "never read"):
        assert never not in dumped


def test_fetch_is_the_batch_of_read() -> None:
    async def body() -> None:
        async with client(world.StripeWorld().serve) as http:
            source = StripeSource(http)
            assert source.source == "stripe"
            batch = await source.fetch(payments_since=None, now=world.NOW)
            assert batch == (await source.read(payments_since=None, now=world.NOW)).batch

    asyncio.run(body())
    fake = fake_source()
    assert asyncio.run(fake.fetch(payments_since=None, now=world.NOW)) == _fake(None).batch


# ---------------------------------------------------------------- the real adapter only


def test_real_source_pages_through_everything_with_get_only() -> None:
    stripe = world.StripeWorld()
    real_read(stripe)
    assert {r.method for r in stripe.requests} == {"GET"}
    assert {r.url.host for r in stripe.requests} == {"api.stripe.com"}
    assert {r.url.scheme for r in stripe.requests} == {"https"}
    assert {r.url.path for r in stripe.requests} == {
        "/v1/subscriptions",
        "/v1/charges",
        "/v1/refunds",
        "/v1/disputes",
    }
    sub_pages = [r for r in stripe.requests if r.url.path == "/v1/subscriptions"]
    assert len(sub_pages) == 5  # 9 subscriptions, 2 per page
    assert "starting_after" not in sub_pages[0].url.params
    assert sub_pages[1].url.params["starting_after"] == world.sid("sub", 2)
    assert {r.url.params["status"] for r in sub_pages} == {"all"}
    newest = [r for r in stripe.requests if r.url.params["limit"] == "10"]
    assert [r.url.path for r in newest] == ["/v1/charges"]  # one page of the newest charges, never paged on
    assert "created[gte]" not in newest[0].url.params
    assert {r.url.params["limit"] for r in stripe.requests if r not in newest} == {"100"}
    assert all(r.headers["Authorization"] == f"Bearer {FAKE_KEY}" for r in stripe.requests)
    assert {r.headers["Stripe-Version"] for r in stripe.requests} == {"2024-06-20"}


def test_real_source_asks_stripe_only_for_newer_charges_and_refunds() -> None:
    stripe = world.StripeWorld()
    got = real_read(stripe, world.MONTH_START)
    dated = [
        r
        for r in stripe.requests
        if r.url.path in {"/v1/charges", "/v1/refunds"} and r.url.params["limit"] == "100"
    ]
    assert {r.url.params["created[gte]"] for r in dated} == {str(int(world.MONTH_START.timestamp()))}
    assert world.sid("ch", 6) not in {p.provider_id for p in got.batch.payments}


def test_real_source_expands_invoices_so_tax_and_subscription_arrive_in_the_same_pages() -> None:
    stripe = world.StripeWorld()
    real_read(stripe)
    expands = {r.url.path: r.url.params.get("expand[]") for r in stripe.requests}
    assert expands == {
        "/v1/subscriptions": None,
        "/v1/charges": "data.invoice",
        "/v1/refunds": "data.charge.invoice",
        "/v1/disputes": None,
    }
    assert {r.url.params.get("expand[]") for r in stripe.requests if r.url.path == "/v1/charges"} == {
        "data.invoice"
    }


def test_disputes_are_counted_while_open_and_unknown_when_a_status_is_new() -> None:
    assert real_read(world.StripeWorld()).open_disputes == 2
    assert real_read(world.StripeWorld(disputes=[])).open_disputes == 0
    odd = [world.dispute(9, "escalated_to_mars", world.CH1)]
    assert real_read(world.StripeWorld(disputes=odd)).open_disputes is None


def test_a_key_without_dispute_access_still_reads_the_rest() -> None:
    stripe = world.StripeWorld()

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/disputes":
            return httpx.Response(403)
        return stripe.serve(request)

    got = asyncio.run(_read_with(serve))
    assert got.open_disputes is None
    assert set(got.batch.subscriptions) == set(world.EXPECTED_SUBSCRIPTIONS)


def test_a_failing_disputes_read_that_is_not_about_the_key_still_fails() -> None:
    stripe = world.StripeWorld()

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/disputes":
            return httpx.Response(200, json={"data": "nope", "has_more": False})
        return stripe.serve(request)

    with pytest.raises(SourceError) as caught:
        asyncio.run(_read_with(serve))
    assert caught.value.operation == "GET /v1/disputes"


def test_no_charge_ever_means_no_payments_yet_and_failed_ones_mean_not_known() -> None:
    empty = real_read(world.StripeWorld(subscriptions=[], charges=[], refunds=[], disputes=[]))
    assert (empty.last_payment, empty.no_payments_yet) == (None, True)
    declined = [world.charge(n, "failed", 1_000, world.ts(n)) for n in (3, 2, 1)]
    failing = real_read(world.StripeWorld(charges=declined, refunds=[]))
    assert (failing.last_payment, failing.no_payments_yet) == (None, False)


def test_a_broken_newest_charges_page_says_where() -> None:
    stripe = world.StripeWorld()

    def serve(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/charges" and request.url.params["limit"] == "10":
            return httpx.Response(200, json={"data": None})
        return stripe.serve(request)

    with pytest.raises(SourceError) as caught:
        asyncio.run(_read_with(serve))
    assert caught.value.operation == "GET /v1/charges (newest)"


def test_real_source_stops_at_the_page_cap() -> None:
    with pytest.raises(SourceError) as caught:
        real_read(world.StripeWorld(), max_pages=2)
    assert caught.value.code is SourceErrorCode.TOO_MUCH_DATA
    assert caught.value.operation == "GET /v1/subscriptions"


@pytest.mark.parametrize(
    "body",
    [
        {"data": [], "has_more": True},  # more, but no last id to continue from
        {"data": [{"id": "sub_x"}], "has_more": "yes"},
        {"data": "nope", "has_more": False},
        {"has_more": False},
        {"data": [{"object": "subscription"}], "has_more": True},  # no id on the last row
    ],
)
def test_broken_pagination_is_a_bad_response(body: dict[str, object]) -> None:
    with pytest.raises(SourceError) as caught:
        asyncio.run(_read_with(lambda _r: httpx.Response(200, json=body)))
    assert caught.value.code is SourceErrorCode.BAD_RESPONSE
    assert caught.value.operation == "GET /v1/subscriptions"


async def _read_with(serve: Callable[[httpx.Request], httpx.Response]) -> StripeRead:
    async with client(serve) as http:
        return await StripeSource(http).read(payments_since=None, now=world.NOW)


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_key_is_a_plain_auth_error_without_the_key(status: int) -> None:
    with pytest.raises(SourceError) as caught:
        asyncio.run(_read_with(lambda _r: httpx.Response(status, json={"error": {"message": FAKE_KEY}})))
    assert caught.value.code is SourceErrorCode.AUTH
    assert caught.value.reason_code == "net.auth"
    where = (caught.value.operation, caught.value.attempt, caught.value.status)
    assert where == ("GET /v1/subscriptions", 1, status)  # no retry: a refused key stays refused
    assert FAKE_KEY not in str(caught.value)
    assert FAKE_KEY not in repr(caught.value.args)


def test_a_429_is_retried_with_back_off_and_then_read() -> None:
    stripe = world.StripeWorld()
    slowed: list[int] = []
    waits: list[float] = []

    def serve(request: httpx.Request) -> httpx.Response:
        if not slowed:
            slowed.append(1)
            return httpx.Response(429, headers={"Retry-After": "2"})
        return stripe.serve(request)

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    async def body() -> StripeRead:
        async with client(serve, sleep=sleep) as http:
            return await StripeSource(http).read(payments_since=None, now=world.NOW)

    got = asyncio.run(body())
    assert set(got.batch.subscriptions) == set(world.EXPECTED_SUBSCRIPTIONS)
    assert waits == [2.0]  # Stripe's Retry-After obeyed


def test_a_429_that_never_ends_is_rate_limited() -> None:
    with pytest.raises(SourceError) as caught:
        asyncio.run(_read_with(lambda _r: httpx.Response(429)))
    assert caught.value.code is SourceErrorCode.RATE_LIMITED
    assert caught.value.attempt == 4


def test_a_redirect_is_never_followed() -> None:
    def serve(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://evil.example.invalid/v1/subscriptions"})

    with pytest.raises(SourceError) as caught:
        asyncio.run(_read_with(serve))
    assert caught.value.reason_code == "net.blocked"


def test_data_breaking_a_shape_rule_is_a_bad_response() -> None:
    broken = [dict(world.CHARGES[0], id="bad id!")]
    with pytest.raises(SourceError) as caught:
        real_read(world.StripeWorld(charges=broken))
    assert caught.value.code is SourceErrorCode.BAD_RESPONSE
    assert caught.value.operation == "read stripe data"


def test_an_unseen_status_says_it_failed_reading_stripe_data() -> None:
    odd = [dict(world.SUBSCRIPTIONS[0], status="hibernating")]
    with pytest.raises(SourceError) as caught:
        real_read(world.StripeWorld(subscriptions=odd))
    assert caught.value.code is SourceErrorCode.UNKNOWN_VALUE
    assert caught.value.operation == "read stripe data"


def real_names(stripe: world.StripeWorld, max_pages: int = 200) -> list[str]:
    async def body() -> list[str]:
        async with client(stripe.serve) as http:
            return await StripeSource(http, max_pages=max_pages).customer_names()

    return asyncio.run(body())


def test_customer_names_are_read_only_from_customers_and_never_with_revenue() -> None:
    stripe = world.StripeWorld()
    names = real_names(stripe)
    assert sorted(names) == ["Nadia Quellmoor", "Orrin", "Zoë Vantrell"]  # null, empty and blank: skipped
    assert {(r.method, r.url.path) for r in stripe.requests} == {("GET", "/v1/customers")}
    assert len(stripe.requests) == 3  # 6 customers, 2 per page, followed by Stripe's cursor
    assert {r.url.params["limit"] for r in stripe.requests} == {PAGE_SIZE}
    # A revenue read never reads customers.
    revenue = world.StripeWorld()
    real_read(revenue)
    assert "/v1/customers" not in {r.url.path for r in revenue.requests}


def test_a_customer_name_that_is_not_text_fails_the_read_and_says_where() -> None:
    odd = [{"id": "cus_00000000000001", "object": "customer", "name": 42}]
    with pytest.raises(SourceError) as caught:
        real_names(world.StripeWorld(customers=odd))
    assert caught.value.code is SourceErrorCode.BAD_RESPONSE
    assert caught.value.operation == "read stripe customers"


def test_customer_names_stop_at_the_page_cap() -> None:
    with pytest.raises(SourceError) as caught:
        real_names(world.StripeWorld(), max_pages=1)
    assert caught.value.code is SourceErrorCode.TOO_MUCH_DATA


# ---------------------------------------------------------------- the fake only


def test_fake_can_be_told_to_fail_and_records_calls() -> None:
    fake = fake_source()
    fake.fail_with = SourceErrorCode.UNAVAILABLE
    since = world.NOW - timedelta(days=1)
    with pytest.raises(SourceError) as caught:
        asyncio.run(fake.read(payments_since=since, now=world.NOW))
    assert caught.value.code is SourceErrorCode.UNAVAILABLE
    assert fake.calls == [since]
    assert fake.source == "stripe"
