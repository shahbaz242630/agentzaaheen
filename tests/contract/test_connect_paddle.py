"""Connecting Paddle (F21): live keys only, a read probe, no write probe, the Revenue and Clients cards."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.api.live import build_card
from agentzaaheen.core.net import JsonClient, NetPolicy
from agentzaaheen.core.sdk import (
    KeyReason,
    ProbeAnswer,
    ProbeResult,
    ProbeVerdict,
    RevenueBatch,
    WriteRefusal,
    card_recipes,
    judge_key,
    judge_write,
)
from agentzaaheen.plugins.connectors.paddle import ALLOWED_HOSTS, LIVE_BASE_URL
from agentzaaheen.plugins.connectors.paddle.connect import (
    CLIENTS_RECIPE,
    CONNECTABLE,
    HEADERS,
    RECIPE,
    key_headers,
)
from tests.fixtures import connect_answers as answers
from tests.fixtures import paddle_world as world

# Built here from parts, never a real key.
LIVE_KEY = "pdl_" + "live_" + "apikey_" + "0" * 26 + "_" + "z" * 26
SPEC = answers.connect_spec("paddle")


def probes(read: ProbeAnswer, write: ProbeAnswer) -> tuple[ProbeResult, ProbeResult, list[httpx.Request]]:
    return answers.through_probe_client(
        "paddle", CONNECTABLE, key_headers(SecretStr(LIVE_KEY)), {}, read, write
    )


def test_the_manifest_names_this_connector_and_its_cards() -> None:
    assert CONNECTABLE.source == "paddle"
    assert SPEC.cards == (RECIPE.card_id, CLIENTS_RECIPE.card_id)
    assert SPEC.reread == timedelta(hours=1)
    assert SPEC.recheck == timedelta(days=1)
    assert SPEC.expiry_kind == "ask"
    assert SPEC.applies_to == "any"


def test_only_a_live_key_has_the_right_shape() -> None:
    assert SPEC.key_matches(LIVE_KEY)
    assert not SPEC.key_matches(LIVE_KEY.replace("live", "sdbx"))  # sandbox: probes go to the live host
    assert not SPEC.key_matches("a" * 50)  # an old key with no prefix and no permissions
    assert not SPEC.key_matches("sk_" + "live_" + "z" * 24)
    assert not SPEC.key_matches(LIVE_KEY + "\n")
    assert not SPEC.key_matches(LIVE_KEY[:-10])


def test_a_key_made_today_with_its_short_tail_has_the_right_shape() -> None:
    # Paddle's keys now end in a short _-separated tail (26 + 22 + 3 characters after the prefix).
    today = "pdl_" + "live_" + "apikey_" + "0" * 26 + "_" + "z" * 22 + "_" + "Q" * 3
    assert SPEC.key_matches(today)
    assert not SPEC.key_matches(today + "_" + "Q" * 3)  # one tail only
    assert not SPEC.key_matches(today[:-4] + "_")  # an empty tail
    assert not SPEC.key_matches(today.replace("live", "sdbx"))


def test_paddle_declares_it_has_no_harmless_write_probe_and_why() -> None:
    assert not SPEC.write_provable
    assert SPEC.unverified_reason == "Paddle checks a request's content before its permissions"
    assert SPEC.probe_routes({}) == ("GET /subscriptions",)


def test_the_read_runs_and_no_write_is_ever_sent() -> None:
    read, write, seen = probes(answers.PADDLE_READ_OK, answers.PADDLE_WRITE_ANY_KEY)
    assert read.verdict is ProbeVerdict.PASSED
    assert write.verdict is ProbeVerdict.UNVERIFIED
    (get,) = seen  # the client knows only the read route; the connector does not even try a write
    assert (get.method, get.url.host, get.url.path) == ("GET", "api.paddle.com", "/subscriptions")
    assert get.url.params["per_page"] == "1"
    assert get.headers["Authorization"] == f"Bearer {LIVE_KEY}"


def test_a_key_that_reads_is_connected_only_on_the_owners_word() -> None:
    read, write, _ = probes(answers.PADDLE_READ_OK, answers.PADDLE_WRITE_ANY_KEY)
    attested = judge_key(read, write, attested=True)
    assert (attested.accepted, attested.reason, attested.alarm) == (
        True,
        KeyReason.ACCEPTED_WRITE_UNVERIFIED,
        False,
    )
    assert attested.write_unverified
    bare = judge_key(read, write)
    assert (bare.accepted, bare.reason) == (False, KeyReason.NOT_ATTESTED)


def test_why_a_write_probe_cannot_work_for_paddle() -> None:
    # Paddle checks the body first: a read-only key and a key that can write both get 400, so a write
    # probe would refuse every key as "can write". The connector never sends one.
    refusal = WriteRefusal(statuses=frozenset({403}), codes=frozenset({"forbidden"}))
    answered = judge_write(answers.PADDLE_WRITE_ANY_KEY.status, "bad_request", refusal)
    assert answered.verdict is ProbeVerdict.KEY_CAN_WRITE


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (answers.PADDLE_READ_NO_PERMISSION, KeyReason.READ_REFUSED),
        (answers.PADDLE_READ_BAD_KEY, KeyReason.READ_REFUSED),
        (ProbeAnswer(503, {}), KeyReason.READ_FAILED),
    ],
)
def test_a_key_that_cannot_read_is_refused_even_on_the_owners_word(
    answer: ProbeAnswer, reason: KeyReason
) -> None:
    read, write, _ = probes(answer, answers.PADDLE_WRITE_ANY_KEY)
    assert read.verdict is ProbeVerdict.UNEXPECTED
    assert judge_key(read, write, attested=True).reason is reason


def _read_world() -> RevenueBatch:
    async def read() -> RevenueBatch:
        async with JsonClient(
            LIVE_BASE_URL,
            policy=NetPolicy(allowed_hosts=ALLOWED_HOSTS),
            headers=HEADERS,
            secret_headers=key_headers(SecretStr(LIVE_KEY)),
            transport=httpx.MockTransport(world.PaddleWorld().serve),
        ) as http:
            batch = await CONNECTABLE.reader(http, {}, world.NOW)
        assert isinstance(batch, RevenueBatch)
        return batch

    return asyncio.run(read())


def test_one_read_fills_the_revenue_and_clients_cards() -> None:
    batch = _read_world()
    later = world.NOW + timedelta(minutes=20)
    recipes = card_recipes(CONNECTABLE, batch)
    assert recipes == (RECIPE, CLIENTS_RECIPE)
    assert [recipe.card_id for recipe in recipes] == list(SPEC.cards)  # the manifest names both, in order
    revenue, clients = (
        build_card(recipe, batch, read_at=world.NOW, schedule=SPEC.reread, now=later) for recipe in recipes
    )
    values = {m.label: m.value.model_dump() for m in (*revenue.metrics, *clients.metrics)}
    assert values["MRR (USD)"] == {"kind": "money", "minor": 1300, "currency": "USD"}
    assert values["Active subscribers"] == {"kind": "count", "value": 3}
    # The pretend account: customers 1 (twice), 2 and 5 pay; 3 trials; 4 cancelled on 4 Oct.
    assert values["Paying customers"] == {"kind": "count", "value": 3}
    assert values["New this week"] == {"kind": "count", "value": 0}  # every one started on 1 Oct
    assert values["Cancelled"] == {"kind": "count", "value": 1}
    assert "ctm_" not in revenue.model_dump_json() + clients.model_dump_json()  # counts only, never who
    assert (revenue.id, revenue.title, revenue.source) == ("paddle", "Revenue", "Paddle (live)")
    assert (clients.id, clients.source) == ("clients", "Paddle (live)")
    assert clients.last_success_at == revenue.last_success_at == world.NOW  # the same read, the same age
    assert not clients.sample


def test_an_old_read_shows_every_number_as_unknown() -> None:
    batch = _read_world()
    for recipe in card_recipes(CONNECTABLE, batch):
        now = world.NOW + SPEC.reread * 3
        old = build_card(recipe, batch, read_at=world.NOW, schedule=SPEC.reread, now=now)
        assert old.freshness.value == "stale"
        assert {metric.value.kind for metric in old.metrics} == {"unknown"}


def test_the_card_takes_a_revenue_batch_only() -> None:
    with pytest.raises(TypeError):
        CONNECTABLE.card(answers.HEALTHCHECKS_READ_OK)  # type: ignore[arg-type]  # the wrong kind on purpose
    with pytest.raises(TypeError):
        CONNECTABLE.cards(answers.HEALTHCHECKS_READ_OK)  # type: ignore[arg-type]  # the wrong kind on purpose
