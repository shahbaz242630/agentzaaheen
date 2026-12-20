"""Connecting Healthchecks (F21 slice 3): read-only keys only, both probes judged, the Heartbeats card."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.api.live import build_card, heartbeat_card
from agentzaaheen.core.net import JsonClient, NetPolicy
from agentzaaheen.core.sdk import (
    CheckStatus,
    HeartbeatReport,
    KeyReason,
    ProbeAnswer,
    ProbeResult,
    ProbeVerdict,
    SharedRead,
    SharedSource,
    judge_key,
)
from agentzaaheen.plugins.connectors.healthchecks import ALLOWED_HOSTS, BASE_URL, KEY_HEADER
from agentzaaheen.plugins.connectors.healthchecks.connect import CONNECTABLE, HEADERS, RECIPE, key_headers
from tests.fixtures import connect_answers as answers

NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
# Built here from parts, never a real key.
KEY = "hc" + "r_" + "0" * 28
SPEC = answers.connect_spec("healthchecks")


def probes(
    read: ProbeAnswer, write: ProbeAnswer, settings: dict[str, str] | None = None
) -> tuple[ProbeResult, ProbeResult, list[httpx.Request]]:
    return answers.through_probe_client(
        "healthchecks", CONNECTABLE, key_headers(SecretStr(KEY)), settings or {}, read, write
    )


def test_the_manifest_names_this_connector_and_its_card() -> None:
    assert CONNECTABLE.source == "healthchecks"
    assert SPEC.cards == (RECIPE.card_id,)
    assert SPEC.reread == timedelta(hours=1)
    assert SPEC.expiry is not None
    assert (SPEC.expiry.kind, SPEC.expiry.days) == ("default", 90)
    (tag,) = SPEC.settings
    assert (tag.name, tag.kind, tag.required) == ("tag", "string", False)
    assert SPEC.setting_problem("tag", "my-product_1.0") is None
    for wrong in ("two words", "a" * 51, "comma,list", "tag&more=1"):
        assert SPEC.setting_problem("tag", wrong) is not None
    assert len(SPEC.guide.steps) <= 12


def test_only_a_read_only_key_has_the_right_shape() -> None:
    assert SPEC.key_matches(KEY)
    assert not SPEC.key_matches("hc" + "w_" + "0" * 28)  # read-write
    assert not SPEC.key_matches("0" * 32)  # an old key with no prefix: it may be the read-write one
    assert not SPEC.key_matches(KEY + "0")


def test_a_read_only_key_passes_both_probes_and_the_write_cannot_create_a_check() -> None:
    read, write, seen = probes(answers.HEALTHCHECKS_READ_OK, answers.HEALTHCHECKS_WRITE_REFUSED)
    assert read.verdict is ProbeVerdict.PASSED
    assert write.verdict is ProbeVerdict.REFUSED_AS_EXPECTED
    assert (write.status, write.code) == (401, None)
    assert judge_key(read, write).accepted
    get, post = seen
    assert (get.method, get.url.host, get.url.path) == ("GET", "healthchecks.io", "/api/v3/checks/")
    assert (post.method, post.url.path) == ("POST", "/api/v3/checks/")
    # Not an empty body: a read-write key would create a check. A timeout that is not a number fails.
    assert post.content == b'{"timeout": "never"}'
    assert post.headers[KEY_HEADER] == KEY


def test_with_a_tag_the_read_probe_still_asks_for_every_check() -> None:
    read, write, seen = probes(
        answers.HEALTHCHECKS_READ_OK, answers.HEALTHCHECKS_WRITE_REFUSED, {"tag": "my-product"}
    )
    assert judge_key(read, write).accepted
    get, post = seen
    assert (get.url.path, dict(get.url.params)) == ("/api/v3/checks/", {})  # untagged checks are never lost
    assert (post.url.path, dict(post.url.params)) == ("/api/v3/checks/", {})  # the write probe is the same


def test_without_a_tag_the_read_probe_asks_for_every_check() -> None:
    _, _, seen = probes(answers.HEALTHCHECKS_READ_OK, answers.HEALTHCHECKS_WRITE_REFUSED, {"tag": ""})
    assert dict(seen[0].url.params) == {}


def test_a_read_write_key_is_refused() -> None:
    read, write, _ = probes(answers.HEALTHCHECKS_READ_OK, answers.HEALTHCHECKS_WRITE_VALIDATED)
    assert write.verdict is ProbeVerdict.KEY_CAN_WRITE
    verdict = judge_key(read, write)
    assert (verdict.accepted, verdict.reason, verdict.alarm) == (False, KeyReason.KEY_CAN_WRITE, False)


def test_a_write_that_went_through_rings_the_alarm() -> None:
    read, write, _ = probes(answers.HEALTHCHECKS_READ_OK, answers.HEALTHCHECKS_WRITE_CREATED)
    verdict = judge_key(read, write)
    assert (verdict.reason, verdict.alarm) == (KeyReason.WRITE_WENT_THROUGH, True)


def test_a_full_projects_403_proves_nothing() -> None:
    read, write, _ = probes(answers.HEALTHCHECKS_READ_OK, answers.HEALTHCHECKS_WRITE_FULL)
    assert judge_key(read, write).reason is KeyReason.WRITE_UNEXPECTED


def test_a_wrong_key_is_refused_at_the_read_even_though_the_write_also_says_401() -> None:
    read, write, _ = probes(answers.HEALTHCHECKS_READ_BAD_KEY, answers.HEALTHCHECKS_WRITE_REFUSED)
    verdict = judge_key(read, write)
    assert (verdict.accepted, verdict.reason) == (False, KeyReason.READ_REFUSED)


def read_checks(settings: dict[str, str]) -> tuple[HeartbeatReport, list[httpx.Request]]:
    asked: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, json=dict(answers.HEALTHCHECKS_READ_OK.body))

    async def read() -> HeartbeatReport:
        async with JsonClient(
            BASE_URL,
            policy=NetPolicy(allowed_hosts=ALLOWED_HOSTS),
            headers=HEADERS,
            secret_headers=key_headers(SecretStr(KEY)),
            transport=httpx.MockTransport(serve),
        ) as http:
            batch = await CONNECTABLE.reader(http, settings, NOW)
        assert isinstance(batch, HeartbeatReport)
        return batch

    return asyncio.run(read()), asked


def test_with_a_tag_the_reader_keeps_only_the_checks_that_carry_it() -> None:
    batch, asked = read_checks({"tag": "my-product"})
    assert [(r.url.path, dict(r.url.params)) for r in asked] == [("/api/v3/checks/", {})]
    assert [check.slug for check in batch.checks] == ["app-backups"]
    other, _ = read_checks({"tag": "another"})
    assert other.checks == ()


def test_the_shared_read_gives_each_checks_key_and_tags_for_the_core_to_share_out() -> None:
    asked: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, json=dict(answers.HEALTHCHECKS_READ_OK.body))

    async def read() -> SharedRead:
        async with JsonClient(
            BASE_URL,
            policy=NetPolicy(allowed_hosts=ALLOWED_HOSTS),
            headers=HEADERS,
            secret_headers=key_headers(SecretStr(KEY)),
            transport=httpx.MockTransport(serve),
        ) as http:
            return await CONNECTABLE.shared_read(http, {}, NOW)

    shared = asyncio.run(read())
    assert isinstance(CONNECTABLE, SharedSource)
    assert [(r.url.path, dict(r.url.params)) for r in asked] == [("/api/v3/checks/", {})]
    assert [(i.key, i.slug, i.tags) for i in shared.items] == [
        ("a" * 40, "app-backups", ("my-product", "nightly"))
    ]
    kept = shared.keep(frozenset({"a" * 40}))
    assert isinstance(kept, HeartbeatReport)
    assert [check.slug for check in kept.checks] == ["app-backups"]


def test_the_reader_and_card_give_the_heartbeats_card() -> None:
    asked: list[httpx.Request] = []

    def serve(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, json=dict(answers.HEALTHCHECKS_READ_OK.body))

    async def read() -> HeartbeatReport:
        async with JsonClient(
            BASE_URL,
            policy=NetPolicy(allowed_hosts=ALLOWED_HOSTS),
            headers=HEADERS,
            secret_headers=key_headers(SecretStr(KEY)),
            transport=httpx.MockTransport(serve),
        ) as http:
            batch = await CONNECTABLE.reader(http, {}, NOW)
        assert isinstance(batch, HeartbeatReport)
        return batch

    batch = asyncio.run(read())
    assert [(r.method, r.url.path, r.headers[KEY_HEADER]) for r in asked] == [("GET", "/api/v3/checks/", KEY)]
    assert [(check.slug, check.status) for check in batch.checks] == [("app-backups", CheckStatus.UP)]
    later = NOW + timedelta(minutes=20)
    live = build_card(CONNECTABLE.card(batch), batch, read_at=NOW, schedule=SPEC.reread, now=later)
    assert live == heartbeat_card(batch, schedule=SPEC.reread, now=later)
    assert live.id == "heartbeats"


def test_the_card_takes_a_heartbeat_report_only() -> None:
    with pytest.raises(TypeError):
        CONNECTABLE.card(answers.HEALTHCHECKS_READ_OK)  # type: ignore[arg-type]  # the wrong kind on purpose
