"""The MCP tab's routes: add, test, key, approve, switch off, remove; only from our own page (ADR-041)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import httpx
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import McpVerdict
from agentzaaheen.core.store import CustomMcpRow, McpApproval, McpTest, McpToolRow, StoreError, StoreErrorCode

NOW = datetime(2026, 10, 28, 12, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1", "Origin": "http://127.0.0.1"}
URL = "https://mcp.example.com/mcp"


class FakeMcp:
    """Keeps servers in memory, with the same verdicts as the real one for the cases tested here."""

    def __init__(self) -> None:
        self.rows: dict[str, CustomMcpRow] = {}
        self.broken = False
        self.tested: list[str] = []
        self.keys: dict[UUID, str] = {}
        self.signed: list[tuple[str, object]] = []

    async def servers(self) -> list[CustomMcpRow]:
        if self.broken:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return list(self.rows.values())

    async def add(self, name: str, url: str) -> tuple[McpVerdict, str | None]:
        if url.startswith("http://"):
            return McpVerdict.BAD_ADDRESS, "only https addresses are allowed"
        if name == "github":
            return McpVerdict.RESERVED_NAME, None
        if name in self.rows:
            return McpVerdict.NAME_TAKEN, None
        self.rows[name] = CustomMcpRow(
            id=uuid4(),
            name=name,
            url=url,
            status="requested",
            added_by="user:chairman",
            added_at=NOW,
            test=None,
        )
        return McpVerdict.DONE, None

    async def test(self, name: str) -> McpVerdict:
        row = self.rows.get(name)
        if row is None:
            return McpVerdict.UNKNOWN_SERVER
        self.tested.append(name)
        found = McpTest(
            at=NOW,
            outcome="mcp.listed",
            server_name="Example",
            tools=(McpToolRow(name="search", description="<b>Search</b> the web."),),
            skipped=0,
            fingerprint="c" * 64,
        )
        self.rows[name] = CustomMcpRow(**{**row.__dict__, "test": found})
        return McpVerdict.DONE

    async def remove(self, name: str) -> McpVerdict:
        return McpVerdict.DONE if self.rows.pop(name, None) else McpVerdict.UNKNOWN_SERVER

    async def keys_saved(self) -> dict[UUID, datetime]:
        return dict.fromkeys(self.keys, NOW)

    async def key_options(self, name: str, key: SecretStr) -> dict[str, Any]:
        if name not in self.rows:
            raise PasskeyError("mcp.unknown_server")
        return {"challenge": f"key:{name}"}

    async def save_key(self, name: str, key: SecretStr, credential: dict[str, Any] | None) -> McpVerdict:
        if credential is None:
            return McpVerdict.NEEDS_PASSKEY
        if credential != {"signed": f"key:{name}"}:
            return McpVerdict.PASSKEY_FAILED
        self.keys[self.rows[name].id] = key.get_secret_value()
        return McpVerdict.DONE

    async def approve_options(
        self, name: str, fingerprint: str, read_only: tuple[str, ...]
    ) -> dict[str, Any]:
        if fingerprint != "c" * 64:
            raise PasskeyError("mcp.list_changed")
        return {"challenge": f"approve:{name}:{','.join(read_only)}"}

    async def approve(
        self, name: str, fingerprint: str, read_only: tuple[str, ...], credential: dict[str, Any] | None
    ) -> McpVerdict:
        self.signed.append((name, credential))
        if credential is None:
            return McpVerdict.NEEDS_PASSKEY
        if credential != {"signed": f"approve:{name}:{','.join(read_only)}"}:
            return McpVerdict.PASSKEY_FAILED
        row = self.rows[name]
        approval = McpApproval(by="user:chairman", at=NOW, fingerprint=fingerprint, read_only=read_only)
        self.rows[name] = CustomMcpRow(**{**row.__dict__, "status": "approved", "approval": approval})
        return McpVerdict.DONE

    async def switch_off(self, name: str) -> McpVerdict:
        row = self.rows.get(name)
        if row is None:
            return McpVerdict.UNKNOWN_SERVER
        if row.status == "requested":
            return McpVerdict.NOT_ON
        self.rows[name] = CustomMcpRow(**{**row.__dict__, "status": "requested", "approval": None})
        return McpVerdict.DONE


def client(mcp: FakeMcp | None) -> TestClient:
    return TestClient(create_app(SamplePortfolio(NOW), custom_mcp=mcp), base_url="http://127.0.0.1")


def post(
    c: TestClient, path: str, body: object = None, headers: dict[str, str] | None = None
) -> httpx.Response:
    response: httpx.Response = c.post(
        path, json=body if body is not None else {}, headers=OURS if headers is None else headers
    )
    return response


def test_without_a_database_the_tab_says_servers_cannot_be_added_here() -> None:
    c = client(None)
    assert c.get("/api/mcp").json() == {"available": False, "servers": []}
    refused = post(c, "/api/mcp", {"name": "web", "url": URL})
    assert (refused.status_code, refused.json()) == (503, {"detail": "mcp.not_available"})


def test_add_test_remove() -> None:
    fake = FakeMcp()
    c = client(fake)
    added = post(c, "/api/mcp", {"name": "web", "url": URL})
    assert added.status_code == 200
    assert added.json()["servers"] == [
        {
            "name": "web",
            "url": URL,
            "status": "requested",
            "added_at": "2026-10-28T12:00:00Z",
            "test": None,
            "approval": None,
            "key_saved_at": None,
        }
    ]
    assert fake.tested == []  # adding never tests
    tested = post(c, "/api/mcp/web/test").json()["servers"][0]["test"]
    assert tested["outcome"] == "mcp.listed"
    assert tested["tools"] == [
        {"name": "search", "description": "<b>Search</b> the web."}
    ]  # as text; the page escapes
    assert post(c, "/api/mcp/web/remove").json() == {"available": True, "servers": []}


def test_refusals_say_why() -> None:
    c = client(FakeMcp())
    post(c, "/api/mcp", {"name": "web", "url": URL})
    cases = [
        (post(c, "/api/mcp", {"name": "web", "url": URL}), 409, "mcp.name_taken"),
        (post(c, "/api/mcp", {"name": "github", "url": URL}), 422, "mcp.reserved_name"),
        (post(c, "/api/mcp/nobody/test"), 404, "mcp.unknown_server"),
        (post(c, "/api/mcp/nobody/remove"), 404, "mcp.unknown_server"),
    ]
    for response, status, detail in cases:
        assert (response.status_code, response.json()) == (status, {"detail": detail})
    bad = post(c, "/api/mcp", {"name": "x", "url": "http://mcp.example.com/"})
    assert (bad.status_code, bad.json()) == (
        422,
        {"detail": {"code": "mcp.bad_address", "why": "only https addresses are allowed"}},
    )


def test_odd_names_in_the_address_and_extra_fields_are_refused_before_anything_runs() -> None:
    fake = FakeMcp()
    c = client(fake)
    assert post(c, "/api/mcp/Web/test").status_code == 422
    assert post(c, "/api/mcp/" + "a" * 40 + "/test").status_code == 422
    assert post(c, "/api/mcp", {"name": "web", "url": URL, "key": "secret"}).status_code == 422
    assert (
        post(c, "/api/mcp", {"name": "web", "url": "https://x.example.com/" + "a" * 600}).status_code == 422
    )
    assert fake.rows == {}


def test_only_our_own_page_may_change_anything() -> None:
    fake = FakeMcp()
    c = client(fake)
    no_header = post(c, "/api/mcp", {"name": "web", "url": URL}, headers={})
    other_site = post(
        c, "/api/mcp", {"name": "web", "url": URL}, headers={**OURS, "Origin": "https://evil.example"}
    )
    assert (no_header.status_code, other_site.status_code) == (403, 403)
    assert fake.rows == {}


def test_a_database_failure_is_a_503_not_a_crash() -> None:
    fake = FakeMcp()
    fake.broken = True
    response = client(fake).get("/api/mcp")
    assert (response.status_code, response.json()) == (503, {"detail": "mcp.store_unavailable"})


# ---- slice 2: the key, approving, switching off

KEY = "mcp-key-" + "q" * 32
PRINT = "c" * 64


def added(fake: FakeMcp | None = None) -> tuple[FakeMcp, TestClient]:
    fake = fake or FakeMcp()
    c = client(fake)
    post(c, "/api/mcp", {"name": "web", "url": URL})
    post(c, "/api/mcp/web/test")
    return fake, c


def test_a_key_is_saved_only_once_signed_and_never_shown_again() -> None:
    fake, c = added()
    options = post(c, "/api/mcp/web/key/options", {"key": KEY})
    assert options.json() == {"options": {"challenge": "key:web"}}
    unsigned = post(c, "/api/mcp/web/key", {"key": KEY})
    assert (unsigned.status_code, unsigned.json()) == (409, {"detail": "mcp.needs_passkey"})
    saved = post(c, "/api/mcp/web/key", {"key": KEY, "credential": {"signed": "key:web"}})
    assert saved.status_code == 200
    assert saved.json()["servers"][0]["key_saved_at"] == "2026-10-28T12:00:00Z"
    assert KEY not in saved.text
    assert KEY not in c.get("/api/mcp").text
    assert list(fake.keys.values()) == [KEY]


def test_a_wrong_signature_saves_no_key() -> None:
    fake, c = added()
    refused = post(c, "/api/mcp/web/key", {"key": KEY, "credential": {"signed": "key:other"}})
    assert (refused.status_code, refused.json()) == (409, {"detail": "mcp.passkey_failed"})
    assert fake.keys == {}


def test_a_refused_key_is_never_echoed_back() -> None:
    _, c = added()
    unknown = post(c, "/api/mcp/nobody/key/options", {"key": KEY})
    assert (unknown.status_code, unknown.json()) == (409, {"detail": "mcp.unknown_server"})
    assert KEY not in unknown.text
    shaped = post(c, "/api/mcp/web/key", {"key": KEY, "extra": 1})
    assert shaped.status_code == 422
    assert KEY not in shaped.text


def test_approving_sends_the_list_seen_and_the_ticks_and_needs_the_signature() -> None:
    _fake, c = added()
    body = {"fingerprint": PRINT, "read_only": ["search"]}
    options = post(c, "/api/mcp/web/approve/options", body)
    assert options.json() == {"options": {"challenge": "approve:web:search"}}
    unsigned = post(c, "/api/mcp/web/approve", body)
    assert (unsigned.status_code, unsigned.json()) == (409, {"detail": "mcp.needs_passkey"})
    done = post(c, "/api/mcp/web/approve", {**body, "credential": {"signed": "approve:web:search"}})
    server = done.json()["servers"][0]
    assert server["status"] == "approved"
    assert server["approval"] == {"at": "2026-10-28T12:00:00Z", "fingerprint": PRINT, "read_only": ["search"]}


def test_a_list_changed_since_the_page_loaded_is_refused() -> None:
    _, c = added()
    stale = post(c, "/api/mcp/web/approve/options", {"fingerprint": "d" * 64, "read_only": []})
    assert (stale.status_code, stale.json()) == (409, {"detail": "mcp.list_changed"})


def test_a_badly_shaped_approval_is_refused_before_anything_runs() -> None:
    fake, c = added()
    for body in (
        {"fingerprint": "not-a-fingerprint", "read_only": []},
        {"fingerprint": PRINT, "read_only": ["x"] * 501},
        {"fingerprint": PRINT, "read_only": [], "status": "approved"},
    ):
        assert post(c, "/api/mcp/web/approve", body).status_code == 422
    assert fake.signed == []


def test_switching_off_needs_no_signature() -> None:
    _fake, c = added()
    post(
        c,
        "/api/mcp/web/approve",
        {"fingerprint": PRINT, "read_only": [], "credential": {"signed": "approve:web:"}},
    )
    off = post(c, "/api/mcp/web/off")
    assert off.json()["servers"][0]["status"] == "requested"
    again = post(c, "/api/mcp/web/off")
    assert (again.status_code, again.json()) == (409, {"detail": "mcp.not_on"})
    assert post(c, "/api/mcp/nobody/off").status_code == 404


def test_the_new_routes_are_for_our_own_page_only() -> None:
    fake, c = added()
    foreign = {**OURS, "Origin": "https://evil.example"}
    for path, body in (
        ("/api/mcp/web/key/options", {"key": KEY}),
        ("/api/mcp/web/key", {"key": KEY, "credential": {"signed": "key:web"}}),
        ("/api/mcp/web/approve/options", {"fingerprint": PRINT, "read_only": []}),
        (
            "/api/mcp/web/approve",
            {"fingerprint": PRINT, "read_only": [], "credential": {"signed": "approve:web:"}},
        ),
        ("/api/mcp/web/off", {}),
    ):
        assert post(c, path, body, headers=foreign).status_code == 403
        assert post(c, path, body, headers={}).status_code == 403
    assert fake.keys == {}
    assert fake.rows["web"].status == "requested"


def test_without_a_database_the_new_routes_say_so() -> None:
    c = client(None)
    refused = post(c, "/api/mcp/web/off")
    assert (refused.status_code, refused.json()) == (503, {"detail": "mcp.not_available"})
