"""The model host Test's probe (core/net/model_probe.py, ADR-046 slice 3).

- The address rules, before any lookup: no user, path, query, fragment, metadata name, or SSH, Postgres
  or Redis port; cloud hosts are named https on 443.
- The lookup rules: cloud all public; private http all private; private https wholly one side; a key over
  plain http only to loopback or a compose name.
- Each request goes to the pinned number with the name in the Host header and TLS, looks the name up
  again, and is refused if the host moved sides. No redirects, capped answers, errors without bodies.

No real network: an ``httpx.MockTransport`` answers, and the resolver is faked.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Coroutine, Sequence
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.net import ModelProbe, NetError, NetErrorCode, model_probe
from agentzaaheen.core.net.model_probe import (
    READY_MAX_TOKENS,
    READY_PROMPT,
    CheckedAddress,
    ModelList,
    check_address,
    clean_name,
    pin,
)
from agentzaaheen.core.net.public import Resolver
from agentzaaheen.core.sdk import SourceError, SourceErrorCode
from tests.integration.conftest import run

FAKE_KEY = "mk_" + "k" * 24  # built here, never a real key
FAKE_ID = "0" * 32 + ".access"
FAKE_SECRET = "s" * 40
CANARY = "internal-service-secret-body"  # a body that must never reach an error

Handler = Callable[[httpx.Request], httpx.Response]


def answers(*addresses: str) -> Resolver:
    async def resolver(host: str) -> Sequence[str]:
        return list(addresses)

    return resolver


PUBLIC = answers("104.16.0.1", "2606:4700::1")
LAN = answers("192.168.1.20")
LOOP = answers("127.0.0.1")


async def _token() -> SimpleNamespace:
    return SimpleNamespace(client_id=FAKE_ID, client_secret=SecretStr(FAKE_SECRET))


async def _key() -> SecretStr:
    return SecretStr(FAKE_KEY)


async def _unopened() -> SecretStr:
    raise SourceError(SourceErrorCode.AUTH, "no vault")


def refused(call: Coroutine[Any, Any, object]) -> NetError:
    with pytest.raises(NetError) as caught:
        run(call)
    return caught.value


def ask[T](
    url: str,
    handler: Handler,
    question: Callable[[ModelProbe], Coroutine[Any, Any, T]],
    *,
    trust: str = "private",
    resolver: Resolver = PUBLIC,
    access: Any = None,
    key: Any = None,
) -> T:
    async def body() -> T:
        probe = await ModelProbe.open(
            url,
            trust=trust,  # type: ignore[arg-type]  # the tests pass both classes
            access=access,
            model_key=key,
            resolver=resolver,
            transport=httpx.MockTransport(handler),
        )
        async with probe:
            return await question(probe)

    return run(body())


def json_answer(payload: object, seen: list[httpx.Request] | None = None) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, json=payload)

    return handler


# ---------------------------------------------------------------- the address rules (no lookup)


@pytest.mark.parametrize(
    ("url", "trust"),
    [
        ("http://ollama:notaport", "private"),
        ("http://user:pw@ollama:11434", "private"),
        ("http://ollama:11434/v1", "private"),
        ("http://ollama:11434?x=1", "private"),
        ("http://ollama:11434#frag", "private"),
        ("ftp://ollama:21", "private"),
        ("http://:8080", "private"),
        ("http://metadata.google.internal", "private"),
        ("http://db.lan:5432", "private"),
        ("http://cache.lan:6379", "private"),
        ("https://box.lan:22", "private"),
        ("http://api.example.com", "cloud"),
        ("https://api.example.com:8443", "cloud"),
        ("https://104.16.0.1", "cloud"),
        ("https://ollama", "cloud"),
        ("https://gpu.lan", "cloud"),
    ],
)
def test_refused_addresses(url: str, trust: str) -> None:
    with pytest.raises(NetError) as caught:
        check_address(url, trust, carries_key=False)  # type: ignore[arg-type]  # both classes
    assert caught.value.net_code is NetErrorCode.BLOCKED


def test_accepted_addresses_and_their_host_headers() -> None:
    compose = check_address("http://Ollama:11434/", "private", carries_key=True)
    assert (compose.scheme, compose.host, compose.port, compose.compose_name) == (
        "http",
        "ollama",
        11434,
        True,
    )
    assert compose.host_header == "ollama:11434"
    cloud = check_address("https://api.example.com", "cloud", carries_key=True)
    assert (cloud.port, cloud.host_header, cloud.compose_name) == (443, "api.example.com", False)
    six = check_address("https://[fd00::9]:8443", "private", carries_key=False)
    assert (six.host_header, six.compose_name) == ("[fd00::9]:8443", False)
    plain = check_address("http://10.0.0.5", "private", carries_key=False)
    assert (plain.port, plain.host_header) == (80, "10.0.0.5")


# ---------------------------------------------------------------- the lookup rules


def _pin(url: str, trust: str, resolver: Resolver, *, key: bool = False) -> tuple[str, str]:
    return run(pin(check_address(url, trust, carries_key=key), resolver))  # type: ignore[arg-type]


def test_cloud_hosts_must_be_public() -> None:
    assert _pin("https://api.example.com", "cloud", PUBLIC) == ("public", "104.16.0.1")  # IPv4 first
    error = refused(pin(check_address("https://api.example.com", "cloud", carries_key=False), LAN))
    assert error.net_code is NetErrorCode.BLOCKED


def test_plain_http_needs_every_answer_private() -> None:
    assert _pin("http://gpu.lan:8080", "private", LAN) == ("private", "192.168.1.20")
    error = refused(pin(check_address("http://gpu.example.com:8080", "private", carries_key=False), PUBLIC))
    assert error.net_code is NetErrorCode.BLOCKED


def test_private_https_sits_wholly_on_one_side() -> None:
    assert _pin("https://llm.example.com", "private", PUBLIC) == ("public", "104.16.0.1")
    assert _pin("https://gpu.lan:8443", "private", LAN) == ("private", "192.168.1.20")
    mixed = answers("104.16.0.1", "10.0.0.2")
    error = refused(pin(check_address("https://both.example.com", "private", carries_key=False), mixed))
    assert error.net_code is NetErrorCode.BLOCKED


def test_a_key_goes_over_plain_http_only_to_loopback_or_a_compose_name() -> None:
    assert _pin("http://localhost:8766", "private", LOOP, key=True) == ("private", "127.0.0.1")
    assert _pin("http://127.0.0.1:8766", "private", LOOP, key=True) == ("private", "127.0.0.1")
    assert _pin("http://ollama:11434", "private", answers("172.18.0.4"), key=True) == (
        "private",
        "172.18.0.4",
    )
    for url in ("http://gpu.lan:8080", "http://192.168.1.20:8080"):
        error = refused(pin(check_address(url, "private", carries_key=True), LAN))
        assert error.net_code is NetErrorCode.BLOCKED
    assert _pin("http://gpu.lan:8080", "private", LAN, key=False) == ("private", "192.168.1.20")


# ---------------------------------------------------------------- this machine from inside Docker (§6)

DOCKER_HOST = "http://host.docker.internal:8766"
GATEWAY = "172.18.0.1"  # the bundle network's gateway, as /proc/net/route gives it


def _gateway(number: str | None) -> Callable[[], str | None]:
    return lambda: number


def _docker(
    resolver: Resolver, gateway: str | None, *, access: bool = False, url: str = DOCKER_HOST
) -> Coroutine[Any, Any, tuple[str, str]]:
    address = check_address(url, "private", carries_key=not access, carries_access=access)
    return pin(address, resolver, gateway=_gateway(gateway))


def test_a_key_goes_to_host_docker_internal_only_when_it_is_this_containers_gateway() -> None:
    assert run(_docker(answers(GATEWAY), GATEWAY)) == ("private", GATEWAY)
    assert run(_docker(answers(GATEWAY, GATEWAY), GATEWAY)) == ("private", GATEWAY)
    refusals = [
        (answers(GATEWAY), None),  # no gateway known: Windows, macOS, not in a container
        (answers("172.17.0.1"), GATEWAY),  # Docker's default bridge, not this container's route
        (answers(GATEWAY, "192.168.1.20"), GATEWAY),  # one answer elsewhere on the network
        (answers("192.168.65.254"), GATEWAY),  # Docker Desktop's host: slice 7 decides
    ]
    for resolver, gateway in refusals:
        error = refused(_docker(resolver, gateway))
        assert error.net_code is NetErrorCode.BLOCKED
        assert "only to this machine or a compose service" in str(error)


def test_only_the_exact_name_gets_the_gateway_case() -> None:
    for url in (
        "http://docker.internal:8766",
        "http://host.docker.internal.example.com:8766",
        f"http://{GATEWAY}:8766",
    ):
        error = refused(_docker(answers(GATEWAY), GATEWAY, url=url))
        assert error.net_code is NetErrorCode.BLOCKED
    # the name is compared lower-case and without its final dot, as every host is
    assert run(_docker(answers(GATEWAY), GATEWAY, url="http://HOST.docker.internal.:8766")) == (
        "private",
        GATEWAY,
    )
    # without a key the usual private rule holds, gateway or not
    assert _pin(DOCKER_HOST, "private", answers("172.17.0.1"), key=False) == ("private", "172.17.0.1")


def test_the_access_token_never_goes_to_host_docker_internal_over_http() -> None:
    error = refused(_docker(answers(GATEWAY), GATEWAY, access=True))
    assert error.net_code is NetErrorCode.BLOCKED
    checked = check_address(DOCKER_HOST, "private", carries_key=False, carries_access=True)
    assert checked.carries_key
    assert checked.carries_access


def test_the_probe_reads_the_containers_gateway_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"data": [{"id": "local"}]})

    monkeypatch.setattr(model_probe, "this_machine", _gateway(GATEWAY))
    found = ask(DOCKER_HOST, handler, lambda probe: probe.models(), resolver=answers(GATEWAY), key=_key)
    assert found.names == ("local",)
    assert str(sent[0].url) == f"http://{GATEWAY}:8766/v1/models"
    assert sent[0].headers["Authorization"] == f"Bearer {FAKE_KEY}"
    assert sent[0].headers["Host"] == "host.docker.internal:8766"
    monkeypatch.setattr(model_probe, "this_machine", _gateway(None))
    with pytest.raises(NetError):
        ask(DOCKER_HOST, handler, lambda probe: probe.models(), resolver=answers(GATEWAY), key=_key)
    assert len(sent) == 1  # refused before anything was sent


def test_a_refused_address_sends_nothing() -> None:
    def never(request: httpx.Request) -> httpx.Response:
        raise AssertionError("nothing may be sent")

    async def body() -> None:
        await ModelProbe.open(
            "http://gpu.example.com:8080",
            trust="private",
            resolver=PUBLIC,
            transport=httpx.MockTransport(never),
        )

    assert refused(body()).net_code is NetErrorCode.BLOCKED


def test_a_lookup_that_hangs_is_a_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    async def hangs(host: str) -> Sequence[str]:
        await asyncio.sleep(5)
        return ["104.16.0.1"]

    monkeypatch.setattr(model_probe, "LIST_DEADLINE_S", 0.01)

    async def body() -> None:
        await ModelProbe.open("https://llm.example.com", trust="cloud", resolver=hangs)

    assert refused(body()).net_code is NetErrorCode.TIMEOUT


# ---------------------------------------------------------------- the fixed requests


def test_the_models_list_goes_to_the_pinned_number_with_the_name_and_both_secrets() -> None:
    seen: list[httpx.Request] = []
    payload = {
        "data": [
            {"id": "gemma", "max_model_len": 32768},
            {"id": "gemma"},  # once only
            {"id": "bad\nname"},
            {"id": 7},
            "not an item",
            {"id": "qwen", "max_model_len": True},
        ]
    }
    listing = ask(
        "https://llm.example.com",
        json_answer(payload, seen),
        lambda p: p.models(),
        access=_token,
        key=_key,
    )
    assert listing.names == ("gemma", "qwen")
    assert listing.contexts == {"gemma": 32768}
    (request,) = seen
    assert request.method == "GET"
    assert str(request.url) == "https://104.16.0.1/v1/models"  # httpx drops the default port
    assert request.headers["Host"] == "llm.example.com"
    assert request.extensions["sni_hostname"] == "llm.example.com"
    assert request.headers["Authorization"] == f"Bearer {FAKE_KEY}"
    assert request.headers["CF-Access-Client-Id"] == FAKE_ID
    assert request.headers["CF-Access-Client-Secret"] == FAKE_SECRET


def test_the_models_list_is_capped_at_a_hundred_names() -> None:
    payload = {"data": [{"id": f"m{i}"} for i in range(150)]}
    listing = ask("https://llm.example.com", json_answer(payload), lambda p: p.models())
    assert len(listing.names) == 100


def test_a_models_answer_without_data_is_bad() -> None:
    def question(p: ModelProbe) -> Coroutine[Any, Any, object]:
        return p.models()

    with pytest.raises(NetError) as caught:
        ask("https://llm.example.com", json_answer({"object": "list"}), question)
    assert caught.value.net_code is NetErrorCode.BAD_RESPONSE


def test_context_for_reads_vllms_length() -> None:
    assert ModelList(("a", "b"), {"a": 4096}).context_for("a") == 4096
    assert ModelList(("a",), {"a": 4096}).context_for("other-name") == 4096  # the only model offered
    assert ModelList(("a", "b"), {"a": 4096}).context_for("b") is None
    assert ModelList((), {}).context_for("a") is None


@pytest.mark.parametrize(
    ("payload", "context"),
    [
        ({"n_ctx": 16384}, 16384),
        ({"default_generation_settings": {"n_ctx": 8192}}, 8192),
        ({"default_generation_settings": "odd"}, None),
        ({"n_ctx": True}, None),
        ({"n_ctx": 0}, None),
        ({"n_ctx": 10**9}, None),
        ({}, None),
    ],
)
def test_llama_cpp_props(payload: object, context: int | None) -> None:
    seen: list[httpx.Request] = []
    assert (
        ask("http://gpu.lan:8080", json_answer(payload, seen), lambda p: p.props_context(), resolver=LAN)
        == context
    )
    (request,) = seen
    assert str(request.url) == "http://192.168.1.20:8080/props"
    assert request.headers["Host"] == "gpu.lan:8080"
    assert "sni_hostname" not in request.extensions  # plain http: no TLS


@pytest.mark.parametrize(
    ("payload", "context"),
    [
        ({"model_info": {"general.architecture": "qwen3", "qwen3.context_length": 40960}}, 40960),
        ({"model_info": {"llama.context_length": "big", "other.context_length": 8192}}, 8192),
        ({"model_info": {"general.architecture": "x"}}, None),
        ({"model_info": "odd"}, None),
        ({}, None),
    ],
)
def test_ollama_show(payload: object, context: int | None) -> None:
    seen: list[httpx.Request] = []
    found = ask(
        "http://ollama:11434",
        json_answer(payload, seen),
        lambda p: p.ollama_context("qwen3:8b"),
        resolver=LAN,
    )
    assert found == context
    (request,) = seen
    assert (request.method, request.url.path) == ("POST", "/api/show")
    assert json.loads(request.content) == {"model": "qwen3:8b"}


def test_the_tiny_completion_sends_fixed_words_and_keeps_only_the_models_name() -> None:
    seen: list[httpx.Request] = []
    payload = {"model": "gemma-4-e4b", "choices": [{"message": {"role": "assistant", "content": "ready"}}]}
    answered = ask("https://llm.example.com", json_answer(payload, seen), lambda p: p.complete("local"))
    assert answered == "gemma-4-e4b"
    body = json.loads(seen[0].content)
    assert body == {
        "model": "local",
        "messages": [{"role": "user", "content": READY_PROMPT}],
        "max_tokens": READY_MAX_TOKENS,
        "temperature": 0,
        "stream": False,
    }


def test_openais_own_api_is_asked_with_its_newer_limit_and_no_temperature() -> None:
    seen: list[httpx.Request] = []
    payload = {"model": "gpt-model-2026", "choices": [{"message": {"role": "assistant", "content": ""}}]}
    answered = ask(
        "https://api.openai.com",
        json_answer(payload, seen),
        lambda p: p.complete("gpt-model"),
        trust="cloud",
        key=_key,
    )
    assert answered == "gpt-model-2026"
    body = json.loads(seen[0].content)
    assert body == {
        "model": "gpt-model",
        "messages": [{"role": "user", "content": READY_PROMPT}],
        "max_completion_tokens": READY_MAX_TOKENS,
        "stream": False,
    }


@pytest.mark.parametrize("payload", [{"choices": []}, {"choices": [{"text": "x"}]}, {"choices": "x"}])
def test_a_completion_without_a_message_is_bad(payload: object) -> None:
    def question(p: ModelProbe) -> Coroutine[Any, Any, object]:
        return p.complete("local")

    with pytest.raises(NetError) as caught:
        ask("https://llm.example.com", json_answer(payload), question)
    assert caught.value.net_code is NetErrorCode.BAD_RESPONSE


def test_a_completion_without_a_usable_model_name_answers_none() -> None:
    payload = {"model": "x\u0007y", "choices": [{"message": {"content": "ready"}}]}
    assert ask("https://llm.example.com", json_answer(payload), lambda p: p.complete("local")) is None


def test_the_embed_probe_reads_the_length_of_one_meaning() -> None:
    seen: list[httpx.Request] = []
    payload = {"data": [{"index": 0, "embedding": [0.1] * 768}]}
    assert ask("https://llm.example.com", json_answer(payload, seen), lambda p: p.embed_size("local")) == 768
    assert json.loads(seen[0].content) == {"model": "local", "input": ["ready"]}


@pytest.mark.parametrize(
    "payload",
    [
        {"data": []},
        {"data": [{"embedding": []}]},
        {"data": [{"embedding": [1.0, "x"]}]},
        {"data": [{"embedding": [True]}]},
        {"data": ["odd"]},
    ],
)
def test_a_bad_meaning_is_refused(payload: object) -> None:
    def question(p: ModelProbe) -> Coroutine[Any, Any, object]:
        return p.embed_size("local")

    with pytest.raises(NetError) as caught:
        ask("https://llm.example.com", json_answer(payload), question)
    assert caught.value.net_code is NetErrorCode.BAD_RESPONSE


def test_the_search_probe_carries_only_the_access_token() -> None:
    seen: list[httpx.Request] = []
    payload = {"results": [{"url": "https://example.com"}, {"url": "https://example.org"}]}
    count = ask(
        "https://llm.example.com", json_answer(payload, seen), lambda p: p.search(), access=_token, key=_key
    )
    assert count == 2
    (request,) = seen
    assert request.url.path == "/search"
    assert dict(request.url.params) == {"q": "test", "format": "json"}
    assert "Authorization" not in request.headers
    assert request.headers["CF-Access-Client-Id"] == FAKE_ID


def test_a_search_without_results_is_bad() -> None:
    def question(p: ModelProbe) -> Coroutine[Any, Any, object]:
        return p.search()

    with pytest.raises(NetError) as caught:
        ask("https://search.example.com", json_answer({"answers": []}), question)
    assert caught.value.net_code is NetErrorCode.BAD_RESPONSE


def test_an_ip_number_over_https_is_not_sent_as_a_tls_name() -> None:
    seen: list[httpx.Request] = []
    ask(
        "https://192.168.1.20:8443",
        json_answer({"n_ctx": 9000}, seen),
        lambda p: p.props_context(),
        resolver=LAN,
    )
    assert "sni_hostname" not in seen[0].extensions
    assert str(seen[0].url) == "https://192.168.1.20:8443/props"


# ---------------------------------------------------------------- failures: codes and statuses, never bodies


def _failure(handler: Handler, **kw: Any) -> NetError:
    def question(p: ModelProbe) -> Coroutine[Any, Any, object]:
        return p.models()

    with pytest.raises(NetError) as caught:
        ask("https://llm.example.com", handler, question, **kw)
    assert CANARY not in str(caught.value)
    return caught.value


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (302, NetErrorCode.BLOCKED),
        (401, NetErrorCode.AUTH),
        (403, NetErrorCode.AUTH),
        (404, NetErrorCode.CLIENT_ERROR),
        (500, NetErrorCode.CLIENT_ERROR),
    ],
)
def test_a_status_other_than_200_is_a_code_and_status_only(status: int, code: NetErrorCode) -> None:
    error = _failure(lambda r: httpx.Response(status, text=CANARY, headers={"Location": "http://10.0.0.1/"}))
    assert (error.net_code, error.status) == (code, status)


def test_an_answer_over_the_cap_is_refused() -> None:
    big = b'{"data": [], "pad": "' + b"x" * (1024 * 1024 + 10) + b'"}'
    assert _failure(lambda r: httpx.Response(200, content=big)).net_code is NetErrorCode.TOO_LARGE


def test_an_answer_that_is_not_json_is_refused_without_quoting_it() -> None:
    assert _failure(lambda r: httpx.Response(200, text=CANARY)).net_code is NetErrorCode.BAD_RESPONSE


def test_absurdly_nested_json_is_refused() -> None:
    deep = "[" * 100_000 + "]" * 100_000
    assert _failure(lambda r: httpx.Response(200, text=deep)).net_code is NetErrorCode.BAD_RESPONSE


@pytest.mark.parametrize(
    ("raised", "code"),
    [
        (httpx.ReadTimeout("slow"), NetErrorCode.TIMEOUT),
        (httpx.ConnectError("down"), NetErrorCode.UNAVAILABLE),
        (httpx.DecodingError("corrupt"), NetErrorCode.BAD_RESPONSE),
    ],
)
def test_transport_failures_are_codes(raised: Exception, code: NetErrorCode) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise raised

    assert _failure(handler).net_code is code


def test_a_host_that_moves_to_the_other_side_is_refused_before_the_request() -> None:
    calls: list[str] = []

    async def rebinding(host: str) -> Sequence[str]:
        calls.append(host)
        return ["104.16.0.1"] if len(calls) == 1 else ["10.0.0.1"]

    def never(request: httpx.Request) -> httpx.Response:
        raise AssertionError("nothing may be sent once the host moved")

    error = _failure(never, resolver=rebinding)
    assert error.net_code is NetErrorCode.BLOCKED
    assert error.status is None


def test_a_secret_that_cannot_be_opened_stops_the_request_as_auth() -> None:
    def never(request: httpx.Request) -> httpx.Response:
        raise AssertionError("nothing may be sent without the secret")

    assert _failure(never, key=_unopened).net_code is NetErrorCode.AUTH

    async def no_token() -> SimpleNamespace:
        raise SourceError(SourceErrorCode.AUTH, "no vault")

    assert _failure(never, access=no_token).net_code is NetErrorCode.AUTH


def test_names_a_host_gave_are_checked() -> None:
    assert clean_name("qwen3:8b") == "qwen3:8b"
    assert clean_name("") is None
    assert clean_name("x" * 201) is None
    assert clean_name("a\tb") is None
    assert clean_name(42) is None


def test_the_probe_names_its_host_for_log_lines() -> None:
    assert ask("https://llm.example.com", json_answer({}), _host) == "llm.example.com"


async def _host(probe: ModelProbe) -> str:
    return probe.host


def test_a_checked_address_is_frozen() -> None:
    address = CheckedAddress("https", "llm.example.com", 443, "private", carries_key=False)
    with pytest.raises(AttributeError):
        address.port = 8443  # type: ignore[misc]  # proving it is frozen
