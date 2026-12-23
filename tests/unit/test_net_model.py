"""The model client: loopback http or allowlisted https, one POST, no retries (ADR-024).

No real network and no real model: every request goes to an ``httpx.MockTransport`` handler.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.net import ModelClient, NetError, NetErrorCode, check_model_url
from agentzaaheen.core.net.model import MAX_EMBED_BYTES, MAX_EMBED_NUMBERS, MAX_EMBED_TEXTS
from agentzaaheen.core.sdk import SourceError, SourceErrorCode

LOCAL = "http://127.0.0.1:8766"
SERVER = "models.example.com"
FAKE_KEY = "mdl_" + "k" * 24  # built here, never a real key
QUESTION = [{"role": "user", "content": "How is revenue?"}]

Handler = Callable[[httpx.Request], httpx.Response]


def answer(text: str) -> Handler:
    return lambda request: httpx.Response(
        200, json={"choices": [{"message": {"role": "assistant", "content": text}}]}
    )


def ask(handler: Handler, base: str = LOCAL, model: str = "local", **kw: object) -> str:
    async def body() -> str:
        async with ModelClient(base, model=model, transport=httpx.MockTransport(handler), **kw) as c:  # type: ignore[arg-type]  # test helper passes known kwargs
            return await c.chat(QUESTION, max_tokens=64, temperature=0.2)

    return asyncio.run(body())


def failure(handler: Handler, **kw: object) -> NetError:
    with pytest.raises(NetError) as caught:
        ask(handler, **kw)  # type: ignore[arg-type]  # test helper passes known kwargs
    return caught.value


# ---------------------------------------------------------------- the happy path


def test_posts_one_chat_request_and_returns_the_text() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer("Revenue is steady.")(request)

    assert ask(handler) == "Revenue is steady."
    assert len(seen) == 1
    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == "http://127.0.0.1:8766/v1/chat/completions"
    assert "authorization" not in request.headers
    assert json.loads(request.content) == {
        "model": "local",
        "messages": QUESTION,
        "max_tokens": 64,
        "temperature": 0.2,
        "stream": True,  # so Cloudflare sees the answer start (and pings) within 100 s
        "stream_options": {"include_usage": True},  # the last piece says the tokens, so a run counts them
    }


def test_only_role_and_content_are_sent() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return answer("ok")(request)

    async def body() -> None:
        async with ModelClient(LOCAL, model="local", transport=httpx.MockTransport(handler)) as c:
            await c.chat([{"role": "user", "content": "hi", "name": "x"}], max_tokens=8, temperature=0.0)

    asyncio.run(body())
    assert seen[0]["messages"] == [{"role": "user", "content": "hi"}]


def test_an_allowlisted_https_server_gets_the_key() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer("ok")(request)

    ask(handler, base=f"https://{SERVER}", allowed_hosts=frozenset({SERVER}), api_key=SecretStr(FAKE_KEY))
    assert seen[0].url.host == SERVER
    assert seen[0].url.scheme == "https"
    assert seen[0].headers["Authorization"] == f"Bearer {FAKE_KEY}"


# ---------------------------------------------------------------- where it may go


@pytest.mark.parametrize(
    ("url", "cleaned"),
    [
        ("http://127.0.0.1:8766", "http://127.0.0.1:8766"),
        ("http://127.0.0.1:8766/", "http://127.0.0.1:8766"),
        (f"https://{SERVER}", f"https://{SERVER}"),
        (f"https://{SERVER.upper()}:443/", f"https://{SERVER}"),
    ],
)
def test_accepted_urls(url: str, cleaned: str) -> None:
    assert check_model_url(url, frozenset({SERVER})) == cleaned


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1",  # loopback needs an explicit port
        "http://localhost:8766",  # a name could be re-pointed; only the literal loopback address
        "http://10.0.0.5:8766",  # plain http off the machine
        f"http://{SERVER}:8766",
        "https://127.0.0.1:8766",  # https must be a named, allowlisted host
        "https://other.example.com",  # not on the allowlist
        f"https://{SERVER}:8443",  # odd port
        f"https://user:pw@{SERVER}",  # credentials in the url
        f"https://{SERVER}/v1",  # a path
        f"https://{SERVER}?x=1",  # a query
        f"ftp://{SERVER}",
    ],
)
def test_refused_urls(url: str) -> None:
    with pytest.raises(NetError) as caught:
        check_model_url(url, frozenset({SERVER}))
    assert caught.value.net_code is NetErrorCode.BLOCKED


def test_a_key_goes_over_plain_http_to_this_machine_only() -> None:
    # Loopback never leaves the machine: our server's own llama-servers answer only calls with the key.
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer("ok")(request)

    assert ask(handler, api_key=SecretStr(FAKE_KEY)) == "ok"
    assert str(seen[0].url) == "http://127.0.0.1:8766/v1/chat/completions"
    assert seen[0].headers["Authorization"] == f"Bearer {FAKE_KEY}"


# ---------------------------------------------------------------- failures


def test_a_redirect_is_refused_not_followed() -> None:
    error = failure(lambda r: httpx.Response(302, headers={"Location": "https://evil.example/"}))
    assert error.net_code is NetErrorCode.BLOCKED
    assert error.status == 302


def test_a_server_error_is_not_retried() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503)

    error = failure(handler)
    assert calls == [1]
    assert error.net_code is NetErrorCode.CLIENT_ERROR
    assert error.status == 503
    assert error.operation == "POST /v1/chat/completions"
    assert (error.attempt, error.attempts) == (1, 1)


SCHEMA = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}


def ask_json(handler: Handler) -> str:
    async def body() -> str:
        async with ModelClient(LOCAL, model="local", transport=httpx.MockTransport(handler)) as c:
            return await c.chat_json(QUESTION, SCHEMA, max_tokens=64, temperature=0.2)

    return asyncio.run(body())


def test_a_server_is_held_to_the_answers_schema() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return answer('{"n": 1}')(request)

    assert ask_json(handler) == '{"n": 1}'
    (sent,) = seen
    assert sent["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "answer", "strict": True, "schema": SCHEMA},
    }
    assert sent["messages"] == QUESTION


@pytest.mark.parametrize("status", [400, 422])
def test_a_server_that_does_not_know_schemas_is_asked_once_more_without(status: int) -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(status) if "response_format" in seen[-1] else answer("plain")(request)

    assert ask_json(handler) == "plain"
    assert [("response_format" in body) for body in seen] == [True, False]


def test_any_other_refusal_of_a_schema_request_is_not_asked_again() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503)

    with pytest.raises(NetError):
        ask_json(handler)
    assert calls == [1]


def test_a_refused_key_is_an_auth_error() -> None:
    error = failure(
        lambda r: httpx.Response(401),
        base=f"https://{SERVER}",
        allowed_hosts=frozenset({SERVER}),
        api_key=SecretStr(FAKE_KEY),
    )
    assert error.net_code is NetErrorCode.AUTH
    assert FAKE_KEY not in str(error)


def test_a_timeout_says_so() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    assert failure(handler).net_code is NetErrorCode.TIMEOUT


def test_a_server_that_is_not_running_is_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    assert failure(handler).net_code is NetErrorCode.UNAVAILABLE


def test_an_oversized_answer_is_refused() -> None:
    error = failure(answer("x" * 2000), max_response_bytes=1000)
    assert error.net_code is NetErrorCode.TOO_LARGE


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"choices": []},
        {"choices": ["text"]},
        {"choices": [{"message": {"content": None}}]},
        {"choices": [{"text": "old completion shape"}]},
    ],
)
def test_an_answer_without_message_text_is_a_bad_response(payload: object) -> None:
    error = failure(lambda r: httpx.Response(200, json=payload))
    assert error.net_code is NetErrorCode.BAD_RESPONSE


def test_a_failure_never_carries_the_prompt_or_answer() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not json: How is revenue?")

    error = failure(handler)
    assert "How is revenue" not in str(error)
    assert "How is revenue" not in repr(error.args)


# ---------------------------------------------------------------- streamed answers


def sse(*events: object, done: bool = True) -> bytes:
    """A stream as llama.cpp sends it: a ping while it reads the prompt, then one ``data:`` line per piece."""
    lines = [":", ""]  # the 30-second ping, then the blank line that ends it
    for event in events:
        lines += [f"data: {json.dumps(event)}", ""]
    if done:
        lines += ["data: [DONE]", ""]
    return ("\n".join(lines) + "\n").encode()


def piece(text: str) -> dict[str, object]:
    return {"choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]}


ROLE = {"choices": [{"index": 0, "delta": {"role": "assistant", "content": None}}]}
FINISH = {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
PROGRESS = {"choices": [], "prompt_progress": {"total": 900, "cache": 0, "processed": 512, "time_ms": 15000}}


class Chunks(httpx.AsyncByteStream):
    """``body`` arriving ``size`` bytes at a time, as a network may cut it."""

    def __init__(self, body: bytes, size: int) -> None:
        self._body, self._size = body, size

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for i in range(0, len(self._body), self._size):
            yield self._body[i : i + self._size]


def event_stream(stream: httpx.AsyncByteStream) -> httpx.Response:
    return httpx.Response(200, headers={"Content-Type": "text/event-stream; charset=utf-8"}, stream=stream)


def streamed(body: bytes, chunk: int | None = None) -> Handler:
    """Answer with ``body`` as an event stream, in ``chunk``-byte pieces (default: all at once)."""
    return lambda request: event_stream(Chunks(body, chunk or len(body)))


def test_a_streamed_answer_is_joined_into_one_text() -> None:
    body = sse(ROLE, PROGRESS, piece("Revenue "), piece("is "), piece("steady."), FINISH)
    assert ask(streamed(body)) == "Revenue is steady."


@pytest.mark.parametrize("chunk", [1, 3, 7, 64])
def test_pieces_split_anywhere_by_the_network_still_join_correctly(chunk: int) -> None:
    body = sse(ROLE, piece("Ventes "), piece("été — "), piece("مرحبا"), FINISH)  # multi-byte letters too
    assert ask(streamed(body, chunk)) == "Ventes été — مرحبا"


def test_windows_line_ends_are_read_the_same() -> None:
    body = sse(piece("ok"), FINISH).replace(b"\n", b"\r\n")
    assert ask(streamed(body)) == "ok"


def test_reasoning_pieces_are_not_part_of_the_answer() -> None:
    thinking = {"choices": [{"index": 0, "delta": {"reasoning_content": "secret plan"}}]}
    assert ask(streamed(sse(thinking, piece("Answer."), FINISH))) == "Answer."


def test_a_stream_cut_off_before_done_is_refused_not_half_used() -> None:
    error = failure(streamed(sse(piece("Revenue is "), done=False)))
    assert error.net_code is NetErrorCode.BAD_RESPONSE
    assert "Revenue" not in str(error)


def test_an_error_inside_the_stream_is_a_server_error() -> None:
    oops = {"error": {"code": 500, "message": "context full: How is revenue?", "type": "server_error"}}
    error = failure(streamed(sse(piece("Rev"), oops)))
    assert error.net_code is NetErrorCode.SERVER_ERROR
    assert "How is revenue" not in str(error)


BROKEN_UTF8 = b"\xc3\x28"


@pytest.mark.parametrize("line", [b"data: not json", b"data: [1, 2]", b"data: " + BROKEN_UTF8])
def test_a_garbled_piece_is_a_bad_response(line: bytes) -> None:
    body = sse(piece("ok")).replace(b"data: [DONE]", line + b"\n\ndata: [DONE]")
    assert failure(streamed(body)).net_code is NetErrorCode.BAD_RESPONSE


def test_an_oversized_stream_is_refused_as_it_arrives() -> None:
    body = sse(*[piece("x" * 100) for _ in range(30)], FINISH)
    error = failure(streamed(body, chunk=50), max_response_bytes=1000)
    assert error.net_code is NetErrorCode.TOO_LARGE


def test_the_whole_call_has_one_deadline_even_while_pings_keep_arriving() -> None:
    class Pings(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            while True:  # a server that pings for ever and never answers
                yield b":\n\n"
                await asyncio.sleep(0.01)

    assert failure(lambda request: event_stream(Pings()), timeout_s=0.2).net_code is NetErrorCode.TIMEOUT


# ---------------------------------------------------------------- our server, behind Cloudflare Access

TOKEN_ID = "0" * 32 + ".access"  # built here, never a real token
TOKEN_SECRET = "f" * 64


@dataclass(frozen=True)
class Token:
    client_id: str
    client_secret: SecretStr


def tokens(*secrets: str) -> tuple[Callable[[], Awaitable[Token]], list[int]]:
    """A token source that hands out ``secrets`` in turn and counts how often it was opened."""
    opened: list[int] = []

    async def source() -> Token:
        opened.append(1)
        return Token(TOKEN_ID, SecretStr(secrets[min(len(opened), len(secrets)) - 1]))

    return source, opened


def test_the_server_token_is_opened_for_each_call_and_sent_as_cloudflares_two_headers() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer("ok")(request)

    source, opened = tokens(TOKEN_SECRET, "e" * 64)

    async def body() -> None:
        async with ModelClient(
            f"https://{SERVER}",
            model="local",
            allowed_hosts=frozenset({SERVER}),
            access=source,
            transport=httpx.MockTransport(handler),
        ) as c:
            for _ in range(2):
                await c.chat(QUESTION, max_tokens=64, temperature=0.2)

    asyncio.run(body())
    assert len(opened) == 2  # once per call: a replaced token is used at once
    assert [r.headers["CF-Access-Client-Id"] for r in seen] == [TOKEN_ID, TOKEN_ID]
    assert [r.headers["CF-Access-Client-Secret"] for r in seen] == [TOKEN_SECRET, "e" * 64]
    assert "Authorization" not in seen[0].headers


def test_without_a_token_source_no_access_headers_are_sent() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer("ok")(request)

    ask(handler)
    assert "CF-Access-Client-Id" not in seen[0].headers
    assert "CF-Access-Client-Secret" not in seen[0].headers


def test_a_token_that_cannot_be_opened_sends_nothing_and_is_an_auth_error() -> None:
    seen: list[httpx.Request] = []

    async def locked() -> Token:
        raise SourceError(SourceErrorCode.AUTH, "no token saved", detail_code="credential.missing")

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer("ok")(request)

    caught = failure(handler, base=f"https://{SERVER}", allowed_hosts=frozenset({SERVER}), access=locked)
    assert caught.net_code is NetErrorCode.AUTH
    assert seen == []


def test_the_server_token_is_never_sent_over_plain_http() -> None:
    source, opened = tokens(TOKEN_SECRET)
    with pytest.raises(NetError) as caught:
        ModelClient(LOCAL, model="local", access=source)
    assert caught.value.net_code is NetErrorCode.BLOCKED
    assert opened == []


def test_cloudflares_login_redirect_is_refused_not_followed() -> None:
    def login(_: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://spring-river-c250.cloudflareaccess.com/"})

    source, _ = tokens(TOKEN_SECRET)
    caught = failure(login, base=f"https://{SERVER}", allowed_hosts=frozenset({SERVER}), access=source)
    assert caught.net_code is NetErrorCode.BLOCKED
    assert caught.status == 302
    assert TOKEN_SECRET not in str(caught)


# ---------------------------------------------------------------- the server model's own key (F10 slice 6)

MODEL_KEY = "a1" * 32  # built here, never the real one


def model_keys(*keys: str) -> tuple[Callable[[], Awaitable[SecretStr]], list[int]]:
    """A key source that hands out ``keys`` in turn and counts how often it was opened."""
    opened: list[int] = []

    async def source() -> SecretStr:
        opened.append(1)
        return SecretStr(keys[min(len(opened), len(keys)) - 1])

    return source, opened


def test_the_model_key_and_the_token_are_opened_for_each_call_and_both_sent() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer("ok")(request)

    token, _ = tokens(TOKEN_SECRET)
    key, opened = model_keys(MODEL_KEY, "b2" * 32)

    async def body() -> None:
        async with ModelClient(
            f"https://{SERVER}",
            model="local",
            allowed_hosts=frozenset({SERVER}),
            access=token,
            model_key=key,
            transport=httpx.MockTransport(handler),
        ) as c:
            for _ in range(2):
                await c.chat(QUESTION, max_tokens=64, temperature=0.2)

    asyncio.run(body())
    assert len(opened) == 2  # once per call: a replaced key is used at once
    assert [r.headers["Authorization"] for r in seen] == [f"Bearer {MODEL_KEY}", f"Bearer {'b2' * 32}"]
    assert [r.headers["CF-Access-Client-Secret"] for r in seen] == [TOKEN_SECRET, TOKEN_SECRET]


def test_a_model_key_that_cannot_be_opened_sends_nothing_and_is_an_auth_error() -> None:
    seen: list[httpx.Request] = []

    async def locked() -> SecretStr:
        raise SourceError(SourceErrorCode.AUTH, "no key saved", detail_code="credential.missing")

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer("ok")(request)

    token, _ = tokens(TOKEN_SECRET)
    caught = failure(
        handler, base=f"https://{SERVER}", allowed_hosts=frozenset({SERVER}), access=token, model_key=locked
    )
    assert caught.net_code is NetErrorCode.AUTH
    assert "model key" in str(caught)
    assert seen == []


def test_the_model_key_goes_to_this_machines_own_model_for_each_call() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer("ok")(request)

    key, opened = model_keys(MODEL_KEY)
    assert ask(handler, model_key=key) == "ok"
    assert len(opened) == 1
    assert seen[0].url.scheme == "http"
    assert seen[0].url.host == "127.0.0.1"
    assert seen[0].headers["Authorization"] == f"Bearer {MODEL_KEY}"
    assert "CF-Access-Client-Secret" not in seen[0].headers


def test_the_server_token_is_refused_over_plain_http_even_with_the_model_key() -> None:
    key, opened_keys = model_keys(MODEL_KEY)
    token, opened_tokens = tokens(TOKEN_SECRET)
    with pytest.raises(NetError) as caught:
        ModelClient(LOCAL, model="local", access=token, model_key=key)
    assert caught.value.net_code is NetErrorCode.BLOCKED
    assert opened_keys == opened_tokens == []


# ---------------------------------------------------------------- this machine from inside Docker (§6)

DOCKER_HOST = "http://host.docker.internal:8766"
GATEWAY = "172.18.0.1"  # the bundle network's gateway, as /proc/net/route gives it


def looks_up(*numbers: str) -> Callable[[str], Awaitable[list[str]]]:
    async def resolver(host: str) -> list[str]:
        assert host == "host.docker.internal"
        return list(numbers)

    return resolver


def test_host_docker_internal_is_accepted_only_when_the_gateway_is_known() -> None:
    assert check_model_url(DOCKER_HOST, frozenset(), gateway=GATEWAY) == DOCKER_HOST
    assert check_model_url("http://HOST.docker.internal:8766/", frozenset(), gateway=GATEWAY) == DOCKER_HOST
    for url, gateway in (
        (DOCKER_HOST, None),  # Windows, macOS, not in a container
        ("http://host.docker.internal", GATEWAY),  # needs an explicit port
        ("http://docker.internal:8766", GATEWAY),
        (f"http://{GATEWAY}:8766", GATEWAY),  # the number itself: only through the name
        ("http://host.docker.internal:port", GATEWAY),
    ):
        with pytest.raises(NetError) as caught:
            check_model_url(url, frozenset(), gateway=gateway)
        assert caught.value.net_code is NetErrorCode.BLOCKED


def test_the_key_goes_to_the_gateway_number_itself() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer("ok")(request)

    key, opened = model_keys(MODEL_KEY)
    here = looks_up(GATEWAY)
    assert ask(handler, base=DOCKER_HOST, model_key=key, gateway=lambda: GATEWAY, resolver=here) == "ok"
    assert str(seen[0].url) == f"http://{GATEWAY}:8766/v1/chat/completions"
    assert seen[0].headers["Authorization"] == f"Bearer {MODEL_KEY}"
    assert len(opened) == 1


@pytest.mark.parametrize(
    "numbers",
    [
        ("172.17.0.1",),  # Linux's host-gateway (docker0) without AGENTZAAHEEN_HOST_GATEWAY
        ("192.168.65.254",),  # Docker Desktop's own host: not the container's gateway
        (GATEWAY, "192.168.1.20"),  # one answer elsewhere
        (),
    ],
)
def test_nothing_is_sent_when_the_name_is_not_the_gateway(numbers: tuple[str, ...]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("nothing may be sent")

    key, opened = model_keys(MODEL_KEY)
    caught = failure(
        handler, base=DOCKER_HOST, model_key=key, gateway=lambda: GATEWAY, resolver=looks_up(*numbers)
    )
    assert caught.net_code is NetErrorCode.BLOCKED
    assert "not the machine this container runs on" in str(caught)
    assert opened == []  # the key is not even opened


def test_a_name_that_cannot_be_looked_up_sends_nothing() -> None:
    async def missing(host: str) -> list[str]:
        raise OSError("no such name")

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("nothing may be sent")

    caught = failure(handler, base=DOCKER_HOST, gateway=lambda: GATEWAY, resolver=missing)
    assert caught.net_code is NetErrorCode.UNAVAILABLE


def test_host_docker_internal_is_refused_with_no_gateway_and_never_takes_the_token() -> None:
    key, opened_keys = model_keys(MODEL_KEY)
    token, opened_tokens = tokens(TOKEN_SECRET)
    with pytest.raises(NetError) as caught:
        ModelClient(DOCKER_HOST, model="local", model_key=key, gateway=lambda: None)
    assert caught.value.net_code is NetErrorCode.BLOCKED
    with pytest.raises(NetError) as caught:
        ModelClient(DOCKER_HOST, model="local", access=token, gateway=lambda: GATEWAY)
    assert caught.value.net_code is NetErrorCode.BLOCKED
    assert "access token" in str(caught.value)
    assert opened_keys == opened_tokens == []


def test_searxng_on_this_machine_is_asked_at_the_gateway_number() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"results": [{"url": "https://example.com/", "title": "t"}]})

    async def body() -> list[str]:
        async with ModelClient(
            "http://host.docker.internal:8768",
            model="searxng",
            transport=httpx.MockTransport(handler),
            gateway=lambda: GATEWAY,
            resolver=looks_up(GATEWAY),
        ) as c:
            return [r.url for r in await c.search("status pages")]

    assert asyncio.run(body()) == ["https://example.com/"]
    assert (seen[0].url.host, seen[0].url.port, seen[0].url.path) == (GATEWAY, 8768, "/search")


def test_the_model_key_comes_from_one_place_only() -> None:
    key, _ = model_keys(MODEL_KEY)
    with pytest.raises(NetError) as caught:
        ModelClient(
            f"https://{SERVER}",
            model="local",
            allowed_hosts=frozenset({SERVER}),
            api_key=SecretStr(FAKE_KEY),
            model_key=key,
        )
    assert caught.value.net_code is NetErrorCode.BLOCKED


def test_a_refused_model_key_is_an_auth_error_that_never_carries_the_key() -> None:
    token, _ = tokens(TOKEN_SECRET)
    key, _ = model_keys(MODEL_KEY)
    caught = failure(
        lambda _: httpx.Response(401, json={"error": {"message": "Invalid API Key"}}),
        base=f"https://{SERVER}",
        allowed_hosts=frozenset({SERVER}),
        access=token,
        model_key=key,
    )
    assert caught.net_code is NetErrorCode.AUTH
    assert MODEL_KEY not in str(caught)


# ---------------------------------------------------------------- meanings (F12 slice 3)


def meanings(*vectors: object, order: list[int] | None = None) -> Handler:
    """An embeddings answer holding ``vectors`` (in ``order`` of their index, if given)."""
    items = [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vectors)]
    if order is not None:
        items = [items[i] for i in order]
    return lambda request: httpx.Response(200, json={"object": "list", "data": items})


def embed(
    handler: Handler, texts: list[str], base: str = LOCAL, model: str = "local", **kw: object
) -> list[list[float]]:
    async def body() -> list[list[float]]:
        async with ModelClient(base, model=model, transport=httpx.MockTransport(handler), **kw) as c:  # type: ignore[arg-type]  # test helper passes known kwargs
            return await c.embed(texts)

    return asyncio.run(body())


def embed_failure(handler: Handler, texts: list[str] | None = None) -> NetError:
    with pytest.raises(NetError) as caught:
        embed(handler, texts if texts is not None else ["a", "b"])
    return caught.value


def test_meanings_are_asked_in_one_plain_post_and_come_back_in_the_order_asked() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return meanings([1, 0], [0.5, 0.25], order=[1, 0])(request)

    assert embed(handler, ["first", "second"]) == [[1.0, 0.0], [0.5, 0.25]]
    assert len(seen) == 1
    assert str(seen[0].url) == "http://127.0.0.1:8766/v1/embeddings"
    assert json.loads(seen[0].content) == {"model": "local", "input": ["first", "second"]}
    assert "stream" not in json.loads(seen[0].content)


# ---------------------------------------------------------------- the host's own model name (ADR-046)


@pytest.mark.parametrize("name", ["qwen3:8b", "Qwen/Qwen3-8B", "local", "x" * 200])
def test_chat_and_meaning_send_the_host_s_own_model_name(name: str) -> None:
    bodies: list[dict[str, object]] = []

    def chat(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return answer("ok")(request)

    def meaning(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return meanings([1.0])(request)

    assert ask(chat, model=name) == "ok"
    assert embed(meaning, ["a"], model=name) == [[1.0]]
    assert [b["model"] for b in bodies] == [name, name]


@pytest.mark.parametrize("bad", ["", "x" * 201, "bad\nname", "tab\tname", "nul\x00"])
def test_a_model_name_that_is_empty_too_long_or_has_control_characters_is_refused(bad: str) -> None:
    with pytest.raises(NetError) as caught:
        ModelClient(LOCAL, model=bad)
    assert caught.value.net_code is NetErrorCode.BLOCKED
    assert bad not in str(caught.value) or bad == ""


def test_meanings_carry_the_server_token_and_the_model_key_like_a_chat() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return meanings([1.0])(request)

    token, _ = tokens(TOKEN_SECRET)
    key, opened = model_keys(MODEL_KEY)
    embed(handler, ["q"], f"https://{SERVER}", allowed_hosts=frozenset({SERVER}), access=token, model_key=key)
    assert seen[0].headers["Authorization"] == f"Bearer {MODEL_KEY}"
    assert seen[0].headers["CF-Access-Client-Secret"] == TOKEN_SECRET
    assert str(seen[0].url) == f"https://{SERVER}/v1/embeddings"
    assert len(opened) == 1


def test_meanings_carry_the_model_key_to_this_machines_meaning_model() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return meanings([1.0])(request)

    key, opened = model_keys(MODEL_KEY)
    assert embed(handler, ["q"], "http://127.0.0.1:8767", model_key=key) == [[1.0]]
    assert str(seen[0].url) == "http://127.0.0.1:8767/v1/embeddings"
    assert seen[0].headers["Authorization"] == f"Bearer {MODEL_KEY}"
    assert len(opened) == 1


@pytest.mark.parametrize("count", [0, 33])
def test_a_meaning_request_holds_one_to_32_texts_and_otherwise_sends_nothing(count: int) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return meanings([1.0])(request)

    caught = embed_failure(handler, ["x"] * count)
    assert caught.net_code is NetErrorCode.BLOCKED
    assert caught.operation == "POST /v1/embeddings"
    assert seen == []


@pytest.mark.parametrize(
    "payload",
    [
        {"data": [{"index": 0, "embedding": [1.0]}]},  # one meaning for two texts
        {"data": [{"index": 0, "embedding": [1.0]}, {"index": 0, "embedding": [1.0]}]},  # one place twice
        {"data": [{"index": 0, "embedding": [1.0]}, {"index": 2, "embedding": [1.0]}]},  # a place unasked
        {"data": [{"index": 0, "embedding": [1.0]}, {"index": True, "embedding": [1.0]}]},  # true is no place
        {"data": [{"index": 0, "embedding": [1.0]}, {"index": 1, "embedding": [1.0, 2.0]}]},  # two lengths
        {"data": [{"index": 0, "embedding": [1.0]}, {"index": 1, "embedding": ["1"]}]},  # text, not numbers
        {"data": [{"index": 0, "embedding": [1.0]}, {"index": 1, "embedding": [True]}]},
        {"data": [{"index": 0, "embedding": [1.0]}, {"index": 1, "embedding": []}]},
        {"data": [{"index": 0, "embedding": []}, {"index": 1, "embedding": []}]},  # empty, both
        {"data": [{"index": 0, "embedding": [1.0]}, "not an item"]},
        {"data": "not a list"},
        {"no": "data"},
    ],
)
def test_an_unusable_meaning_answer_is_a_bad_response(payload: object) -> None:
    caught = embed_failure(lambda request: httpx.Response(200, json=payload))
    assert caught.net_code is NetErrorCode.BAD_RESPONSE
    assert caught.operation == "POST /v1/embeddings"


def test_a_meaning_that_is_not_a_finite_number_is_refused() -> None:
    body = b'{"data": [{"index": 0, "embedding": [NaN]}, {"index": 1, "embedding": [1.0]}]}'
    caught = embed_failure(lambda request: httpx.Response(200, content=body))
    assert caught.net_code is NetErrorCode.BAD_RESPONSE


def test_meaning_failures_say_why_and_never_carry_the_texts() -> None:
    refused = embed_failure(lambda request: httpx.Response(401, text="secret passage"), ["secret passage"])
    assert refused.net_code is NetErrorCode.AUTH
    assert "secret passage" not in str(refused)
    redirected = embed_failure(lambda request: httpx.Response(302, headers={"Location": "https://x"}))
    assert redirected.net_code is NetErrorCode.BLOCKED
    big = embed_failure(lambda request: httpx.Response(200, content=b" " * (5 * 1024 * 1024)))
    assert big.net_code is NetErrorCode.TOO_LARGE


def test_a_meaning_server_that_is_not_running_or_too_slow_says_so() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    assert embed_failure(down).net_code is NetErrorCode.UNAVAILABLE
    assert embed_failure(slow).net_code is NetErrorCode.TIMEOUT


def test_a_meaning_of_up_to_2000_numbers_is_read_and_a_longer_one_refused() -> None:
    assert len(embed(meanings([0.5] * MAX_EMBED_NUMBERS), ["a"])[0]) == MAX_EMBED_NUMBERS
    long = [0.5] * (MAX_EMBED_NUMBERS + 1)
    assert embed_failure(meanings(long, long)).net_code is NetErrorCode.BAD_RESPONSE


def test_the_meaning_answer_cap_holds_32_meanings_of_2000_long_numbers() -> None:
    numbers = ", ".join(["-1.2345678901234567e-05"] * MAX_EMBED_NUMBERS)
    items = [
        f'{{"object": "embedding", "index": {i}, "embedding": [{numbers}]}}' for i in range(MAX_EMBED_TEXTS)
    ]
    body = '{"object": "list", "data": [' + ", ".join(items) + "]}"
    assert len(body.encode()) < MAX_EMBED_BYTES
