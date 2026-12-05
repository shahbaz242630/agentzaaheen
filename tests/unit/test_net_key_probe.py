"""The key probe client (F21 slice 4): a pasted key's two declared requests to one host, and nothing else.

No real network: every request goes to an ``httpx.MockTransport`` handler.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Callable, Mapping

import anyio
import httpx
import pytest
from httpcore._backends.anyio import AnyIOBackend  # the backend httpx uses on asyncio
from pydantic import SecretStr

from agentzaaheen.core.net import NetError, NetErrorCode, ProbeClient, check_route
from agentzaaheen.core.sdk import ProbeAnswer, ProbeHttp, SourceError

HOST = "api.acme.test"
ROUTES = ("GET /v1/items", "POST /v1/products")
# Built here, never a real key, and in no shape the log redactor knows: if it leaked, the test would see it.
FAKE_KEY = "zk_" + "q" * 28

Handler = Callable[[httpx.Request], httpx.Response]


def client(handler: Handler, routes: tuple[str, ...] = ROUTES, host: str = HOST) -> ProbeClient:
    return ProbeClient(
        host,
        routes=routes,
        secret_headers={"Authorization": SecretStr(f"Bearer {FAKE_KEY}")},
        transport=httpx.MockTransport(handler),
    )


def probe(
    handler: Handler,
    method: str = "GET",
    path: str = "/v1/items",
    *,
    params: Mapping[str, str] | None = None,
    body: Mapping[str, object] | None = None,
) -> ProbeAnswer:
    async def run() -> ProbeAnswer:
        async with client(handler) as http:
            return await http.probe(method, path, params=params or {}, body=body)  # type: ignore[arg-type]

    return asyncio.run(run())


def test_it_is_the_sdk_probe_client() -> None:
    http: ProbeHttp = client(lambda _: httpx.Response(200))  # the protocol, checked by mypy
    assert repr(http) == "ProbeClient(host='api.acme.test', routes=2)"


def test_the_read_probe_is_one_get_with_the_key_in_its_header() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, json={"data": []}, headers={"GitHub-Authentication-Token-Expiration": "2027-01-01"}
        )

    answer = probe(handler, params={"limit": "1"})
    assert answer.status == 200
    assert answer.body == {"data": []}
    assert answer.header("github-authentication-token-expiration") == "2027-01-01"
    (request,) = seen
    assert (request.method, request.url.host, request.url.path) == ("GET", HOST, "/v1/items")
    assert request.url.scheme == "https"
    assert request.url.params["limit"] == "1"
    assert request.headers["Authorization"] == f"Bearer {FAKE_KEY}"
    assert FAKE_KEY not in str(request.url)
    assert request.content == b""


@pytest.mark.parametrize("status", [401, 403, 400, 404, 422, 429, 500, 503])
def test_any_status_comes_back_as_the_answer_once(status: int) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json={"error": {"code": "forbidden"}})

    answer = probe(handler, "POST", "/v1/products", body={})
    assert answer.status == status
    assert answer.body == {"error": {"code": "forbidden"}}
    assert len(seen) == 1  # never retried: a write is never sent twice


def test_the_write_probe_sends_its_small_json_body() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(403)

    probe(handler, "POST", "/v1/products", body={"description": "left without its name"})
    (request,) = seen
    assert request.method == "POST"
    assert request.headers["Content-Type"] == "application/json"
    assert json.loads(request.content) == {"description": "left without its name"}


def test_a_redirect_comes_back_as_its_status_and_is_not_followed() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(302, headers={"Location": "https://evil.test/steal"})

    answer = probe(handler)
    assert answer.status == 302
    assert answer.body == {}
    assert [r.url.host for r in seen] == [HOST]


@pytest.mark.parametrize(
    "body",
    [b"<html>forbidden</html>", b"[1, 2]", b"\xff\xfe", json.dumps({"x": "y" * 300_000}).encode()],
    ids=["html", "array", "not-text", "too-big"],
)
def test_a_body_that_is_not_a_small_json_object_is_left_out(body: bytes) -> None:
    answer = probe(lambda _: httpx.Response(403, content=body))
    assert answer.status == 403
    assert answer.body == {}


@pytest.mark.parametrize(
    ("method", "path", "params", "body"),
    [
        ("GET", "/v1/other", {}, None),  # not a declared route
        ("POST", "/v1/items", {}, {}),  # the read route, with the write's method
        ("DELETE", "/v1/items", {}, None),
        ("GET", "/v1/items/../admin", {}, None),
        ("GET", "/v1/items", {}, {"a": 1}),  # a read carries no body
        ("GET", "/v1/items", {f"p{n}": "1" for n in range(9)}, None),  # too many parameters
        ("GET", "/v1/items", {"q": "x" * 65}, None),
        ("GET", "/v1/items", {"bad name": "1"}, None),
        ("GET", "/v1/items", {"q": "a\nb"}, None),
        ("POST", "/v1/products", {}, {"big": "x" * 5000}),  # too big a body
        ("POST", "/v1/products", {}, {"n": float("nan")}),
    ],
)
def test_anything_else_is_refused_before_a_byte_leaves(
    method: str, path: str, params: dict[str, str], body: dict[str, object] | None
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    with pytest.raises(NetError) as caught:
        probe(handler, method, path, params=params, body=body)
    assert caught.value.net_code is NetErrorCode.BLOCKED
    assert isinstance(caught.value, SourceError)
    assert seen == []


@pytest.mark.parametrize(
    ("host", "routes"),
    [
        ("10.0.0.1", ROUTES),  # an IP literal
        ("api.acme.test/v1", ROUTES),  # not a bare host
        ("api.acme.test:8443", ROUTES),
        (HOST, ()),
        (HOST, ("GET /a", "POST /b", "GET /c")),  # more than the two probes
        (HOST, ("PUT /v1/items",)),
        (HOST, ("GET v1/items",)),
        (HOST, ("GET /v1/items?x=1",)),
    ],
)
def test_a_client_is_made_only_for_one_host_and_its_two_routes(host: str, routes: tuple[str, ...]) -> None:
    with pytest.raises(NetError) as caught:
        client(lambda _: httpx.Response(200), routes=routes, host=host)
    assert caught.value.net_code is NetErrorCode.BLOCKED


def test_a_client_without_the_key_is_refused() -> None:
    with pytest.raises(NetError):
        ProbeClient(HOST, routes=ROUTES, secret_headers={})


def test_check_route_splits_a_route() -> None:
    assert check_route("POST /v1/products") == ("POST", "/v1/products")


def test_a_route_filled_from_settings_is_the_only_one_of_its_kind_allowed() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(403)

    async def run() -> None:
        filled = ("GET /v1/items", "POST /repos/acme-labs/widget/git/blobs")
        async with client(handler, routes=filled) as http:
            await http.probe("POST", "/repos/acme-labs/widget/git/blobs", params={}, body={})
            with pytest.raises(NetError):  # another repository: not this connection's route
                await http.probe("POST", "/repos/acme-labs/other/git/blobs", params={}, body={})
            with pytest.raises(NetError):  # the unfilled template itself is not a route
                await http.probe("POST", "/repos/{repo}/git/blobs", params={}, body={})

    asyncio.run(run())
    assert seen == ["/repos/acme-labs/widget/git/blobs"]


def test_a_read_only_client_knows_just_the_read_route() -> None:
    async def run() -> None:
        async with client(lambda _: httpx.Response(200), routes=("GET /v1/items",)) as http:
            assert (await http.probe("GET", "/v1/items", params={}, body=None)).status == 200
            with pytest.raises(NetError):
                await http.probe("POST", "/v1/products", params={}, body={})

    asyncio.run(run())


def test_a_host_with_an_unreachable_ipv6_address_is_still_reached_on_another() -> None:
    # Seen live: a probe from PowerShell hung on a dead IPv6 address while curl moved on. httpx (through
    # httpcore's anyio backend) connects with anyio.connect_tcp, which races every address the name has
    # ("happy eyeballs"). Guard the pieces that give us that, so an upgrade that drops it is caught.

    delay = inspect.signature(anyio.connect_tcp).parameters["happy_eyeballs_delay"].default
    assert 0 < delay <= 1
    assert "anyio.connect_tcp(" in inspect.getsource(AnyIOBackend.connect_tcp)
    assert "happy_eyeballs_delay" not in inspect.getsource(AnyIOBackend.connect_tcp)  # left at its default


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (httpx.ConnectTimeout("slow"), NetErrorCode.TIMEOUT),
        (httpx.ConnectError("no"), NetErrorCode.UNAVAILABLE),
    ],
)
def test_no_answer_raises_once_without_the_key(
    error: Exception, code: NetErrorCode, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[int] = []

    def handler(_: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise error

    with pytest.raises(NetError) as caught:
        probe(handler)
    assert caught.value.net_code is code
    assert caught.value.operation == "GET /v1/items (key probe)"
    assert calls == [1]
    assert FAKE_KEY not in str(caught.value)
    assert FAKE_KEY not in capsys.readouterr().err


def test_a_line_says_which_probe_got_which_status_and_never_the_key(
    capsys: pytest.CaptureFixture[str],
) -> None:
    probe(lambda _: httpx.Response(403, json={"error": FAKE_KEY}), "POST", "/v1/products", body={})
    err = capsys.readouterr().err
    lines = [json.loads(line) for line in err.splitlines() if line.startswith("{")]
    (line,) = [entry for entry in lines if entry["event"] == "net_key_probe_answered"]
    assert (line["kind"], line["host"], line["http_status"]) == ("write", HOST, 403)
    assert FAKE_KEY not in err
