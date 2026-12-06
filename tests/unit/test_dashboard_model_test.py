"""The laptop's side of the model host Test (tools/dashboard_models.py, ADR-046 slice 3).

- The Test's probe opens exactly the slots a chat call opens, so it sends the same headers.
- Our own imported host (``local-gemma``: llama-server behind the tunnel, bearer + Cloudflare Access)
  keeps passing the daily re-test even when the tunnel shows only the paths the chat uses: a 404 on the
  models list or ``/props`` is "not listed" / "not measured", never a failure.
- The daily re-test runs a round soon after start, then hourly; a failed round is logged, never raised.

No real network and no real database.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import pytest

from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.policy import ModelHost
from agentzaaheen.core.policy.model_routes import PASSED
from agentzaaheen.core.policy.model_test import (
    WARN_CONTEXT_NOT_MEASURED,
    WARN_MODELS_NOT_LISTED,
    ModelHostTest,
)
from tests.integration.conftest import run
from tests.unit.test_model_routes import FAKE_ID, FAKE_KEY, FAKE_SECRET, Switches, _imported, _routes
from tools import dashboard_models
from tools.dashboard_models import ModelRetest, host_slots, model_client, probe_opener, retest_model_hosts
from tools.laptop_db import LAPTOP_TENANT

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)


async def cloudflare(host: str) -> Sequence[str]:
    """Our tunnel's name resolves to Cloudflare's public numbers."""
    return ["104.16.0.1", "2606:4700::1"]


def our_host() -> ModelHost:
    host = _routes(_imported()).chat
    assert host is not None
    return host


def tunnel(request: httpx.Request) -> httpx.Response:
    """A tunnel whose ingress shows only the paths the chat, meaning and search use."""
    path = request.url.path
    if path == "/v1/chat/completions":
        return httpx.Response(200, json={"model": "gemma-4", "choices": [{"message": {"content": "ready"}}]})
    if path == "/v1/embeddings":
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.5] * 768}]})
    if path == "/search":
        return httpx.Response(200, json={"results": []})
    return httpx.Response(404, text="not routed")


def test_the_probe_sends_exactly_the_headers_a_chat_call_sends() -> None:
    host = our_host()
    seen: list[httpx.Request] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return tunnel(request)

    async def body() -> None:
        opener = probe_opener(Switches(), transport=httpx.MockTransport(server), resolver=cloudflare)
        probe = await opener(host)
        try:
            await probe.complete(host.upstream_model)
        finally:
            await probe.aclose()
        chat = model_client(host, Switches(), timeout_s=5.0, transport=httpx.MockTransport(server))
        async with chat as client:
            await client.chat([{"role": "user", "content": "hi"}], max_tokens=5, temperature=0)

    run(body())
    probed, chatted = seen
    for name in ("Authorization", "CF-Access-Client-Id", "CF-Access-Client-Secret"):
        assert probed.headers[name] == chatted.headers[name]
    assert probed.headers["Authorization"] == f"Bearer {FAKE_KEY}"
    assert (probed.headers["CF-Access-Client-Id"], probed.headers["CF-Access-Client-Secret"]) == (
        FAKE_ID,
        FAKE_SECRET,
    )
    assert probed.headers["Host"] == chatted.url.host == "llm.agentzaaheen.com"
    assert json.loads(probed.content)["model"] == json.loads(chatted.content)["model"] == "local"


def test_our_tunnel_host_passes_the_daily_retest_when_only_the_chat_paths_are_routed() -> None:
    test = ModelHostTest(
        probe_opener(Switches(), transport=httpx.MockTransport(tunnel), resolver=cloudflare),
        clock=lambda: NOW,
    )
    report = run(test.run(our_host(), tenant_id=LAPTOP_TENANT, source="daily"))
    assert (report.verdict, report.written) == (PASSED, True)
    assert set(report.warnings) == {WARN_MODELS_NOT_LISTED, WARN_CONTEXT_NOT_MEASURED}
    assert (report.embed_dims, report.search_results, report.answered_model) == (768, 0, "gemma-4")


def test_without_slots_a_host_that_names_one_is_refused_before_anything_is_sent() -> None:
    def never(request: httpx.Request) -> httpx.Response:
        raise AssertionError("nothing may be sent without the key")

    async def body() -> None:
        probe = await probe_opener(None, transport=httpx.MockTransport(never), resolver=cloudflare)(
            our_host()
        )
        try:
            await probe.models()
        finally:
            await probe.aclose()

    with pytest.raises(NetError) as caught:
        run(body())
    assert caught.value.net_code is NetErrorCode.AUTH


def test_a_dry_run_host_with_no_slot_sends_no_key() -> None:
    seen: list[httpx.Request] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"n_ctx": 32768})

    host = replace(our_host(), key_ref=None, access_ref=None)

    async def body() -> int | None:
        probe = await probe_opener(None, transport=httpx.MockTransport(server), resolver=cloudflare)(host)
        try:
            return await probe.props_context()
        finally:
            await probe.aclose()

    assert run(body()) == 32768
    assert "Authorization" not in seen[0].headers
    assert "CF-Access-Client-Id" not in seen[0].headers


def test_host_slots_open_todays_slots_or_stop_the_call() -> None:
    switches = Switches()
    access, key = host_slots(our_host(), switches)
    assert (access, key) == (switches.server_token, switches.model_key)
    other = replace(our_host(), key_ref="model:office/api_key", access_ref=None)
    access, key = host_slots(other, switches)
    assert access is None
    assert key is not None
    assert key is not switches.model_key


# ---------------------------------------------------------------- the daily re-test job


class FakeSwitches(Switches):
    def __init__(self) -> None:
        super().__init__()
        self.db = object()

    async def database(self) -> object:
        return self.db


def test_a_round_retests_the_laptop_tenants_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []

    async def fake_retest(db: object, tenant: UUID, test: ModelHostTest, *, now: datetime) -> int:
        seen.append((db, tenant, test, now))
        return 1

    monkeypatch.setattr(dashboard_models, "retest_hosts", fake_retest)
    switches = FakeSwitches()
    assert run(retest_model_hosts(switches, clock=lambda: NOW, transport=None)) == 1  # type: ignore[arg-type]
    ((db, tenant, test, now),) = seen
    assert (db, tenant, now) == (switches.db, LAPTOP_TENANT, NOW)
    assert isinstance(test, ModelHostTest)


def test_the_job_runs_a_round_after_its_first_wait_and_stops_on_close() -> None:
    rounds: list[int] = []

    async def retest() -> int:
        rounds.append(1)
        return 0

    async def body() -> None:
        job = ModelRetest(retest, first_after_s=0, every_s=3600)
        await job.start()
        for _ in range(20):
            if rounds:
                break
            await asyncio.sleep(0)
        await job.close()

    run(body())
    assert rounds == [1]
    run(ModelRetest(retest).close())  # never started: nothing to stop


def test_a_failed_round_is_logged_never_raised(capsys: pytest.CaptureFixture[str]) -> None:
    async def broken() -> int:
        raise RuntimeError("the database went away")

    run(ModelRetest(broken).round())
    err = capsys.readouterr().err
    assert "model_hosts_retest_failed" in err
    assert "RuntimeError" in err
    assert "went away" not in err
