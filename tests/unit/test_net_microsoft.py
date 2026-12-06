"""Microsoft's sign-in and token calls (ADR-045 E2): fixed hosts, the customer's directory checked, pinned.

No real network and never real Microsoft: a fake resolver answers names, and an
``httpx.MockTransport`` plays Microsoft, recording exactly what was sent. Every
token, code and secret here is made up at run time; the client id and directory
are made-up GUIDs.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine, Mapping, Sequence
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.net import NetError, NetErrorCode
from agentzaaheen.core.net.microsoft import (
    GRAPH_HOST,
    MICROSOFT_LOGIN_HOST,
    MicrosoftHttp,
    MicrosoftOAuth,
    authorize_url,
    checked_tenant,
)
from agentzaaheen.core.net.public import Resolver
from agentzaaheen.core.sdk.email import TokenGrant, TokenRefused

PUBLIC = "20.190.0.10"
CLIENT_ID = "0000aaaa-11bb-4cc2-8dd3-eeeeee444444"
DIRECTORY = "00000000-1111-4111-8111-111111111111"
SCOPES = frozenset(
    {"https://graph.microsoft.com/Mail.Read", "https://graph.microsoft.com/User.Read", "offline_access"}
)
SECRET = SecretStr("fake~entra." + "s" * 30)
CODE = SecretStr("fake-code-" + "c" * 40)
VERIFIER = SecretStr("v" * 64)
REFRESH = SecretStr("fake-refresh-" + "r" * 20)
ACCESS = "fake-access-" + "a" * 20


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def resolver(answers: Mapping[str, Sequence[str]] | None = None) -> Resolver:
    async def lookup(host: str) -> Sequence[str]:
        return (answers or {}).get(host, [PUBLIC])

    return lookup


def client(
    answer: httpx.Response | Callable[[httpx.Request], httpx.Response],
    sent: list[httpx.Request],
    answers: Mapping[str, Sequence[str]] | None = None,
) -> MicrosoftHttp:
    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return answer(request) if callable(answer) else answer

    return MicrosoftHttp(resolver=resolver(answers), transport=httpx.MockTransport(handle))


def form(request: httpx.Request) -> dict[str, list[str]]:
    return parse_qs(request.content.decode("ascii"))


# ---- the pinned client ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "host",
    ["evil.example.com", "graph.microsoft.com.evil.example", "microsoftonline.com", "gmail.googleapis.com"],
)
def test_only_microsofts_two_fixed_hosts_are_called(host: str) -> None:
    sent: list[httpx.Request] = []
    with pytest.raises(NetError) as caught:
        run(client(httpx.Response(200), sent).get_json(host, "/v1.0/me", params={}, bearer=REFRESH, limit=10))
    assert caught.value.net_code is NetErrorCode.BLOCKED
    assert "Microsoft" in caught.value.plain
    assert sent == []


def test_graph_query_names_and_a_long_state_token_pass_and_a_prefer_header_goes_along() -> None:
    sent: list[httpx.Request] = []
    http = client(httpx.Response(200, json={"value": []}), sent)
    params = {"$deltatoken": "t" * 3000, "$select": "id"}
    answer = run(http.get_json(GRAPH_HOST, "/v1.0/me/x", params=params, bearer=REFRESH, limit=1024,
                               prefer="odata.maxpagesize=50"))  # fmt: skip
    assert answer.status == 200
    [request] = sent
    assert request.url.params["$deltatoken"] == "t" * 3000
    assert request.headers["Prefer"] == "odata.maxpagesize=50"
    assert request.headers["Host"] == GRAPH_HOST
    assert repr(http) == "MicrosoftHttp()"


@pytest.mark.parametrize(
    ("params", "prefer"),
    [({"$top": "x" * 4097}, None), ({"bad name": "x"}, None), ({}, "a\nb"), ({}, "x" * 201)],
)
def test_odd_query_values_or_headers_are_refused_before_sending(
    params: dict[str, str], prefer: str | None
) -> None:
    sent: list[httpx.Request] = []
    with pytest.raises(NetError) as caught:
        run(client(httpx.Response(200), sent).get_json(GRAPH_HOST, "/v1.0/me", params=params, bearer=REFRESH,
                                                       limit=10, prefer=prefer))  # fmt: skip
    assert caught.value.net_code is NetErrorCode.BLOCKED
    assert sent == []


def test_a_redirect_is_never_followed_and_words_name_microsoft() -> None:
    sent: list[httpx.Request] = []
    moved = httpx.Response(302, headers={"Location": "https://evil.example.com/"})
    with pytest.raises(NetError) as caught:
        run(client(moved, sent).post_form(MICROSOFT_LOGIN_HOST, "/common/oauth2/v2.0/token", {}))
    assert caught.value.net_code is NetErrorCode.BAD_RESPONSE
    assert "Microsoft" in caught.value.plain
    assert len(sent) == 1


def test_an_answer_over_the_cap_is_refused() -> None:
    big = httpx.Response(200, content=b"{" + b" " * 2048 + b"}")
    with pytest.raises(NetError) as caught:
        run(client(big, []).get_json(GRAPH_HOST, "/v1.0/me", params={}, bearer=REFRESH, limit=100))
    assert caught.value.net_code is NetErrorCode.TOO_LARGE


def test_a_private_address_is_refused_before_a_byte_leaves() -> None:
    sent: list[httpx.Request] = []
    with pytest.raises(NetError) as caught:
        run(client(httpx.Response(200), sent, {GRAPH_HOST: ["10.0.0.5"]}).get_json(
            GRAPH_HOST, "/v1.0/me", params={}, bearer=REFRESH, limit=10))  # fmt: skip
    assert caught.value.net_code is NetErrorCode.BLOCKED
    assert sent == []


# ---- the directory --------------------------------------------------------------------------------------


@pytest.mark.parametrize("tenant", ["common/../x", "evil.example.com/path", "a b", "", "x?y"])
def test_a_directory_that_is_not_one_segment_is_refused(tenant: str) -> None:
    with pytest.raises(ValueError, match="directory"):
        checked_tenant(tenant)
    with pytest.raises(ValueError, match="directory"):
        MicrosoftOAuth(client(httpx.Response(200), []), tenant)


def test_the_sign_in_page_is_microsofts_for_this_directory_with_pkce_and_exact_scopes() -> None:
    url = authorize_url(tenant=DIRECTORY.upper(), client_id=CLIENT_ID, redirect_uri="http://localhost:8765/cb",
                        scopes=SCOPES, state="s" * 43, challenge="c" * 43)  # fmt: skip
    parts = urlsplit(url)
    assert (parts.scheme, parts.hostname, parts.path) == (
        "https",
        MICROSOFT_LOGIN_HOST,
        f"/{DIRECTORY}/oauth2/v2.0/authorize",
    )
    query = parse_qs(parts.query)
    assert query["scope"] == [" ".join(sorted(SCOPES))]
    assert query["response_type"] == ["code"]
    assert query["response_mode"] == ["query"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["client_id"] == [CLIENT_ID]
    assert query["prompt"] == ["consent"]


# ---- the token calls ------------------------------------------------------------------------------------


def test_the_code_is_swapped_at_this_directorys_token_endpoint_and_a_grant_comes_back() -> None:
    sent: list[httpx.Request] = []
    body = {"access_token": ACCESS, "refresh_token": "fake-new-refresh", "scope": "Mail.Read User.Read"}
    oauth = MicrosoftOAuth(client(httpx.Response(200, json=body), sent), DIRECTORY)
    answer = run(oauth.exchange(client_id=CLIENT_ID, client_secret=SECRET, code=CODE, verifier=VERIFIER,
                                redirect_uri="http://localhost:8765/cb"))  # fmt: skip
    assert isinstance(answer, TokenGrant)
    assert answer.scopes == {"Mail.Read", "User.Read"}
    assert answer.refresh_token is not None
    [request] = sent
    assert request.url.path == f"/{DIRECTORY}/oauth2/v2.0/token"
    assert request.headers["Host"] == MICROSOFT_LOGIN_HOST
    sent_form = form(request)
    assert sent_form["grant_type"] == ["authorization_code"]
    assert sent_form["code_verifier"] == [VERIFIER.get_secret_value()]
    assert sent_form["client_secret"] == [SECRET.get_secret_value()]
    assert CODE.get_secret_value() not in str(request.url)
    assert ACCESS not in repr(answer)
    assert repr(oauth) == f"MicrosoftOAuth(tenant={DIRECTORY!r})"
    assert oauth.rotates


def test_a_refresh_goes_to_the_same_endpoint_and_a_refusal_keeps_only_its_code() -> None:
    sent: list[httpx.Request] = []
    no = httpx.Response(400, json={"error": "invalid_grant", "error_description": "AADSTS70000: words"})
    answer = run(MicrosoftOAuth(client(no, sent)).refresh(client_id=CLIENT_ID, client_secret=SECRET,
                                                          refresh_token=REFRESH))  # fmt: skip
    assert answer == TokenRefused(status=400, code="invalid_grant")
    [request] = sent
    assert request.url.path == "/common/oauth2/v2.0/token"
    assert form(request)["grant_type"] == ["refresh_token"]
    assert form(request)["refresh_token"] == [REFRESH.get_secret_value()]


def test_a_token_answer_with_no_access_token_is_an_odd_answer() -> None:
    oauth = MicrosoftOAuth(client(httpx.Response(200, json={"scope": "Mail.Read"}), []))
    with pytest.raises(NetError) as caught:
        run(oauth.refresh(client_id=CLIENT_ID, client_secret=SECRET, refresh_token=REFRESH))
    assert caught.value.net_code is NetErrorCode.BAD_RESPONSE
    assert "Microsoft" in caught.value.plain


def test_the_oauth_object_builds_its_own_directorys_sign_in_page() -> None:
    oauth = MicrosoftOAuth(client(httpx.Response(200), []), "Consumers")
    url = oauth.authorize_url(client_id=CLIENT_ID, redirect_uri="https://dash.example.com/cb", scopes=SCOPES,
                              state="s" * 43, challenge="c" * 43)  # fmt: skip
    assert url.startswith(f"https://{MICROSOFT_LOGIN_HOST}/consumers/oauth2/v2.0/authorize?")


def test_revoking_sends_nothing_and_says_not_confirmed() -> None:
    sent: list[httpx.Request] = []
    assert run(MicrosoftOAuth(client(httpx.Response(200), sent)).revoke(REFRESH)) is False
    assert sent == []
