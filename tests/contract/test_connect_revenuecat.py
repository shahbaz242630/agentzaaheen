"""Connecting RevenueCat: secret V2 keys only, a read probe, no write probe, the Revenue card anywhere."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.api import SamplePortfolio
from agentzaaheen.core.api.home_facts import Project, revenue_lines
from agentzaaheen.core.api.live import LivePortfolio, Offer, build_card
from agentzaaheen.core.net import JsonClient, NetPolicy
from agentzaaheen.core.policy.connections import key_problem
from agentzaaheen.core.sdk import (
    KeyReason,
    ProbeAnswer,
    ProbeResult,
    ProbeVerdict,
    RevenueBatch,
    RevenueTotals,
    judge_key,
)
from agentzaaheen.core.store import WorkspaceRow
from agentzaaheen.plugins.connectors.revenuecat import ALLOWED_HOSTS, BASE_URL
from agentzaaheen.plugins.connectors.revenuecat.connect import CONNECTABLE, RECIPE, key_headers
from tests.fixtures import connect_answers as answers
from tests.fixtures import revenuecat_world as world
from tools.dashboard import wiring_now

# Built here from parts, never a real key.
KEY = "sk" + "_" + "z" * 24
DEVELOPER_KEY = "dk" + "_" + "z" * 24
STRIPE_KEY = "sk" + "_live_" + "z" * 24
SPEC = answers.connect_spec("revenuecat")
SETTINGS = {"project": world.PROJECT}
LATER = world.NOW + timedelta(minutes=20)
READ_OK = ProbeAnswer(200, {"object": "overview_metrics", "metrics": world.METRICS, "currency": "USD"})


def refused(status: int, kind: str) -> ProbeAnswer:
    return ProbeAnswer(status, {"type": kind, "message": world.WORDS, "retryable": False})


def probes(read: ProbeAnswer) -> tuple[ProbeResult, ProbeResult, list[httpx.Request]]:
    never = ProbeAnswer(500)
    return answers.through_probe_client(
        "revenuecat", CONNECTABLE, key_headers(SecretStr(KEY)), SETTINGS, read, never
    )


def totals() -> RevenueTotals:
    async def body() -> RevenueTotals:
        async with JsonClient(
            BASE_URL,
            policy=NetPolicy(allowed_hosts=ALLOWED_HOSTS),
            secret_headers=key_headers(SecretStr(KEY)),
            transport=httpx.MockTransport(world.RevenueCatWorld().serve),
        ) as http:
            batch = await CONNECTABLE.reader(http, SETTINGS, world.NOW)
        assert isinstance(batch, RevenueTotals)
        return batch

    return asyncio.run(body())


def test_the_manifest_names_this_connector_and_its_card_for_any_project() -> None:
    assert CONNECTABLE.source == "revenuecat"
    assert SPEC.cards == (RECIPE.card_id,) == ("revenuecat",)
    assert SPEC.applies_to == "any"
    assert (SPEC.reread, SPEC.recheck) == (timedelta(hours=1), timedelta(days=1))
    assert answers.egress_host("revenuecat") == "api.revenuecat.com"
    assert SPEC.probe_routes(SETTINGS) == (f"GET {world.OVERVIEW}",)  # one GET, and no write route at all


def test_only_a_secret_key_has_the_right_shape_and_others_are_told_why() -> None:
    assert key_problem(SPEC, SecretStr(KEY)) is None
    developer = key_problem(SPEC, SecretStr(DEVELOPER_KEY))
    assert developer is not None
    assert "all your RevenueCat projects" in developer
    stripe = key_problem(SPEC, SecretStr(STRIPE_KEY))
    assert stripe is not None
    assert "Stripe key" in stripe
    other = key_problem(SPEC, SecretStr("z" * 30))
    assert other is not None
    assert "not a RevenueCat secret API key" in other
    for said, key in ((developer, DEVELOPER_KEY), (stripe, STRIPE_KEY)):
        assert key not in said


@pytest.mark.parametrize("project", ["ab12cd34", "proj/../x", "proj", "proj ab"])
def test_a_project_id_of_another_shape_is_refused_before_anything_is_sent(project: str) -> None:
    assert SPEC.setting_problem("project", world.PROJECT) is None
    assert SPEC.setting_problem("project", project) is not None


def test_the_connect_screen_says_a_read_only_key_is_needed_and_asks_the_owner() -> None:
    assert (SPEC.write_provable, SPEC.needs_attestation) == (False, True)
    assert SPEC.unverified_reason is not None
    assert "read-only" in SPEC.unverified_reason
    assert any("must be read-only" in step for step in SPEC.guide.steps)
    assert [p for p in SPEC.required_read_permissions if "charts_metrics:overview:read)" in p]
    assert len(SPEC.required_read_permissions) == 1


def test_a_good_key_is_connected_only_on_the_owners_word_and_nothing_is_written() -> None:
    read, write, seen = probes(READ_OK)
    assert (read.verdict, write.verdict) == (ProbeVerdict.PASSED, ProbeVerdict.UNVERIFIED)
    without = judge_key(read, write)
    assert (without.accepted, without.reason) == (False, KeyReason.NOT_ATTESTED)
    given = judge_key(read, write, attested=True)
    assert (given.accepted, given.reason) == (True, KeyReason.ACCEPTED_WRITE_UNVERIFIED)
    (get,) = seen
    assert (get.method, get.url.host, get.url.path) == ("GET", "api.revenuecat.com", world.OVERVIEW)
    assert get.headers["Authorization"] == f"Bearer {KEY}"


@pytest.mark.parametrize(
    ("answer", "code", "reason"),
    [
        (refused(401, "authentication_error"), "authentication_error", KeyReason.READ_REFUSED),
        (refused(403, "authorization_error"), "authorization_error", KeyReason.READ_REFUSED),
        (refused(404, "resource_missing"), "resource_missing", KeyReason.READ_FAILED),
    ],
)
def test_a_key_that_cannot_read_is_refused_even_with_the_owners_word(
    answer: ProbeAnswer, code: str, reason: KeyReason
) -> None:
    read, write, _ = probes(answer)
    assert read.code == code
    verdict = judge_key(read, write, attested=True)
    assert (verdict.accepted, verdict.reason) == (False, reason)
    assert world.WORDS not in verdict.says


def test_the_reader_needs_the_project() -> None:
    with pytest.raises(ValueError, match="needs the project ID"):
        asyncio.run(CONNECTABLE.reader(None, {}, world.NOW))  # type: ignore[arg-type]  # never reached


def test_any_workspace_that_connects_it_gets_its_own_revenue_card() -> None:
    offer = Offer.from_spec("revenuecat", SPEC)
    board = LivePortfolio(
        SamplePortfolio(world.NOW),
        offers=[offer],
        names=lambda: {"corner-shop": "Corner Shop", "bakery": "Bakery"},
        clock=lambda: LATER,
    )
    batch = totals()
    board.show(
        "corner-shop",
        "revenuecat",
        CONNECTABLE.card(batch),
        batch,
        read_at=world.NOW,
        schedule=SPEC.reread,
    )
    shop, bakery = board.project("corner-shop"), board.project("bakery")
    assert shop is not None
    assert bakery is not None
    (card,) = shop.cards
    assert (card.id, card.title, card.source) == ("revenuecat", "Revenue", "RevenueCat (live)")
    assert (card.sample, card.freshness.value) == (False, "fresh")
    (other,) = bakery.cards
    assert not other.connected  # only offered there: no number of another project
    assert wiring_now({}, board) == {"revenuecat": ("revenuecat", ("corner-shop",))}
    workspace = WorkspaceRow(workspace_id=uuid4(), slug="corner-shop", name="Corner Shop")
    said = "\n".join(revenue_lines([Project(shop.project, workspace, shop)]))
    assert "Corner Shop (RevenueCat (live)): MRR EUR 105.00" in said  # the main chat reads it too
    assert "Revenue this month EUR 98.76" in said


def test_an_old_read_shows_every_number_as_unknown() -> None:
    old = build_card(
        RECIPE, totals(), read_at=world.NOW, schedule=SPEC.reread, now=world.NOW + timedelta(hours=5)
    )
    assert {m.value.kind for m in old.metrics} == {"unknown"}


def test_the_card_takes_revenuecats_totals_only() -> None:
    with pytest.raises(TypeError):
        CONNECTABLE.card(RevenueBatch(source="revenuecat", fetched_at=world.NOW))
