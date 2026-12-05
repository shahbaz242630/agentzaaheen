"""Connecting Stripe (F21): restricted keys only, sk_ refused in plain words, both probes judged, the card."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.api.live import build_card
from agentzaaheen.core.net import JsonClient, NetPolicy, ProbeClient
from agentzaaheen.core.policy.connections import ConnectPlan, key_problem, recheck_probe
from agentzaaheen.core.sdk import (
    KeyReason,
    ProbeAnswer,
    ProbeHttp,
    ProbeResult,
    ProbeVerdict,
    RevenueBatch,
    RevenueRead,
    judge_key,
)
from agentzaaheen.plugins.connectors.stripe import ALLOWED_HOSTS, LIVE_BASE_URL
from agentzaaheen.plugins.connectors.stripe.connect import (
    CONNECTABLE,
    HEADERS,
    RECIPE,
    WRITE_PATHS,
    key_headers,
)
from tests.fixtures import connect_answers as answers
from tests.fixtures import stripe_world as world
from tools import dashboard_stripe

# Built here from parts, never a real key.
KEY = "rk_" + "live_" + "x" * 24
TEST_KEY = "rk_" + "test_" + "x" * 24
SECRET_KEY = "sk_" + "live_" + "x" * 24
PUBLISHABLE_KEY = "pk_" + "live_" + "x" * 24
SPEC = answers.connect_spec("stripe")
LATER = world.NOW + timedelta(minutes=20)


def probes(read: ProbeAnswer, write: ProbeAnswer) -> tuple[ProbeResult, ProbeResult, list[httpx.Request]]:
    return answers.through_probe_client("stripe", CONNECTABLE, key_headers(SecretStr(KEY)), {}, read, write)


def test_the_manifest_names_this_connector_and_its_card() -> None:
    assert CONNECTABLE.source == "stripe"
    assert SPEC.cards == (RECIPE.card_id,) == ("stripe",)
    assert SPEC.reread == timedelta(hours=1)
    assert SPEC.expiry is not None
    assert (SPEC.expiry.kind, SPEC.expiry.days) == ("default", 90)
    assert SPEC.settings == ()
    assert SPEC.write_provable
    assert not SPEC.keyless
    assert answers.egress_host("stripe") == "api.stripe.com"


def test_only_a_restricted_key_has_the_right_shape() -> None:
    assert SPEC.key_matches(KEY)
    assert SPEC.key_matches(TEST_KEY)
    assert not SPEC.key_matches(SECRET_KEY)  # full power over the account
    assert not SPEC.key_matches(PUBLISHABLE_KEY)
    assert not SPEC.key_matches("rk_" + "live_" + "x" * 8)  # too short to be one
    assert not SPEC.key_matches(KEY + " ")


def test_a_secret_key_is_refused_in_plain_words_before_anything_is_sent() -> None:
    said = key_problem(SPEC, SecretStr(SECRET_KEY))
    assert said is not None
    assert "secret key" in said
    assert "restricted key" in said
    assert "Read permissions only" in said
    assert SECRET_KEY not in said  # never quotes the key
    publishable = key_problem(SPEC, SecretStr(PUBLISHABLE_KEY))
    assert publishable is not None
    assert "publishable key" in publishable
    assert key_problem(SPEC, SecretStr(KEY)) is None
    other = key_problem(SPEC, SecretStr("x" * 30))
    assert other is not None
    assert "not a Stripe restricted key" in other


def test_the_guide_asks_for_read_permissions_only() -> None:
    assert all(permission.endswith(": Read") for permission in SPEC.required_read_permissions)
    assert any("restricted key" in step.lower() for step in SPEC.guide.steps)
    assert SPEC.guide.deep_link is not None
    assert SPEC.guide.deep_link.startswith("https://dashboard.stripe.com/")


def test_the_manifest_lists_every_write_route_the_connector_tries() -> None:
    assert SPEC.write_routes == tuple(f"POST {path}" for path in WRITE_PATHS)
    assert len(WRITE_PATHS) == 16
    # Refunds (body checked first) and creates an empty body could perform are never probed.
    for never in ("/v1/refunds", "/v1/customers", "/v1/setup_intents", "/v1/checkout/sessions"):
        assert never not in WRITE_PATHS
    assert SPEC.probe_routes({})[0] == "GET /v1/subscriptions"
    assert any("no Write permission anywhere" in step for step in SPEC.guide.steps)
    assert (SPEC.attest, SPEC.needs_attestation, SPEC.write_provable) == ("required", True, True)


def test_a_key_with_no_write_anywhere_is_refused_on_every_route_and_accepted_on_the_owners_word() -> None:
    read, write, seen = probes(answers.STRIPE_READ_OK, answers.STRIPE_WRITE_REFUSED)
    assert read.verdict is ProbeVerdict.PASSED
    assert write.verdict is ProbeVerdict.REFUSED_AS_EXPECTED
    assert (write.status, write.code) == (403, None)
    without = judge_key(read, write, attest_rest=True)
    assert (without.accepted, without.reason) == (False, KeyReason.NOT_ATTESTED)
    verdict = judge_key(read, write, attested=True, attest_rest=True)
    assert (verdict.accepted, verdict.reason) == (True, KeyReason.ACCEPTED_PROVEN_AND_ATTESTED)
    assert "refused on every change we could test" in verdict.says
    get, *posts = seen
    assert (get.method, get.url.host, get.url.path, get.url.params["limit"]) == (
        "GET",
        "api.stripe.com",
        "/v1/subscriptions",
        "1",
    )
    assert [(p.method, p.url.path) for p in posts] == [("POST", path) for path in WRITE_PATHS]  # in order
    assert all((p.content, p.url.query) == (b"{}", b"") for p in posts)  # an empty body: nothing can act
    assert all(p.url.host == "api.stripe.com" for p in seen)  # inside the manifest's egress host
    assert all(p.headers["Authorization"] == f"Bearer {KEY}" for p in seen)


def _per_route(writable: dict[str, ProbeAnswer]) -> tuple[ProbeResult, list[httpx.Request]]:
    """The write probe through the core's checks and its real probe client; ``writable`` answers by route."""
    seen: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "GET":
            answer = answers.STRIPE_READ_OK
        else:
            answer = writable.get(request.url.path, answers.STRIPE_WRITE_REFUSED)
        return httpx.Response(answer.status, json=dict(answer.body))

    plan = ConnectPlan("stripe", SPEC, CONNECTABLE, "api.stripe.com", key_headers)

    @asynccontextmanager
    async def opener(given: ConnectPlan, key: SecretStr, routes: tuple[str, ...]) -> AsyncIterator[ProbeHttp]:
        async with ProbeClient(
            given.host,
            routes=routes,
            secret_headers=given.key_headers(key),
            transport=httpx.MockTransport(serve),
        ) as http:
            yield http

    return asyncio.run(recheck_probe(plan, {}, SecretStr(KEY), opener)), seen


def test_a_key_refused_on_all_but_one_route_is_refused_and_probing_stops_there() -> None:
    result, seen = _per_route({"/v1/charges": answers.STRIPE_WRITE_VALIDATED})
    assert (result.verdict, result.status, result.code) == (
        ProbeVerdict.KEY_CAN_WRITE,
        400,
        "parameter_missing",
    )
    assert [r.url.path for r in seen] == [
        "/v1/products",
        "/v1/payment_intents",
        "/v1/charges",
    ]  # stops at the first


@pytest.mark.parametrize("path", ["/v1/products", "/v1/webhook_endpoints", "/v1/topups"])
def test_the_daily_recheck_catches_any_one_route_turning_writable(path: str) -> None:
    fine, every = _per_route({})
    assert fine.verdict is ProbeVerdict.REFUSED_AS_EXPECTED
    assert [r.url.path for r in every] == list(WRITE_PATHS)  # the recheck runs all of them
    later, _ = _per_route({path: answers.STRIPE_WRITE_VALIDATED})
    assert later.verdict is ProbeVerdict.KEY_CAN_WRITE
    created, _ = _per_route({path: answers.STRIPE_WRITE_CREATED})
    assert (created.verdict, created.status) == (ProbeVerdict.KEY_CAN_WRITE, 200)


def test_a_key_that_may_write_is_refused_by_the_missing_name_complaint() -> None:
    read, write, _ = probes(answers.STRIPE_READ_OK, answers.STRIPE_WRITE_VALIDATED)
    assert (write.verdict, write.code) == (ProbeVerdict.KEY_CAN_WRITE, "parameter_missing")
    verdict = judge_key(read, write)
    assert (verdict.accepted, verdict.reason, verdict.alarm) == (False, KeyReason.KEY_CAN_WRITE, False)


def test_a_write_that_went_through_rings_the_alarm() -> None:
    read, write, _ = probes(answers.STRIPE_READ_OK, answers.STRIPE_WRITE_CREATED)
    verdict = judge_key(read, write)
    assert (verdict.reason, verdict.alarm) == (KeyReason.WRITE_WENT_THROUGH, True)


def test_an_answer_that_proves_nothing_is_refused() -> None:
    read, write, _ = probes(answers.STRIPE_READ_OK, answers.STRIPE_WRITE_NOT_FOUND)
    assert judge_key(read, write).reason is KeyReason.WRITE_UNEXPECTED


def test_a_wrong_key_is_refused_at_the_read() -> None:
    read, write, _ = probes(answers.STRIPE_READ_BAD_KEY, answers.STRIPE_WRITE_REFUSED)
    assert (read.status, read.code) == (401, "api_key_invalid")
    verdict = judge_key(read, write)
    assert (verdict.accepted, verdict.reason) == (False, KeyReason.READ_REFUSED)


def _read(stripe: world.StripeWorld) -> RevenueRead:
    async def body() -> RevenueRead:
        async with JsonClient(
            LIVE_BASE_URL,
            policy=NetPolicy(allowed_hosts=ALLOWED_HOSTS),
            headers=HEADERS,
            secret_headers=key_headers(SecretStr(KEY)),
            transport=httpx.MockTransport(stripe.serve),
        ) as http:
            batch = await CONNECTABLE.reader(http, {}, world.NOW)
        assert isinstance(batch, RevenueRead)
        return batch

    return asyncio.run(body())


@pytest.mark.parametrize(
    "stripe", [world.StripeWorld(), world.bookings_world()], ids=["subscriptions", "sessions"]
)
def test_the_connected_card_is_the_same_card_the_flag_shows(stripe: world.StripeWorld) -> None:
    batch = _read(stripe)
    assert {r.method for r in stripe.requests} == {"GET"}
    assert all(r.headers["Authorization"] == f"Bearer {KEY}" for r in stripe.requests)
    assert all(r.headers["Stripe-Version"] == HEADERS["Stripe-Version"] for r in stripe.requests)
    live = build_card(CONNECTABLE.card(batch), batch, read_at=world.NOW, schedule=SPEC.reread, now=LATER)
    flag = dashboard_stripe.stripe_card(batch, world.NOW, lambda: LATER)()
    assert live == flag
    assert (live.id, live.title, live.source) == ("stripe", "Revenue", "Stripe (live)")


def test_an_old_read_shows_every_number_as_unknown() -> None:
    batch = _read(world.StripeWorld())
    old = build_card(
        RECIPE, batch, read_at=world.NOW, schedule=SPEC.reread, now=world.NOW + timedelta(hours=5)
    )
    assert all(metric.value.kind == "unknown" for metric in old.metrics)


def test_the_card_takes_a_stripe_read_only() -> None:
    plain = RevenueBatch(source="stripe", fetched_at=world.NOW)
    with pytest.raises(TypeError):
        CONNECTABLE.card(plain)
