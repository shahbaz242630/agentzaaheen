"""Google's sign-in, token and revoke calls (ADR-045 E1): fixed hosts only, pinned, one attempt, capped.

No real network and never real Google: a fake resolver answers names, and an
``httpx.MockTransport`` plays Google, recording exactly what was sent. Every token,
code and secret here is made up at run time.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Coroutine, Mapping, Sequence
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.net.google import (
    GMAIL_HOST,
    GOOGLE_AUTH_URL,
    GOOGLE_TOKEN_HOST,
    GoogleHttp,
    GoogleOAuth,
    authorize_url,
)
from agentzaaheen.core.net.public import Resolver
from agentzaaheen.core.sdk.email import TokenGrant, TokenRefused

PUBLIC = "142.250.0.10"
PUBLIC_V6 = "2607:f8b0:4000::1"
READ = "https://www.googleapis.com/auth/gmail.readonly"
CLIENT_ID = "1" * 12 + "-" + "f" * 32 + ".apps.google" + "usercontent.com"
SECRET = SecretStr("fake-client-" + "s" * 20)
CODE = SecretStr("fake-code-" + "c" * 20)
VERIFIER = SecretStr("v" * 64)
REFRESH = SecretStr("fake-refresh-" + "r" * 20)
ACCESS = "fake-access-" + "a" * 20


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def resolver(answers: Mapping[str, Sequence[str]] | None = None) -> Resolver:
    async def lookup(host: str) -> Sequence[str]:
        found = (answers or {}).get(host, [PUBLIC])
        if found == ["missing"]:
            raise OSError("no such name")
        return found

    return lookup


def google(
    answer: httpx.Response | Callable[[httpx.Request], httpx.Response], sent: list[httpx.Request]
) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return answer(request) if callable(answer) else answer

    return httpx.MockTransport(handle)


def client(
    answer: httpx.Response | Callable[[httpx.Request], httpx.Response],
    sent: list[httpx.Request],
    answers: Mapping[str, Sequence[str]] | None = None,
) -> GoogleHttp:
    return GoogleHttp(resolver=resolver(answers), transport=google(answer, sent))


def form(request: httpx.Request) -> dict[str, list[str]]:
    return parse_qs(request.content.decode("ascii"))


# ---- the pinned client -----------------------------------------------------------------------------


def test_a_call_goes_to_the_checked_number_with_the_name_kept_for_tls_and_host() -> None:
    sent: list[httpx.Request] = []
    http = client(httpx.Response(200, json={"ok": True}), sent)
    answer = run(http.get_json(GMAIL_HOST, "/gmail/v1/users/me/profile", params={"a": "1"}, bearer=REFRESH,
                               limit=1024))  # fmt: skip
    assert (answer.status, dict(answer.body)) == (200, {"ok": True})
    [request] = sent
    assert request.url.host == PUBLIC
    assert request.headers["Host"] == GMAIL_HOST
    assert request.extensions["sni_hostname"] == GMAIL_HOST
    assert request.headers["Authorization"] == f"Bearer {REFRESH.get_secret_value()}"
    assert request.url.params["a"] == "1"
    assert "fake-" not in repr(http)


@pytest.mark.parametrize("host", ["evil.example.com", "oauth2.googleapis.com.evil.example", "googleapis.com"])
def test_only_the_fixed_hosts_are_called_compared_exactly(host: str) -> None:
    sent: list[httpx.Request] = []
    with pytest.raises(NetError) as caught:
        run(client(httpx.Response(200), sent).post_form(host, "/token", {"a": "b"}))
    assert caught.value.net_code is NetErrorCode.BLOCKED
    assert sent == []


def test_a_name_pointing_inside_a_private_network_is_refused_before_a_byte_leaves() -> None:
    sent: list[httpx.Request] = []
    with pytest.raises(NetError) as caught:
        run(client(httpx.Response(200), sent, {GOOGLE_TOKEN_HOST: ["10.0.0.5"]}).post_form(
            GOOGLE_TOKEN_HOST, "/token", {}))  # fmt: skip
    assert caught.value.net_code is NetErrorCode.BLOCKED
    assert sent == []


@pytest.mark.parametrize("params", [{"bad name": "x"}, {"a": "x" * 201}, {f"p{i}": "x" for i in range(9)}])
def test_odd_query_parameters_are_refused(params: dict[str, str]) -> None:
    with pytest.raises(NetError, match="plain values"):
        run(
            client(httpx.Response(200), []).get_json(
                GMAIL_HOST, "/x", params=params, bearer=REFRESH, limit=10
            )
        )


def test_an_odd_path_is_refused() -> None:
    with pytest.raises(NetError):
        run(
            client(httpx.Response(200), []).get_json(
                GMAIL_HOST, "/a/../b", params={}, bearer=REFRESH, limit=10
            )
        )


def test_a_redirect_is_never_followed() -> None:
    sent: list[httpx.Request] = []
    moved = httpx.Response(302, headers={"Location": "https://evil.example.com/"})
    with pytest.raises(NetError) as caught:
        run(client(moved, sent).post_form(GOOGLE_TOKEN_HOST, "/token", {}))
    assert caught.value.net_code is NetErrorCode.BAD_RESPONSE
    assert len(sent) == 1


def test_an_answer_over_the_cap_is_refused() -> None:
    big = httpx.Response(200, content=b"{" + b" " * 2048 + b"}")
    with pytest.raises(NetError) as caught:
        run(client(big, []).get_json(GMAIL_HOST, "/x", params={}, bearer=REFRESH, limit=100))
    assert caught.value.net_code is NetErrorCode.TOO_LARGE


@pytest.mark.parametrize("content", [b"not json", b"[1, 2]", b"\xff\xfe"])
def test_an_answer_that_is_not_a_json_object_is_empty(content: bytes) -> None:
    answer = run(client(httpx.Response(400, content=content), []).post_form(GOOGLE_TOKEN_HOST, "/token", {}))
    assert (answer.status, dict(answer.body)) == (400, {})


def test_an_unreachable_number_moves_on_to_the_next() -> None:
    tried: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        tried.append(request.url.host)
        if request.url.host == PUBLIC:
            raise httpx.ConnectError("unreachable")
        return httpx.Response(200, json={})

    http = client(answer, [], {GOOGLE_TOKEN_HOST: [PUBLIC_V6, PUBLIC]})
    assert run(http.post_form(GOOGLE_TOKEN_HOST, "/token", {})).status == 200
    assert tried == [PUBLIC, PUBLIC_V6]  # IPv4 first


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (httpx.ConnectError("refused"), NetErrorCode.UNAVAILABLE),
        (httpx.ConnectTimeout("slow"), NetErrorCode.TIMEOUT),
        (httpx.ReadTimeout("slow"), NetErrorCode.TIMEOUT),
        (httpx.RemoteProtocolError("broken"), NetErrorCode.UNAVAILABLE),
    ],
)
def test_no_answer_is_a_net_error(failure: Exception, code: NetErrorCode) -> None:
    def answer(_: httpx.Request) -> httpx.Response:
        raise failure

    with pytest.raises(NetError) as caught:
        run(client(answer, []).post_form(GOOGLE_TOKEN_HOST, "/token", {}))
    assert caught.value.net_code is code


def test_a_name_that_cannot_be_found_is_unavailable() -> None:
    with pytest.raises(NetError) as caught:
        run(
            client(httpx.Response(200), [], {GOOGLE_TOKEN_HOST: ["missing"]}).post_form(
                GOOGLE_TOKEN_HOST, "/t", {}
            )
        )
    assert caught.value.net_code is NetErrorCode.UNAVAILABLE


# ---- the sign-in page ------------------------------------------------------------------------------


def test_the_sign_in_page_asks_for_the_code_with_pkce_offline_and_consent() -> None:
    url = authorize_url(client_id=CLIENT_ID, redirect_uri="http://localhost:8765/api/oauth/callback",
                        scopes=frozenset({READ}), state="s" * 43, challenge="c" * 43)  # fmt: skip
    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.hostname}{parts.path}" == GOOGLE_AUTH_URL
    query = {k: v[0] for k, v in parse_qs(parts.query).items()}
    assert query == {
        "client_id": CLIENT_ID,
        "redirect_uri": "http://localhost:8765/api/oauth/callback",
        "response_type": "code",
        "scope": READ,
        "state": "s" * 43,
        "code_challenge": "c" * 43,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "consent",
    }
    assert "include_granted_scopes" not in query


def test_the_flow_object_gives_the_same_page() -> None:
    oauth = GoogleOAuth(client(httpx.Response(200), []))
    args: dict[str, Any] = {
        "client_id": CLIENT_ID,
        "redirect_uri": "http://localhost/cb",
        "scopes": frozenset({READ}),
        "state": "s" * 43,
        "challenge": "c" * 43,
    }
    assert oauth.authorize_url(**args) == authorize_url(**args)


# ---- tokens ----------------------------------------------------------------------------------------


def test_the_code_is_swapped_with_its_verifier_in_a_post_body() -> None:
    sent: list[httpx.Request] = []
    body = {"access_token": ACCESS, "refresh_token": REFRESH.get_secret_value(), "scope": READ}
    oauth = GoogleOAuth(client(httpx.Response(200, json=body), sent))
    answer = run(oauth.exchange(client_id=CLIENT_ID, client_secret=SECRET, code=CODE, verifier=VERIFIER,
                                redirect_uri="http://localhost/cb"))  # fmt: skip
    assert isinstance(answer, TokenGrant)
    assert answer.scopes == {READ}
    assert answer.refresh_token is not None
    assert answer.refresh_token.get_secret_value() == REFRESH.get_secret_value()
    [request] = sent
    assert (request.method, request.headers["Host"], request.url.path) == (
        "POST",
        GOOGLE_TOKEN_HOST,
        "/token",
    )
    assert request.url.query == b""  # nothing secret in the url
    assert {k: v[0] for k, v in form(request).items()} == {
        "grant_type": "authorization_code",
        "code": CODE.get_secret_value(),
        "code_verifier": VERIFIER.get_secret_value(),
        "client_id": CLIENT_ID,
        "client_secret": SECRET.get_secret_value(),
        "redirect_uri": "http://localhost/cb",
    }


def test_a_refresh_sends_the_refresh_token_and_may_come_back_without_one() -> None:
    sent: list[httpx.Request] = []
    oauth = GoogleOAuth(client(httpx.Response(200, json={"access_token": ACCESS, "scope": READ}), sent))
    answer = run(oauth.refresh(client_id=CLIENT_ID, client_secret=SECRET, refresh_token=REFRESH))
    assert isinstance(answer, TokenGrant)
    assert answer.refresh_token is None
    assert form(sent[0])["grant_type"] == ["refresh_token"]
    assert form(sent[0])["refresh_token"] == [REFRESH.get_secret_value()]


def test_a_refusal_keeps_the_status_and_a_short_code_only() -> None:
    oauth = GoogleOAuth(
        client(httpx.Response(400, json={"error": "invalid_grant", "error_description": "x"}), [])
    )
    answer = run(oauth.refresh(client_id=CLIENT_ID, client_secret=SECRET, refresh_token=REFRESH))
    assert answer == TokenRefused(status=400, code="invalid_grant")


def test_a_yes_without_an_access_token_is_a_bad_answer() -> None:
    oauth = GoogleOAuth(client(httpx.Response(200, json={"scope": READ}), []))
    with pytest.raises(NetError) as caught:
        run(oauth.refresh(client_id=CLIENT_ID, client_secret=SECRET, refresh_token=REFRESH))
    assert caught.value.net_code is NetErrorCode.BAD_RESPONSE


@pytest.mark.parametrize(("status", "revoked"), [(200, True), (400, False)])
def test_revoking_posts_the_token_and_says_whether_google_agreed(status: int, revoked: bool) -> None:
    sent: list[httpx.Request] = []
    oauth = GoogleOAuth(client(httpx.Response(status, content=json.dumps({}).encode()), sent))
    assert run(oauth.revoke(REFRESH)) is revoked
    assert sent[0].url.path == "/revoke"
    assert form(sent[0]) == {"token": [REFRESH.get_secret_value()]}
