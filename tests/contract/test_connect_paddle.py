"""Connecting Paddle (F21 slice 3): the key's shape, both probes judged right, and the same Revenue card."""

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
    judge_key,
)
from agentzaaheen.plugins.connectors.paddle import ALLOWED_HOSTS, LIVE_BASE_URL
from agentzaaheen.plugins.connectors.paddle.connect import CONNECTABLE, HEADERS, RECIPE, key_headers
from tests.fixtures import connect_answers as answers
from tests.fixtures import paddle_world as world
from tools.dashboard_sources import PADDLE_SCHEDULE, paddle_card

# Built here from parts, never a real key.
LIVE_KEY = "pdl_" + "live_" + "apikey_" + "0" * 26 + "_" + "z" * 26
SPEC = answers.connect_spec("paddle")


def probes(read: ProbeAnswer, write: ProbeAnswer) -> tuple[ProbeResult, ProbeResult, list[httpx.Request]]:
    return answers.through_probe_client(
        "paddle", CONNECTABLE, key_headers(SecretStr(LIVE_KEY)), {}, read, write
    )


def test_the_manifest_names_this_connector_and_its_card() -> None:
    assert CONNECTABLE.source == "paddle"
    assert SPEC.cards == (RECIPE.card_id,)
    assert SPEC.reread == PADDLE_SCHEDULE == timedelta(hours=1)
    assert SPEC.recheck == timedelta(days=1)
    assert SPEC.expiry.kind == "ask"
    assert SPEC.applies_to == "any"


def test_only_a_live_key_has_the_right_shape() -> None:
    assert SPEC.key_matches(LIVE_KEY)
    assert not SPEC.key_matches(LIVE_KEY.replace("live", "sdbx"))  # sandbox: probes go to the live host
    assert not SPEC.key_matches("a" * 50)  # an old key with no prefix and no permissions
    assert not SPEC.key_matches("sk_" + "live_" + "z" * 24)
    assert not SPEC.key_matches(LIVE_KEY + "\n")
    assert not SPEC.key_matches(LIVE_KEY[:-10])


def test_a_read_only_key_passes_both_probes_through_the_core_client() -> None:
    read, write, seen = probes(answers.PADDLE_READ_OK, answers.PADDLE_WRITE_REFUSED)
    assert read.verdict is ProbeVerdict.PASSED
    assert write.verdict is ProbeVerdict.REFUSED_AS_EXPECTED
    assert (write.status, write.code) == (403, "forbidden")
    assert judge_key(read, write).accepted
    get, post = seen
    assert (get.method, get.url.host, get.url.path) == ("GET", "api.paddle.com", "/subscriptions")
    assert get.url.params["per_page"] == "1"
    assert (post.method, post.url.path, post.content) == ("POST", "/products", b"{}")
    assert post.headers["Authorization"] == f"Bearer {LIVE_KEY}"


def test_a_key_that_may_create_products_is_refused() -> None:
    read, write, _ = probes(answers.PADDLE_READ_OK, answers.PADDLE_WRITE_VALIDATED)
    assert write.verdict is ProbeVerdict.KEY_CAN_WRITE
    verdict = judge_key(read, write)
    assert (verdict.accepted, verdict.reason, verdict.alarm) == (False, KeyReason.KEY_CAN_WRITE, False)


def test_a_write_that_went_through_rings_the_alarm() -> None:
    read, write, _ = probes(answers.PADDLE_READ_OK, answers.PADDLE_WRITE_CREATED)
    verdict = judge_key(read, write)
    assert (verdict.accepted, verdict.reason, verdict.alarm) == (False, KeyReason.WRITE_WENT_THROUGH, True)


def test_a_403_without_paddles_forbidden_code_proves_nothing() -> None:
    other = ProbeAnswer(403, answers.paddle_error("ip_not_allowed", "Not from this address."))
    read, write, _ = probes(answers.PADDLE_READ_OK, other)
    assert write.verdict is ProbeVerdict.UNEXPECTED
    assert judge_key(read, write).reason is KeyReason.WRITE_UNEXPECTED


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (answers.PADDLE_READ_NO_PERMISSION, KeyReason.READ_REFUSED),
        (answers.PADDLE_READ_BAD_KEY, KeyReason.READ_REFUSED),
        (ProbeAnswer(503, {}), KeyReason.READ_FAILED),
    ],
)
def test_a_key_that_cannot_read_is_refused(answer: ProbeAnswer, reason: KeyReason) -> None:
    read, write, _ = probes(answer, answers.PADDLE_WRITE_REFUSED)
    assert read.verdict is ProbeVerdict.UNEXPECTED
    assert judge_key(read, write).reason is reason


def test_the_reader_and_card_give_the_card_the_dashboard_shows_today() -> None:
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

    batch = asyncio.run(read())
    later = world.NOW + timedelta(minutes=20)
    recipe = CONNECTABLE.card(batch)
    live = build_card(recipe, batch, read_at=world.NOW, schedule=SPEC.reread, now=later)
    today = paddle_card(batch, world.NOW, lambda: later)()
    assert live == today
    assert live.id == "paddle"
    assert not live.sample


def test_the_card_takes_a_revenue_batch_only() -> None:
    with pytest.raises(TypeError):
        CONNECTABLE.card(answers.HEALTHCHECKS_READ_OK)  # type: ignore[arg-type]  # the wrong kind on purpose
