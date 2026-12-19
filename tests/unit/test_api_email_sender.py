"""The Connectors tab's sender routes (ADR-SEC-002): add a sender beside a reader, or stop it at once.

Through the real :class:`OAuthControl` over the stand-ins of ``test_api_email_connect``: what the page
sees is what the policy decided. No token, code or secret ever comes back in an answer.
"""

from __future__ import annotations

import base64
import json
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

from agentzaaheen.core.sdk.email import TokenGrant
from agentzaaheen.core.sdk.email_send import GMAIL_SEND
from tests.fixtures.principals import MEMBER
from tests.unit.test_api_email_connect import _connection, _World, no_secret
from tests.unit.test_policy_email_connect import ACCESS, CLIENT_ID, NOW, REFRESH

BASE = "/api/connections/zaaheen/gmail/sender"
# The sender's own OAuth app (ADR-SEC-002 amendment c): made up, never the reader's CLIENT_ID.
SENDER_ID = "5" * 12 + "-" + "s" * 32 + ".apps.google" + "usercontent.com"
SENDER_SECRET = "fake-sender-secret-" + "q" * 16
APP = {"client_id": SENDER_ID, "client_secret": SENDER_SECRET}


def _part(value: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")


def sender_grant() -> TokenGrant:
    claims = {"iss": "https://accounts.google.com", "aud": SENDER_ID, "email": "support@example.com",
              "email_verified": True, "exp": int((NOW + timedelta(hours=1)).timestamp())}  # fmt: skip
    from pydantic import SecretStr  # noqa: PLC0415  # only this helper builds one

    token = SecretStr(f"{_part({'alg': 'RS256'})}.{_part(claims)}.sig")
    scopes = frozenset({GMAIL_SEND, "openid", "https://www.googleapis.com/auth/userinfo.email"})
    return TokenGrant(access_token=ACCESS, scopes=scopes, refresh_token=REFRESH, id_token=token)


def live() -> _World:
    from tests.unit.test_policy_email_connect import _row  # noqa: PLC0415  # the reader's live row

    world = _World(row=_row("live"), rows=[_connection()], answer=sender_grant())
    original = world.pool.answer

    def answer(sql: str) -> object:
        if "SELECT 1 FROM agentzaaheen.workspace_connectors" in sql:  # the reader is still live
            return 1
        return original(sql)

    world.pool.answer = answer  # type: ignore[method-assign]  # the reader is still live when kept
    return world


def test_sender_options_sign_adding_a_sender() -> None:
    answered = live().post(f"{BASE}/options", APP)
    assert answered.status_code == 200, answered.text
    assert answered.json() == {"options": {"challenge": "x"}}


def test_sender_options_for_a_mailbox_with_no_reader_say_so() -> None:
    answered = _World().post(f"{BASE}/options", APP)
    assert (answered.status_code, answered.json()["detail"]) == (409, "connect.sender_needs_reader")


def test_adding_a_sender_starts_a_sign_in_that_asks_to_send_only_and_finishes_accepted() -> None:
    world = live()
    started = world.post(f"{BASE}/start", {**APP, "credential": {"id": "c"}})
    assert started.status_code == 200, started.text
    url = started.json()["url"]
    assert world.google.urls[-1]["scopes"] == frozenset({GMAIL_SEND, "openid", "email"})
    state = parse_qs(urlsplit(url).query)["state"][0]
    finished = world.post("/api/oauth/finish", {"state": state, "code": "fake-code-" + "c" * 20})
    assert finished.status_code == 200, finished.text
    body = finished.json()
    assert (body["accepted"], body["code"]) == (True, "connect.sender_done")
    no_secret(started.text, finished.text)
    assert SENDER_SECRET not in started.text + finished.text


def test_adding_a_sender_without_a_signature_asks_for_one() -> None:
    answered = live().post(f"{BASE}/start", APP)
    assert (answered.status_code, answered.json()["detail"]) == (409, "connect.needs_passkey")


def test_a_member_cannot_add_a_sender() -> None:
    from tests.unit.test_policy_email_connect import _row  # noqa: PLC0415  # the reader's live row

    world = _World(row=_row("live"), principal=MEMBER)
    answered = world.post(f"{BASE}/start", {**APP, "credential": {"id": "c"}})
    assert (answered.status_code, answered.json()["detail"]) == (403, "connect.not_allowed")


def test_disconnecting_a_sender_says_done_and_gives_the_page() -> None:
    world = live()
    original = world.pool.answer

    from tests.unit.test_policy_email_sender import sender_row  # noqa: PLC0415  # a live sender's row

    def answer(sql: str) -> object:
        if "UPDATE agentzaaheen.email_senders SET status" in sql:
            return "gmail"
        if "FROM agentzaaheen.email_senders" in sql and sql.lstrip().startswith("SELECT"):
            return sender_row("live")
        return original(sql)

    world.pool.answer = answer  # type: ignore[method-assign]  # a live sender to stop
    answered = world.post(f"{BASE}/disconnect", {})
    assert answered.status_code == 200, answered.text
    assert answered.json()["code"] == "connect.done"
    assert "Nothing can be sent" in answered.json()["says"]
    assert "projects" in answered.json()["page"]


def test_disconnecting_a_sender_that_is_not_there_says_so() -> None:
    answered = live().post(f"{BASE}/disconnect", {})
    assert (answered.status_code, answered.json()["detail"]) == (409, "connect.sender_not_connected")


def test_a_sender_route_for_a_service_not_offered_is_not_found() -> None:
    answered = live().post("/api/connections/zaaheen/nothing/sender/options", APP)
    assert (answered.status_code, answered.json()["detail"]) == (404, "connect.unknown_connector")


# ---- "Also reply from shared mailboxes" (ADR-SEC-002 amendment b) ------------------------------------------


def test_replying_from_shared_mailboxes_is_refused_where_the_service_has_none() -> None:
    world = live()
    options = world.post(f"{BASE}/options", {**APP, "shared": True})
    assert (options.status_code, options.json()["detail"]) == (409, "connect.shared_send_not_offered")
    started = world.post(f"{BASE}/start", {**APP, "credential": {"id": "c"}, "shared": True})
    assert (started.status_code, started.json()["detail"]) == (422, "connect.shared_send_not_offered")
    assert world.google.urls == []


def test_an_unknown_field_in_a_sender_body_is_refused() -> None:
    answered = live().post(
        f"{BASE}/start", {**APP, "credential": {"id": "c"}, "mailbox": "other@example.com"}
    )
    assert answered.status_code == 422


# ---- the sender's own app (ADR-SEC-002 amendment c) ------------------------------------------------------


def test_the_readers_own_app_is_refused_for_sending_with_its_reason() -> None:
    world = live()
    same = {"client_id": CLIENT_ID, "client_secret": SENDER_SECRET}
    options = world.post(f"{BASE}/options", same)
    assert (options.status_code, options.json()["detail"]) == (409, "connect.sender_same_app")
    started = world.post(f"{BASE}/start", {**same, "credential": {"id": "c"}})
    assert (started.status_code, started.json()["detail"]) == (422, "connect.sender_same_app")
    assert world.google.urls == []


def test_a_sender_needs_its_own_client_id_and_secret() -> None:
    answered = live().post(f"{BASE}/start", {"credential": {"id": "c"}})
    assert answered.status_code == 422  # no client id or secret: refused by the shape, nothing signed
    bad = live().post(f"{BASE}/start", {**APP, "client_id": "not-a-client", "credential": {"id": "c"}})
    assert (bad.status_code, bad.json()["detail"]) == (422, "connect.oauth_bad_client")
