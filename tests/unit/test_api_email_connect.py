"""The Connectors tab's sign-in routes (ADR-045 E1): start, Google's way back, finish, the card, disconnect.

Each runs through the real :class:`OAuthControl` (the policy) over the stand-in
database, Google, Gmail, sealer and Windows Hello of ``test_policy_email_connect``,
so what the page sees is what the policy decided. The client secret, the code and
every token must never come back in an answer.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import cast
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.api.connections import (
    ConnectionsDesk,
    ProjectConnections,
    guide_view,
    oauth_guide,
    write_proof,
)
from agentzaaheen.core.api.email_connect import OAuthDesk, page_code
from agentzaaheen.core.api.session import COOKIE, OPEN_ROUTES
from agentzaaheen.core.policy import AttemptLimiter, Principal
from agentzaaheen.core.policy.email_connect import (
    RECONNECT_CODE,
    OAuthControl,
    OAuthPlan,
    OAuthStates,
    session_binding,
)
from agentzaaheen.core.sdk.email import TokenAnswer
from agentzaaheen.core.store import ConnectionRow, Database, SlotKey, StoreError, StoreErrorCode, WorkspaceRow
from tests.fixtures.principals import MEMBER, OWNER
from tests.unit.test_policy_connections import SPEC as KEY_SPEC
from tests.unit.test_policy_email_connect import (
    ACCESS,
    CLIENT_ID,
    CODE,
    NOW,
    READ,
    REFRESH,
    SECRET,
    SEND,
    SPEC,
    TENANT,
    _Gmail,
    _Google,
    _Hello,
    _Pool,
    _row,
    _Sealer,
    grant,
)

OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
SECRETS = (
    SECRET.get_secret_value(),
    CODE.get_secret_value(),
    REFRESH.get_secret_value(),
    ACCESS.get_secret_value(),
)
MAILBOX = {"connector": "gmail", "address": "support@example.com", "since": NOW, "history_id": "1",
           "last_poll_at": NOW, "last_poll_code": "email.read_ok", "refresh_failures": 0}  # fmt: skip


class _Rows:
    """A project's key connections (not under test here): the given rows, no key ends."""

    def __init__(self, rows: list[ConnectionRow]) -> None:
        self.rows = rows

    async def connections(self) -> list[ConnectionRow]:
        return self.rows

    async def key_ends(self, rows: Sequence[ConnectionRow]) -> dict[str, datetime | None]:
        return {}


def _connection(status: str = "live", code: str | None = None) -> ConnectionRow:
    fields = _row(status)
    fields["last_probe_codes"] = tuple(fields["last_probe_codes"])  # type: ignore[arg-type]
    fields["last_read_code"] = code
    fields["last_read_at"] = None if code is None else NOW
    return ConnectionRow(**fields)  # type: ignore[arg-type]


class _FailingPool(_Pool):
    """The policy tests' pool, which can be made to fail like a database that went away."""

    fails = False

    def answer(self, sql: str) -> object:
        if self.fails:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "the database went away")
        return super().answer(sql)


class _World:
    """The app with a connections desk whose sign-in part is a real OAuthControl over stand-ins."""

    def __init__(  # each stand-in, named
        self,
        *,
        row: dict[str, object] | None = None,
        rows: list[ConnectionRow] | None = None,
        answer: TokenAnswer | None = None,
        principal: Principal = OWNER,
    ) -> None:
        self.pool = _FailingPool(row, MAILBOX)
        self.google = _Google(grant() if answer is None else answer)
        self.states = OAuthStates()
        plan = OAuthPlan("gmail", SPEC, self.google, _Gmail())

        async def opener(_: SlotKey) -> SecretStr | None:
            return REFRESH

        def control_for(workspace: WorkspaceRow, limiter: AttemptLimiter) -> OAuthControl:
            return OAuthControl(
                Database(self.pool),  # type: ignore[arg-type]  # a stand-in pool: no database needed
                TENANT, workspace.workspace_id, project=workspace.slug, plans={"gmail": plan}.get,
                states=self.states, limiter=limiter, sealer=_Sealer(), passkeys=_Hello(), opener=opener,
            )  # fmt: skip

        listed = rows or []

        def key_rows(_workspace: WorkspaceRow, _limiter: AttemptLimiter) -> ProjectConnections:
            return cast("ProjectConnections", _Rows(listed))  # only its listing is used here

        oauth = OAuthDesk({"gmail": SPEC, "acme": KEY_SPEC}, control_for, self.states)
        self.desk = ConnectionsDesk({"acme": KEY_SPEC}, key_rows, lambda: NOW, oauth=oauth)

        async def acting() -> Principal:
            return principal

        self.client = TestClient(
            create_app(SamplePortfolio(NOW), connections=self.desk, owner=acting), base_url="http://127.0.0.1"
        )
        self.client.cookies.set(COOKIE, "session-cookie-1")

    def post(self, path: str, body: object) -> httpx.Response:
        response: httpx.Response = self.client.post(path, json=body, headers=OURS)
        return response

    def start(self) -> httpx.Response:
        return self.post(
            "/api/connections/zaaheen/gmail/oauth/start",
            {"client_id": CLIENT_ID, "client_secret": SECRET.get_secret_value(), "credential": {"id": "c"}},
        )

    def state(self) -> str:
        started = self.start()
        assert started.status_code == 200, started.text
        return str(parse_qs(urlsplit(started.json()["url"]).query)["state"][0])


def no_secret(*texts: str) -> None:
    for text in texts:
        for secret in SECRETS:
            assert secret not in text


# ---- the guide and the grid -------------------------------------------------------------------------


def test_the_guide_of_a_sign_in_service_has_no_key_box_and_names_the_exact_scope() -> None:
    guide = guide_view("gmail", SPEC)
    assert (guide.needs_key, guide.write_proof, guide.key_prefix) == (False, "scopes", None)
    assert guide.oauth is not None
    assert (guide.oauth.provider, guide.oauth.scopes, guide.oauth.callback_path) == (
        "google", (READ,), "/api/oauth/callback",
    )  # fmt: skip
    assert oauth_guide(KEY_SPEC) is None
    assert write_proof(SPEC) == ("scopes", None)
    answered = _World().client.get("/api/connections/zaaheen/gmail/guide").json()
    assert answered["oauth"]["scopes"] == [READ]


def test_the_grid_offers_the_mailbox_with_no_key() -> None:
    page = _World().client.get("/api/connections").json()
    [gmail] = [s for s in page["projects"][0]["services"] if s["connector"] == "gmail"]
    assert (gmail["status"], gmail["needs_key"], gmail["mailbox"]) == ("not_connected", False, None)


def test_the_grid_names_who_a_sign_in_service_signs_in_at() -> None:
    page = _World(rows=[_connection()]).client.get("/api/connections").json()
    by_connector = {s["connector"]: s for s in page["projects"][0]["services"]}
    assert (by_connector["gmail"]["provider"], by_connector["acme"]["provider"]) == ("google", None)


def test_a_connected_mailbox_shows_its_address_and_counts_only() -> None:
    page = _World(rows=[_connection()]).client.get("/api/connections").json()
    [gmail] = [s for s in page["projects"][0]["services"] if s["connector"] == "gmail"]
    assert gmail["mailbox"] == {"address": "support@example.com", "read_today": 3,
                                "last_poll_at": NOW.isoformat().replace("+00:00", "Z"),
                                "last_poll_code": "email.read_ok", "needs_reconnecting": False,
                                "classes": {"L0": 2, "L1": 0, "L2": 0, "L3": 0, "L4": 1},
                                "sender": None, "sender_check_code": None, "shared_read": False,
                                "sender_shared": False}  # fmt: skip


def test_a_mailbox_stopped_for_reconnecting_says_so() -> None:
    page = _World(rows=[_connection("failing", RECONNECT_CODE)]).client.get("/api/connections").json()
    [gmail] = [s for s in page["projects"][0]["services"] if s["connector"] == "gmail"]
    assert gmail["mailbox"]["needs_reconnecting"] is True


# ---- starting -----------------------------------------------------------------------------------------


def test_the_passkey_options_sign_this_client() -> None:
    answer = _World().post("/api/connections/zaaheen/gmail/oauth/options",
                           {"client_id": CLIENT_ID, "client_secret": SECRET.get_secret_value()})  # fmt: skip
    assert answer.status_code == 200
    assert answer.json() == {"options": {"challenge": "x"}}


def test_a_bad_client_is_refused_before_windows_hello() -> None:
    answer = _World().post("/api/connections/zaaheen/gmail/oauth/options",
                           {"client_id": "nope", "client_secret": SECRET.get_secret_value()})  # fmt: skip
    assert (answer.status_code, answer.json()["detail"]) == (409, "connect.oauth_bad_client")
    no_secret(answer.text)


def test_starting_gives_googles_page_with_our_own_callback() -> None:
    world = _World()
    started = world.start()
    assert started.status_code == 200
    assert started.json()["url"].startswith("https://accounts.google.com/")
    assert world.google.urls[0]["redirect_uri"] == "http://127.0.0.1/api/oauth/callback"
    no_secret(started.text)


def test_a_start_without_the_passkey_says_so() -> None:
    answer = _World().post("/api/connections/zaaheen/gmail/oauth/start",
                           {"client_id": CLIENT_ID, "client_secret": SECRET.get_secret_value()})  # fmt: skip
    assert (answer.status_code, answer.json()["detail"]) == (409, "connect.needs_passkey")


def test_only_sign_in_services_and_offered_ones_can_be_started() -> None:
    world = _World()
    body = {"client_id": CLIENT_ID, "client_secret": SECRET.get_secret_value()}
    assert world.post("/api/connections/zaaheen/nope/oauth/options", body).status_code == 404
    only = _World()
    only.desk.oauth.catalogue["gmail"] = SPEC.model_copy(update={"applies_to": ("eva",)})  # type: ignore[union-attr]
    refused = only.post("/api/connections/zaaheen/gmail/oauth/start", body)
    assert (refused.status_code, refused.json()["detail"]) == (404, "connect.not_for_project")


def test_without_a_desk_the_routes_are_not_available() -> None:
    client = TestClient(create_app(SamplePortfolio(NOW)), base_url="http://127.0.0.1")
    answer = client.post("/api/oauth/finish", json={"state": "s" * 43}, headers=OURS)
    assert (answer.status_code, answer.json()["detail"]) == (503, "connect.not_available")


def test_a_store_failure_is_a_503() -> None:
    world = _World()
    world.pool.fails = True
    refused = world.post("/api/connections/zaaheen/gmail/oauth/options",
                         {"client_id": CLIENT_ID, "client_secret": SECRET.get_secret_value()})  # fmt: skip
    assert (refused.status_code, refused.json()["detail"]) == (503, "connect.store_unavailable")


def test_a_directory_reaches_the_policy_trimmed_and_a_blank_one_is_none() -> None:
    world = _World()
    body = {"client_id": CLIENT_ID, "client_secret": SECRET.get_secret_value()}
    blank = world.post("/api/connections/zaaheen/gmail/oauth/options", {**body, "tenant": "   "})
    assert blank.status_code == 200  # nothing typed: Google takes no directory
    stray = world.post("/api/connections/zaaheen/gmail/oauth/options", {**body, "tenant": " common "})
    assert (stray.status_code, stray.json()["detail"]) == (
        409,
        "connect.oauth_bad_client",
    )  # refused, not ignored
    started = world.post("/api/connections/zaaheen/gmail/oauth/start",
                         {**body, "tenant": "common", "credential": {"id": "c"}})  # fmt: skip
    assert (started.status_code, started.json()["detail"]) == (422, "connect.oauth_bad_client")
    assert world.google.urls == []


def test_the_shared_mailbox_tick_reaches_the_policy_and_gmail_refuses_it() -> None:
    world = _World()
    body = {"client_id": CLIENT_ID, "client_secret": SECRET.get_secret_value(), "shared": True}
    refused = world.post("/api/connections/zaaheen/gmail/oauth/options", body)
    assert (refused.status_code, refused.json()["detail"]) == (409, "connect.shared_not_offered")
    started = world.post("/api/connections/zaaheen/gmail/oauth/start", {**body, "credential": {"id": "c"}})
    assert (started.status_code, started.json()["detail"]) == (422, "connect.shared_not_offered")
    assert world.google.urls == []


# ---- Google's way back, and finishing ----------------------------------------------------------------


def test_the_callback_is_open_and_only_moves_the_values_into_the_fragment() -> None:
    assert ("GET", "/api/oauth/callback") in OPEN_ROUTES
    client = TestClient(create_app(SamplePortfolio(NOW)), base_url="http://127.0.0.1")
    moved = client.get("/api/oauth/callback?state=abc&code=xyz&scope=ignored", follow_redirects=False)
    assert moved.status_code == 303
    assert moved.headers["location"] == "/#oauth=state=abc&code=xyz"
    assert moved.headers["cache-control"] == "no-store"
    plain = client.get("/api/oauth/callback", follow_redirects=False)
    assert plain.headers["location"] == "/"


def test_the_callback_keeps_only_microsofts_reason_number_from_its_description() -> None:
    client = TestClient(create_app(SamplePortfolio(NOW)), base_url="http://127.0.0.1")
    told = "AADSTS9002331: Application 'x'(y) is configured for use by Microsoft Account users only. <b>z</b>"
    moved = client.get(
        "/api/oauth/callback",
        params={"state": "abc", "error": "unauthorized_client", "error_description": told},
        follow_redirects=False,
    )
    assert moved.headers["location"] == "/#oauth=state=abc&error=unauthorized_client&reason=AADSTS9002331"
    vague = client.get(
        "/api/oauth/callback",
        params={"state": "abc", "error": "access_denied", "error_description": "The user cancelled."},
        follow_redirects=False,
    )
    assert vague.headers["location"] == "/#oauth=state=abc&error=access_denied"


def test_a_finish_with_a_reason_that_is_not_an_aadsts_number_is_refused_by_its_shape() -> None:
    answer = _World().post("/api/oauth/finish", {"state": "u" * 43, "error": "x", "reason": "<script>"})
    assert answer.status_code == 422


def test_a_finished_sign_in_connects_and_answers_with_the_page() -> None:
    world = _World()
    finished = world.post("/api/oauth/finish", {"state": world.state(), "code": CODE.get_secret_value()})
    assert finished.status_code == 200, finished.text
    answer = finished.json()
    assert (answer["accepted"], answer["code"]) == (True, "connect.done")
    assert "projects" in answer["page"]
    no_secret(finished.text)


def test_a_wider_grant_is_an_answer_to_show_not_an_error() -> None:
    world = _World(answer=grant(frozenset({READ, SEND})))
    finished = world.post("/api/oauth/finish", {"state": world.state(), "code": CODE.get_secret_value()})
    assert finished.status_code == 200
    assert (finished.json()["accepted"], finished.json()["code"]) == (False, "connect.oauth_scopes_extra")


def test_an_unknown_state_is_refused() -> None:
    answer = _World().post("/api/oauth/finish", {"state": "u" * 43, "code": "x"})
    assert (answer.status_code, answer.json()["detail"]) == (409, "connect.oauth_bad_state")


def test_a_sign_in_finished_from_another_browser_is_refused() -> None:
    world = _World()
    state = world.state()
    world.client.cookies.set(COOKIE, "another-session")
    answer = world.post("/api/oauth/finish", {"state": state, "code": CODE.get_secret_value()})
    assert (answer.status_code, answer.json()["detail"]) == (409, "connect.oauth_bad_state")
    assert session_binding("another-session") != session_binding("session-cookie-1")


def test_a_malformed_state_is_refused_by_its_shape() -> None:
    assert _World().post("/api/oauth/finish", {"state": "short"}).status_code == 422


# ---- disconnect and remove through the usual routes --------------------------------------------------


def test_disconnecting_a_mailbox_goes_through_the_sign_in_control() -> None:
    world = _World(row=_row("live"))
    answer = world.post("/api/connections/zaaheen/gmail/disconnect", {})
    assert answer.status_code == 200
    assert world.google.revoked == [REFRESH.get_secret_value()]


def test_removing_a_mailbox_that_is_not_connected_says_so() -> None:
    answer = _World(row=None).post("/api/connections/zaaheen/gmail/remove", {})
    assert (answer.status_code, answer.json()["detail"]) == (409, "connect.not_connected")


def test_a_member_cannot_take_a_mailbox_away() -> None:
    answer = _World(row=_row("live"), principal=MEMBER).post("/api/connections/zaaheen/gmail/disconnect", {})
    assert (answer.status_code, answer.json()["detail"]) == (403, "connect.not_allowed")


def test_page_codes_are_renamed_for_the_page() -> None:
    assert page_code("connections.oauth_busy") == "connect.oauth_busy"
    assert page_code("passkey.failed") == "passkey.failed"
