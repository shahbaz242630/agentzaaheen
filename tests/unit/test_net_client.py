"""The one outbound client: allowlist, https only, no redirects, size cap, retries (SECURITY NET-1).

No real network: every request goes to an ``httpx.MockTransport`` handler.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from dataclasses import replace

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.net import JsonClient, NetError, NetErrorCode, NetPolicy, check_base_url, check_path
from agentzaaheen.core.sdk import SourceError, SourceErrorCode

HOST = "api.example.com"
POLICY = NetPolicy(allowed_hosts=frozenset({HOST}), max_attempts=3, max_response_bytes=1000)
FAKE_KEY = "pdl_" + "k" * 24  # built here, never a real key

Handler = Callable[[httpx.Request], httpx.Response]


class Sleeps:
    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


def client(handler: Handler, sleeps: Sleeps | None = None, policy: NetPolicy = POLICY) -> JsonClient:
    return JsonClient(
        f"https://{HOST}",
        policy=policy,
        headers={"Paddle-Version": "1"},
        secret_headers={"Authorization": SecretStr(f"Bearer {FAKE_KEY}")},
        transport=httpx.MockTransport(handler),
        sleep=sleeps or Sleeps(),
        jitter=lambda: 1.0,
    )


def get(
    handler: Handler, path: str = "/things", params: dict[str, str] | None = None, **kw: object
) -> object:
    async def body() -> object:
        async with client(handler, **kw) as c:  # type: ignore[arg-type]  # test helper passes known kwargs
            return await c.get_json(path, params or {})

    return asyncio.run(body())


def ok(payload: object) -> Handler:
    return lambda request: httpx.Response(200, json=payload)


# ---------------------------------------------------------------- the happy path


def test_returns_the_json_object_and_sends_headers_and_params() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [1]})

    assert get(handler, params={"after": "x_1", "updated_at[GTE]": "2026-10-01T00:00:00Z"}) == {"data": [1]}
    request = seen[0]
    assert request.method == "GET"
    assert request.url.host == HOST
    assert request.url.path == "/things"
    assert request.url.params["updated_at[GTE]"] == "2026-10-01T00:00:00Z"
    assert request.headers["Authorization"] == f"Bearer {FAKE_KEY}"
    assert request.headers["Paddle-Version"] == "1"
    assert request.headers["Accept"] == "application/json"


def test_base_path_is_kept_and_trailing_slash_dropped() -> None:
    assert check_base_url(f"https://{HOST}/v2/", POLICY) == f"https://{HOST}/v2"
    assert check_base_url(f"https://{HOST.upper()}:443", POLICY) == f"https://{HOST}"


# ---------------------------------------------------------------- refused before anything is sent


@pytest.mark.parametrize(
    "url",
    [
        f"http://{HOST}",
        "https://evil.example.org",
        "https://169.254.169.254",
        "https://[::1]",
        f"https://user:pw@{HOST}",
        f"https://{HOST}?x=1",
        f"https://{HOST}#frag",
        f"https://{HOST}:8443",
        "https://",
    ],
)
def test_bad_base_urls_are_refused(url: str) -> None:
    with pytest.raises(NetError) as caught:
        check_base_url(url, POLICY)
    assert caught.value.net_code is NetErrorCode.BLOCKED
    assert caught.value.code is SourceErrorCode.REFUSED


@pytest.mark.parametrize(
    "path",
    [
        "things",
        "//evil.example.org/x",
        "/a/../b",
        "/a?b=1",
        "/a#b",
        "/a\\b",
        "/a b",
        "/@evil",
        "/x://y",
        "/" + "a" * 600,
    ],
)
def test_odd_paths_are_refused_without_a_request(path: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request may be sent for a refused path")

    with pytest.raises(NetError) as caught:
        get(handler, path=path)
    assert caught.value.net_code is NetErrorCode.BLOCKED
    with pytest.raises(NetError):
        check_path(path)


# ---------------------------------------------------------------- refused responses


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirects_are_never_followed(status: int) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(status, headers={"Location": "https://169.254.169.254/latest"})

    with pytest.raises(NetError) as caught:
        get(handler)
    assert caught.value.net_code is NetErrorCode.BLOCKED
    assert caught.value.status == status
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("status", "code", "sdk_code"),
    [
        (401, NetErrorCode.AUTH, SourceErrorCode.AUTH),
        (403, NetErrorCode.AUTH, SourceErrorCode.AUTH),
        (400, NetErrorCode.CLIENT_ERROR, SourceErrorCode.REFUSED),
        (404, NetErrorCode.CLIENT_ERROR, SourceErrorCode.REFUSED),
        (204, NetErrorCode.CLIENT_ERROR, SourceErrorCode.REFUSED),
    ],
)
def test_refusals_are_not_retried(status: int, code: NetErrorCode, sdk_code: SourceErrorCode) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(status, json={"error": {"detail": "secret-ish detail"}})

    with pytest.raises(NetError) as caught:
        get(handler)
    assert (caught.value.net_code, caught.value.code, caught.value.status) == (code, sdk_code, status)
    assert isinstance(caught.value, SourceError)
    assert "secret-ish" not in str(caught.value)
    assert len(calls) == 1


@pytest.mark.parametrize("body", [b"not json", b"[1, 2]", b"\xff\xfe", b"42"])
def test_non_object_bodies_are_bad_responses(body: bytes) -> None:
    with pytest.raises(NetError) as caught:
        get(lambda request: httpx.Response(200, content=body))
    assert caught.value.net_code is NetErrorCode.BAD_RESPONSE


def test_declared_oversize_is_refused() -> None:
    big = json.dumps({"a": "x" * 2000}).encode()
    with pytest.raises(NetError) as caught:
        get(lambda request: httpx.Response(200, content=big, headers={"Content-Length": str(len(big))}))
    assert caught.value.net_code is NetErrorCode.TOO_LARGE


def test_streamed_oversize_is_refused_even_without_a_length() -> None:
    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(20):
            yield b"x" * 100

    with pytest.raises(NetError) as caught:
        get(lambda request: httpx.Response(200, content=chunks()))
    assert caught.value.net_code is NetErrorCode.TOO_LARGE


# ---------------------------------------------------------------- retries


def test_retries_server_errors_then_succeeds_with_growing_delays() -> None:
    statuses = iter([503, 500])
    sleeps = Sleeps()

    def handler(request: httpx.Request) -> httpx.Response:
        status = next(statuses, 200)
        return httpx.Response(status, json={"ok": True})

    assert get(handler, sleeps=sleeps) == {"ok": True}
    assert sleeps.delays == [0.5, 1.0]


def test_retry_after_is_honoured_and_capped() -> None:
    sleeps = Sleeps()
    responses = iter(
        [
            httpx.Response(429, headers={"Retry-After": "7"}),
            httpx.Response(429, headers={"Retry-After": "9999"}),
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return next(responses, httpx.Response(200, json={}))

    assert get(handler, sleeps=sleeps) == {}
    assert sleeps.delays == [7.0, POLICY.max_delay_s]


def test_a_403_asking_us_to_slow_down_is_retried_not_called_a_refused_key() -> None:
    sleeps = Sleeps()
    responses = iter([httpx.Response(403, headers={"Retry-After": "3"})])

    def handler(request: httpx.Request) -> httpx.Response:
        return next(responses, httpx.Response(200, json={}))

    assert get(handler, sleeps=sleeps) == {}
    assert sleeps.delays == [3.0]


def test_a_403_that_keeps_asking_us_to_slow_down_ends_rate_limited() -> None:
    with pytest.raises(NetError) as caught:
        get(lambda request: httpx.Response(403, headers={"Retry-After": "1"}))
    assert (caught.value.net_code, caught.value.code, caught.value.status) == (
        NetErrorCode.RATE_LIMITED,
        SourceErrorCode.RATE_LIMITED,
        403,
    )


def test_a_used_up_hourly_allowance_is_rate_limited_and_not_retried() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(403, headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1760968800"})

    with pytest.raises(NetError) as caught:
        get(handler)
    assert (caught.value.net_code, caught.value.status, len(calls)) == (NetErrorCode.RATE_LIMITED, 403, 1)


def test_a_401_with_retry_after_is_still_a_refused_key() -> None:
    with pytest.raises(NetError) as caught:
        get(lambda request: httpx.Response(401, headers={"Retry-After": "1"}))
    assert caught.value.net_code is NetErrorCode.AUTH


def test_gives_up_after_max_attempts_with_rate_limited() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(429, headers={"Retry-After": "soon"})

    with pytest.raises(NetError) as caught:
        get(handler)
    assert caught.value.net_code is NetErrorCode.RATE_LIMITED
    assert caught.value.code is SourceErrorCode.RATE_LIMITED
    assert len(calls) == POLICY.max_attempts


def test_gives_up_on_persistent_server_errors() -> None:
    with pytest.raises(NetError) as caught:
        get(lambda request: httpx.Response(502))
    assert caught.value.net_code is NetErrorCode.SERVER_ERROR
    assert caught.value.code is SourceErrorCode.UNAVAILABLE


def test_a_failure_says_where_which_attempt_and_the_status() -> None:
    with pytest.raises(NetError) as caught:
        get(lambda request: httpx.Response(502), path="/things")
    err = caught.value
    assert (err.operation, err.attempt, err.attempts, err.status) == ("GET /things", 3, 3, 502)
    assert err.reason_code == "net.server_error"


def test_a_refusal_is_reported_at_its_first_attempt() -> None:
    with pytest.raises(NetError) as caught:
        get(lambda request: httpx.Response(401))
    assert (caught.value.operation, caught.value.attempt, caught.value.attempts) == ("GET /things", 1, 3)


def test_a_refused_path_is_never_echoed_in_the_operation() -> None:
    with pytest.raises(NetError) as caught:
        get(ok({}), path="/x?token=abc")
    assert (caught.value.operation, caught.value.attempt) == ("GET (refused path)", None)


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (httpx.ReadTimeout("slow"), NetErrorCode.TIMEOUT),
        (httpx.ConnectError("down"), NetErrorCode.UNAVAILABLE),
    ],
)
def test_transport_failures_are_retried_then_reported(exc: Exception, code: NetErrorCode) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise exc

    with pytest.raises(NetError) as caught:
        get(handler)
    assert caught.value.net_code is code
    assert len(calls) == POLICY.max_attempts


def test_a_transport_failure_then_success_recovers() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("blip")
        return httpx.Response(200, json={"ok": 1})

    assert get(handler) == {"ok": 1}


# ---------------------------------------------------------------- the key never leaks


def test_key_never_appears_in_errors_or_retry_logs(capsys: pytest.CaptureFixture[str]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, headers={"X-Echo": request.headers["Authorization"]})

    with pytest.raises(NetError) as caught:
        get(handler)
    assert FAKE_KEY not in str(caught.value)
    assert FAKE_KEY not in repr(caught.value.args)
    logged = capsys.readouterr().err
    assert "net_retry" in logged
    assert FAKE_KEY not in logged


@pytest.mark.parametrize(
    ("status", "code"),
    [(500, "net.retry_server_error"), (503, "net.retry_server_error"), (429, "net.retry_busy")],
)
def test_a_retry_log_line_names_a_code_with_plain_words(
    status: int, code: str, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(status) if len(calls) == 1 else httpx.Response(200, json={"ok": 1})

    assert get(handler) == {"ok": 1}
    lines = [json.loads(line) for line in capsys.readouterr().err.splitlines() if '"net_retry"' in line]
    assert len(lines) == 1
    assert lines[0]["reason"] == code
    assert lines[0]["http_status"] == status
    assert "no description" not in lines[0]["said"]


@pytest.mark.parametrize("ip", ["169.254.169.254", "10.0.0.1", "[::1]"])
def test_an_ip_literal_is_refused_even_if_someone_allowlists_it(ip: str) -> None:
    careless = NetPolicy(allowed_hosts=frozenset({ip, ip.strip("[]")}))
    with pytest.raises(NetError) as caught:
        check_base_url(f"https://{ip}", careless)
    assert caught.value.net_code is NetErrorCode.BLOCKED
    assert "ip-literal" in str(caught.value)


def test_a_response_that_drips_forever_hits_the_total_deadline() -> None:
    async def drip() -> AsyncIterator[bytes]:
        while True:
            yield b" "
            await asyncio.sleep(0.01)

    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, content=drip())

    slow = NetPolicy(allowed_hosts=frozenset({HOST}), max_attempts=2, total_timeout_s=0.1)
    with pytest.raises(NetError) as caught:
        get(handler, policy=slow)
    assert caught.value.net_code is NetErrorCode.TIMEOUT
    assert len(calls) == 2


# ---------------------------------------------------------------- a caller that keeps its own pauses


@pytest.mark.parametrize(
    ("header", "asked"),
    [("45", 45.0), (" 600 ", 600.0), ("Thu, 31 Dec 2026 09:00:00 GMT", None), ("²", None), (None, None)],
)
def test_too_many_requests_is_reported_at_once_with_the_wait_when_asked_to(
    header: str | None, asked: float | None
) -> None:
    calls, sleeps = 0, Sleeps()

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        sent = [] if header is None else [(b"Retry-After", header.encode("latin-1"))]
        return httpx.Response(429, headers=sent)

    with pytest.raises(NetError) as caught:
        get(handler, sleeps=sleeps, policy=replace(POLICY, retry_busy=False))
    assert (caught.value.net_code, caught.value.retry_after_s) == (NetErrorCode.RATE_LIMITED, asked)
    assert (calls, sleeps.delays) == (1, [])


def test_a_server_error_is_still_tried_again_then() -> None:
    answers = iter([httpx.Response(503), httpx.Response(200, json={"a": 1})])
    assert get(lambda _request: next(answers), policy=replace(POLICY, retry_busy=False)) == {"a": 1}


def test_an_answer_that_cannot_be_unpacked_is_a_bad_answer_not_a_crash() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b"not gzip at all")
        )

    with pytest.raises(NetError) as caught:
        get(handler)
    assert caught.value.net_code is NetErrorCode.BAD_RESPONSE
