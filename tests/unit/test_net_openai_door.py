"""The OpenAI door (core/net/openai_door.py, ADR-046 slice 6).

- The address rules are the Test's probe's: a cloud host is a public name on https 443, a private host
  stays wholly on one side of the network, a key over plain http only to this machine or a compose name.
- Each request goes to the pinned number with the name in the Host header, looks the name up again, and
  is refused if the host moved sides. Only the pinned model names; no redirects; capped answers; errors
  carry a code and the status, never a body, a prompt or a key.
- The counts: cached tokens read apart from the rest; no counts means the worst case; a refusal or a
  content filter comes back as ``refusal``. OpenAI's own API gets ``max_completion_tokens``.

No real network: an ``httpx.MockTransport`` answers, and the resolver is faked.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import SecretStr

from agentzaaheen.core.net import OPENAI_BASE, HostReply, NetError, NetErrorCode, OpenAIDoor
from agentzaaheen.core.net.public import Resolver
from agentzaaheen.core.sdk import SourceError, SourceErrorCode, install_log_sink

FAKE_KEY = "sk-" + "f" * 30  # built here, never a real key
FAKE_ID = "0" * 32 + ".access"
FAKE_SECRET = "s" * 40
CANARY = "internal-service-secret-body"
PROMPT = "a prompt that must never be logged"
ANSWER = {
    "model": "gpt-model",
    "choices": [{"message": {"role": "assistant", "content": "done"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 120, "completion_tokens": 30, "prompt_tokens_details": {"cached_tokens": 20}},
}

Handler = Callable[[httpx.Request], httpx.Response]


def answers(*addresses: str) -> Resolver:
    async def resolver(host: str) -> Sequence[str]:
        return list(addresses)

    return resolver


PUBLIC = answers("104.16.0.1")
LAN = answers("192.168.1.20")


async def _key() -> SecretStr:
    return SecretStr(FAKE_KEY)


async def _token() -> SimpleNamespace:
    return SimpleNamespace(client_id=FAKE_ID, client_secret=SecretStr(FAKE_SECRET))


async def _unopened() -> SecretStr:
    raise SourceError(SourceErrorCode.AUTH, "no vault")


def json_answer(payload: object, seen: list[httpx.Request] | None = None, status: int = 200) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, json=payload)

    return handler


def door(  # the address, its trust, the wire and what goes with it
    url: str,
    handler: Handler,
    *,
    trust: str = "cloud",
    resolver: Resolver = PUBLIC,
    key: Any = _key,
    access: Any = None,
    models: frozenset[str] = frozenset({"gpt-model"}),
    limit: int = 4 * 1024 * 1024,
) -> OpenAIDoor:
    return OpenAIDoor(
        url,
        trust=trust,  # type: ignore[arg-type]  # the tests pass both classes
        models=models,
        key=key,
        access=access,
        resolver=resolver,
        transport=httpx.MockTransport(handler),
        max_response_bytes=limit,
    )


def ask(the_door: OpenAIDoor, *, model: str = "gpt-model", max_tokens: int = 50) -> HostReply:
    async def body() -> HostReply:
        async with the_door:
            return await the_door.message(
                model=model,
                system=["You review code.", ""],
                messages=[{"role": "user", "content": PROMPT}],
                max_tokens=max_tokens,
                effort="high",
            )

    return asyncio.run(body())


def refused(the_door: OpenAIDoor, **kwargs: Any) -> NetError:
    with pytest.raises(NetError) as caught:
        ask(the_door, **kwargs)
    return caught.value


def test_the_fixed_openai_door_sends_its_newer_limit_to_the_pinned_number_with_the_key() -> None:
    seen: list[httpx.Request] = []
    reply = ask(door(OPENAI_BASE, json_answer(ANSWER, seen)))
    assert reply == HostReply(
        text="done", stop_reason="stop", input_tokens=100, output_tokens=30, cache_read_tokens=20
    )
    [request] = seen
    assert str(request.url) == "https://104.16.0.1/v1/chat/completions"
    assert request.headers["Host"] == "api.openai.com"
    assert request.headers["Authorization"] == f"Bearer {FAKE_KEY}"
    assert request.extensions["sni_hostname"] == "api.openai.com"
    body = json.loads(request.content)
    assert body == {
        "model": "gpt-model",
        "messages": [
            {"role": "system", "content": "You review code."},
            {"role": "user", "content": PROMPT},
        ],
        "max_completion_tokens": 50,
        "stream": False,
    }


def test_a_customers_own_lan_host_gets_max_tokens_and_its_access_token() -> None:
    seen: list[httpx.Request] = []
    the_door = door(
        "https://gpu.example.lan:8443",
        json_answer(ANSWER, seen),
        trust="private",
        resolver=LAN,
        access=_token,
    )
    assert the_door.host == "gpu.example.lan"
    assert not the_door.fixed_openai
    ask(the_door)
    [request] = seen
    assert str(request.url) == "https://192.168.1.20:8443/v1/chat/completions"
    assert request.headers["Host"] == "gpu.example.lan:8443"
    assert request.headers["CF-Access-Client-Id"] == FAKE_ID
    body = json.loads(request.content)
    assert body["max_tokens"] == 50
    assert "max_completion_tokens" not in body


def test_a_compose_host_over_plain_http_without_a_key_works() -> None:
    seen: list[httpx.Request] = []
    ask(door("http://ollama:11434", json_answer(ANSWER, seen), trust="private", resolver=LAN, key=None))
    assert str(seen[0].url) == "http://192.168.1.20:11434/v1/chat/completions"
    assert "Authorization" not in seen[0].headers


def test_a_host_that_moves_sides_between_calls_is_refused() -> None:
    flips = iter([["192.168.1.20"], ["104.16.0.1"]])

    async def resolver(host: str) -> Sequence[str]:
        return next(flips)

    the_door = door("https://gpu.example.com:8443", json_answer(ANSWER), trust="private", resolver=resolver)

    async def twice() -> None:
        async with the_door:
            for _ in range(2):
                await the_door.message(model="gpt-model", system=[], messages=[], max_tokens=5)

    with pytest.raises(NetError) as caught:
        asyncio.run(twice())
    assert caught.value.net_code is NetErrorCode.BLOCKED


def test_the_address_rules_hold_before_anything_is_sent() -> None:
    never = json_answer(ANSWER)
    with pytest.raises(NetError):
        door("https://api.openai.com:8443", never)  # a cloud host only on 443
    with pytest.raises(NetError):
        door("http://metadata.google.internal", never, trust="private")
    metadata = door("http://169.254.169.254", never, trust="private", key=None, resolver=LAN)
    assert refused(metadata).net_code is NetErrorCode.BLOCKED  # a metadata number: refused at the lookup
    with pytest.raises(NetError):
        door("https://gpu.example.com", never, models=frozenset())
    with pytest.raises(NetError):
        door("https://gpu.example.com", never, models=frozenset({"bad\nname"}))
    assert refused(door(OPENAI_BASE, never, resolver=LAN)).net_code is NetErrorCode.BLOCKED  # cloud on a LAN
    assert refused(door(OPENAI_BASE, never), model="other-model").net_code is NetErrorCode.BLOCKED


def test_a_key_never_goes_over_plain_http_to_a_lan_name() -> None:
    lan_name = door("http://gpu.example.lan:8000", json_answer(ANSWER), trust="private", resolver=LAN)
    assert refused(lan_name).net_code is NetErrorCode.BLOCKED


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (302, NetErrorCode.BLOCKED),
        (401, NetErrorCode.AUTH),
        (429, NetErrorCode.CLIENT_ERROR),
        (500, NetErrorCode.CLIENT_ERROR),
    ],
)
def test_refusals_carry_a_code_and_status_never_the_body(status: int, code: NetErrorCode) -> None:
    said: list[dict[str, object]] = []
    install_log_sink(lambda line: said.append(dict(line)))
    try:
        error = refused(door(OPENAI_BASE, json_answer({"error": CANARY}, status=status)))
    finally:
        install_log_sink(None)
    assert (error.net_code, error.status) == (code, status)
    assert CANARY not in str(error)
    written = json.dumps(said)
    assert CANARY not in written
    assert PROMPT not in written
    assert FAKE_KEY not in written
    assert said[-1]["event"] == "model_door_failed"


def test_transport_failures_and_oversized_answers() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.DecodingError("bad gzip")

    assert refused(door(OPENAI_BASE, down)).net_code is NetErrorCode.UNAVAILABLE
    assert refused(door(OPENAI_BASE, slow)).net_code is NetErrorCode.TIMEOUT
    assert refused(door(OPENAI_BASE, broken)).net_code is NetErrorCode.BAD_RESPONSE
    assert refused(door(OPENAI_BASE, json_answer(ANSWER), limit=10)).net_code is NetErrorCode.TOO_LARGE


def test_secrets_that_cannot_be_opened_stop_the_call_as_auth() -> None:
    assert refused(door(OPENAI_BASE, json_answer(ANSWER), key=_unopened)).net_code is NetErrorCode.AUTH

    async def no_token() -> SimpleNamespace:
        raise SourceError(SourceErrorCode.AUTH, "no vault")

    with_token = door(OPENAI_BASE, json_answer(ANSWER), access=no_token)
    assert refused(with_token).net_code is NetErrorCode.AUTH


def test_a_refusal_or_a_content_filter_is_a_refusal() -> None:
    refusal = {
        "choices": [{"message": {"content": None, "refusal": "I can't help"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 1},
    }
    filtered = {
        "choices": [{"message": {"content": "partial"}, "finish_reason": "content_filter"}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 1},
    }
    for payload in (refusal, filtered):
        reply = ask(door(OPENAI_BASE, json_answer(payload)))
        assert (reply.stop_reason, reply.text) == ("refusal", "")


def test_cache_details_without_a_count_mean_nothing_was_cached() -> None:
    usage = {"prompt_tokens": 9, "completion_tokens": 1, "prompt_tokens_details": {}}
    reply = ask(door(OPENAI_BASE, json_answer({"choices": [{"message": {"content": "ok"}}], "usage": usage})))
    assert (reply.input_tokens, reply.cache_read_tokens) == (9, 0)


def test_no_counts_means_the_worst_case_so_spend_is_never_under_counted() -> None:
    payload = {"choices": [{"message": {"content": "ok"}}]}
    reply = ask(door(OPENAI_BASE, json_answer(payload)), max_tokens=40)
    assert reply.input_tokens == len("You review code.") + len(PROMPT)
    assert (reply.output_tokens, reply.cache_read_tokens, reply.stop_reason) == (40, 0, "unknown")


@pytest.mark.parametrize(
    "payload",
    [
        {"choices": []},
        {"choices": [{"text": "x"}]},
        {"choices": [{"message": {"content": 5}}]},
        {"choices": [{"message": {"content": "x"}}], "usage": "lots"},
        {"choices": [{"message": {"content": "x"}}], "usage": {"prompt_tokens": -1, "completion_tokens": 1}},
        {
            "choices": [{"message": {"content": "x"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": True},
        },
        {
            "choices": [{"message": {"content": "x"}}],
            "usage": {
                "prompt_tokens": 1,
                "completion_tokens": 1,
                "prompt_tokens_details": {"cached_tokens": 2},
            },
        },
    ],
)
def test_answers_of_the_wrong_shape_are_bad(payload: object) -> None:
    assert refused(door(OPENAI_BASE, json_answer(payload))).net_code is NetErrorCode.BAD_RESPONSE


@given(
    prompt=st.integers(min_value=0, max_value=10**7),
    cached=st.integers(min_value=0, max_value=10**7),
    out=st.integers(min_value=0, max_value=10**6),
)
def test_counts_add_up_to_what_the_host_said(prompt: int, cached: int, out: int) -> None:
    usage = {
        "prompt_tokens": prompt,
        "completion_tokens": out,
        "prompt_tokens_details": {"cached_tokens": cached},
    }
    payload = {"choices": [{"message": {"content": "x"}, "finish_reason": "stop"}], "usage": usage}
    the_door = door(OPENAI_BASE, json_answer(payload))
    if cached > prompt:
        assert refused(the_door).net_code is NetErrorCode.BAD_RESPONSE
        return
    reply = ask(the_door)
    assert reply.input_tokens + reply.cache_read_tokens == prompt
    assert reply.output_tokens == out
