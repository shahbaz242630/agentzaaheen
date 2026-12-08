"""The web door with a site address (ADR-042 §8, slice 5): hosts, origins, the cookie and the first passkey.

Out of the box only localhost is answered. With a site address saved and sign-in on, its exact host is
answered too, both at once; its writes need its own origin exactly, its cookie is Secure, the first
passkey can never be made there (nor through any proxy), and a mailbox's redirect address is the site's.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.api.registry import registry_page
from agentzaaheen.core.api.session import COOKIE, SessionGate
from agentzaaheen.core.api.sites import PROXY_HEADERS, SiteDoor, base_here, origin_here, secure_here
from agentzaaheen.core.auth import Site, Sites, current_site, site_of
from agentzaaheen.core.policy import Principal, SavedSite, SiteVerdict
from tests.unit.test_api_session import GOOD, NOW, Clock, FakeSignIns
from tests.unit.test_api_switches import REGISTRY, FakeSwitches
from tests.unit.test_log_door_lines import lines

LOCAL = Site(origin="http://localhost:8765")
SITE = "https://team.example.com"
AT_SITE = {REQUEST_HEADER: "1", "Origin": SITE}
AT_LOCAL = {REQUEST_HEADER: "1", "Origin": "http://localhost:8765"}


def sites(address: str | None = SITE) -> Sites:
    return Sites(LOCAL, None if address is None else site_of(address))


def app_with(
    tmp_path: Path,
    found: Sites,
    *,
    sign_in: bool = True,
    switches: FakeSwitches | None = None,
    site_address: Any = None,
) -> FastAPI:
    (tmp_path / "index.html").write_text("<!doctype html><title>Agent Zaaheen</title>", encoding="utf-8")
    return create_app(
        SamplePortfolio(NOW),
        static_dir=tmp_path,
        registry=registry_page(REGISTRY, {}),
        switches=switches,
        sites=found,
        session=SessionGate(FakeSignIns(), Clock()) if sign_in else None,
        site_address=site_address,
    )


def at(app: FastAPI, base: str, *, client: str = "127.0.0.1") -> TestClient:
    return TestClient(app, base_url=base, client=(client, 50000))


# ---- hosts


@pytest.mark.parametrize(
    "base", ["http://localhost:8765", "http://127.0.0.1:8765", "http://team.example.com"]
)
def test_localhost_and_the_site_address_are_both_answered(tmp_path: Path, base: str) -> None:
    client = at(app_with(tmp_path, sites()), base)
    assert client.get("/").status_code == 200
    assert client.get("/api/session").json() == {"required": True, "signed_in": False}


@pytest.mark.parametrize(
    "base",
    ["http://evil.example.net", "http://team.example.com.evil.example.net", "http://xteam.example.com"],
)
def test_any_other_host_is_refused_before_any_route(
    tmp_path: Path, base: str, capsys: pytest.CaptureFixture[str]
) -> None:
    client = at(app_with(tmp_path, sites()), base)
    for path in ("/", "/api/session", "/api/passkey"):
        response = client.get(path)
        assert (response.status_code, response.text) == (400, "Invalid host header")
    assert lines(capsys, "site_host_refused")


def test_with_no_site_address_only_localhost_is_answered(tmp_path: Path) -> None:
    app = app_with(tmp_path, sites(None))
    assert at(app, "http://localhost:8765").get("/").status_code == 200
    assert at(app, "http://team.example.com").get("/").status_code == 400


def test_a_copy_with_no_sign_in_never_answers_the_site_address(tmp_path: Path) -> None:
    # Without sign-in every request acts as the owner: such a copy answers this computer only.
    app = app_with(tmp_path, sites(), sign_in=False)
    assert at(app, "http://localhost:8765").get("/api/workspaces").status_code == 200
    assert at(app, "http://team.example.com").get("/api/workspaces").status_code == 400


def test_a_new_site_address_is_answered_at_once_and_a_removed_one_at_once_refused(tmp_path: Path) -> None:
    found = sites(None)
    app = app_with(tmp_path, found)
    assert at(app, "http://team.example.com").get("/").status_code == 400
    found.set_remote(SITE)
    assert at(app, "http://team.example.com").get("/").status_code == 200
    found.set_remote("https://other.example.org")
    assert at(app, "http://team.example.com").get("/").status_code == 400
    assert at(app, "http://other.example.org").get("/").status_code == 200
    found.set_remote(None)
    assert at(app, "http://other.example.org").get("/").status_code == 400


def test_an_app_built_without_sites_answers_localhost_only(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<!doctype html>", encoding="utf-8")
    app = create_app(SamplePortfolio(NOW), static_dir=tmp_path)
    assert at(app, "http://localhost").get("/").status_code == 200
    assert at(app, "http://team.example.com").get("/").status_code == 400


# ---- origins


def test_at_the_site_a_write_needs_the_site_address_as_its_origin(tmp_path: Path) -> None:
    client = at(app_with(tmp_path, sites()), "http://team.example.com")
    ok = client.post("/api/session/options", json={}, headers=AT_SITE)
    assert ok.status_code == 200
    for headers in (
        {REQUEST_HEADER: "1"},  # no Origin: never at the site address
        {REQUEST_HEADER: "1", "Origin": "http://team.example.com"},  # not https
        {REQUEST_HEADER: "1", "Origin": "https://team.example.com:8443"},
        {REQUEST_HEADER: "1", "Origin": "https://evil.example.net"},
        AT_LOCAL,  # the localhost page's origin is not the site's
    ):
        refused = client.post("/api/session/options", json={}, headers=headers)
        assert (refused.status_code, refused.json()["detail"]) == (403, "chat.forbidden")


def test_at_localhost_the_site_address_is_not_an_origin(tmp_path: Path) -> None:
    client = at(app_with(tmp_path, sites()), "http://localhost:8765")
    assert client.post("/api/session/options", json={}, headers=AT_LOCAL).status_code == 200
    refused = client.post("/api/session/options", json={}, headers=AT_SITE)
    assert (refused.status_code, refused.json()["detail"]) == (403, "chat.forbidden")


# ---- the session cookie


def test_signing_in_at_the_site_sets_a_secure_strict_host_only_cookie(tmp_path: Path) -> None:
    client = at(app_with(tmp_path, sites()), "http://team.example.com")
    client.post("/api/session/options", json={}, headers=AT_SITE)
    response = client.post("/api/session", json={"credential": GOOD}, headers=AT_SITE)
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert cookie.startswith(f"{COOKIE}=")
    assert "; secure" in cookie
    assert "samesite=strict" in cookie
    assert "httponly" in cookie
    assert "domain=" not in cookie  # the browser sends it back to this host only
    out = client.post("/api/session/sign-out", json={}, headers=AT_SITE)
    assert "; secure" in out.headers["set-cookie"].lower()


def test_signing_in_at_localhost_keeps_its_plain_http_cookie(tmp_path: Path) -> None:
    client = at(app_with(tmp_path, sites()), "http://localhost:8765")
    client.post("/api/session/options", json={}, headers=AT_LOCAL)
    response = client.post("/api/session", json={"credential": GOOD}, headers=AT_LOCAL)
    cookie = response.headers["set-cookie"].lower()
    assert "; secure" not in cookie
    assert "samesite=strict" in cookie


# ---- the first passkey: never at the site, never through a proxy


def first_run_switches() -> FakeSwitches:
    switches = FakeSwitches()
    switches.first_run_open = True
    return switches


def test_the_first_passkey_is_never_made_at_the_site_address(tmp_path: Path) -> None:
    switches = first_run_switches()
    client = at(app_with(tmp_path, sites(), switches=switches), "http://team.example.com")
    for path, body in (
        ("/api/passkey/first/options", {}),
        ("/api/passkey/first", {"credential": {"id": "n"}}),
    ):
        refused = client.post(path, json=body, headers=AT_SITE)
        assert (refused.status_code, refused.json()["detail"]) == (403, "passkey.not_local")
    assert switches.calls == []


@pytest.mark.parametrize("header", PROXY_HEADERS)
def test_the_first_passkey_is_never_made_through_a_proxy_even_one_that_says_localhost(
    tmp_path: Path, header: str
) -> None:
    # Through a tunnel every request comes from this computer; one that rewrites Host to localhost and a
    # caller forging Origin would otherwise look like this computer's own page.
    switches = first_run_switches()
    client = at(app_with(tmp_path, sites(), switches=switches), "http://localhost:8765")
    refused = client.post("/api/passkey/first/options", json={}, headers={**AT_LOCAL, header: "203.0.113.9"})
    assert (refused.status_code, refused.json()["detail"]) == (403, "passkey.not_local")
    assert switches.calls == []


def test_the_first_passkey_still_works_from_this_computers_own_page(tmp_path: Path) -> None:
    switches = first_run_switches()
    client = at(app_with(tmp_path, sites(), switches=switches), "http://localhost:8765")
    assert client.post("/api/passkey/first/options", json={}, headers=AT_LOCAL).status_code == 200
    assert switches.calls == [("first_run_options", None)]


def test_an_origin_naming_another_host_never_makes_the_first_passkey(tmp_path: Path) -> None:
    switches = first_run_switches()
    client = at(app_with(tmp_path, sites(), switches=switches), "http://localhost:8765")
    forged = {REQUEST_HEADER: "1", "Origin": "http://localhost.evil.example.net:8765"}
    assert client.post("/api/passkey/first/options", json={}, headers=forged).status_code == 403
    assert switches.calls == []


# ---- which site a request came through, for passkeys, cookies and the redirect address


def probe_app(found: Sites) -> FastAPI:
    app = FastAPI()
    app.add_middleware(SiteDoor, sites=found, remote=True)

    @app.get("/probe")
    async def probe(request: Request) -> dict[str, object]:
        site = current_site()
        return {
            "rp_id": None if site is None else site.rp_id,
            "origin": origin_here(request),
            "base": base_here(request),
            "secure": secure_here(request),
        }

    return app


def test_a_request_through_the_site_address_uses_the_site_for_everything() -> None:
    shown = at(probe_app(sites()), "http://team.example.com").get(
        "/probe", headers={"X-Forwarded-Host": "evil.example.net", "X-Forwarded-Proto": "http"}
    )
    assert shown.json() == {
        "rp_id": "team.example.com",
        "origin": SITE,
        "base": SITE,  # the saved address, never a forwarded header
        "secure": True,
    }


def test_a_request_at_localhost_uses_localhost_for_everything() -> None:
    shown = at(probe_app(sites()), "http://localhost:8765").get(
        "/probe", headers={"X-Forwarded-Host": "team.example.com", "X-Forwarded-Proto": "https"}
    )
    assert shown.json() == {
        "rp_id": "localhost",
        "origin": "http://localhost:8765",
        "base": "http://localhost:8765",
        "secure": False,
    }


def test_a_site_with_a_port_keeps_it_in_the_redirect_address() -> None:
    shown = at(probe_app(sites("https://team.example.com:8443")), "http://team.example.com:8443").get(
        "/probe"
    )
    assert shown.json()["base"] == "https://team.example.com:8443"


# ---- the settings routes


class FakeSiteAddress:
    def __init__(self) -> None:
        self.address: str | None = None
        self.calls: list[tuple[str, str | None, Principal]] = []

    async def read(self) -> SavedSite:
        return SavedSite(self.address, None)

    async def options(self, address: str | None, *, principal: Principal) -> dict[str, Any]:
        self.calls.append(("options", address, principal))
        return {"challenge": "site"}

    async def save(
        self, address: str | None, credential: dict[str, Any] | None, *, principal: Principal
    ) -> SiteVerdict:
        self.calls.append(("save", address, principal))
        if credential is None:
            return SiteVerdict.NEEDS_PASSKEY
        self.address = address or None
        return SiteVerdict.SAVED


def signed_in(client: TestClient, headers: dict[str, str]) -> None:
    client.post("/api/session/options", json={}, headers=headers)
    assert client.post("/api/session", json={"credential": GOOD}, headers=headers).status_code == 200


def test_the_site_address_routes_need_a_session_and_say_where_the_page_is_open(tmp_path: Path) -> None:
    fake = FakeSiteAddress()
    app = app_with(tmp_path, sites(), site_address=fake)
    local = at(app, "http://localhost:8765")
    assert local.get("/api/settings/site").status_code == 401
    signed_in(local, AT_LOCAL)
    shown = local.get("/api/settings/site").json()
    assert shown == {
        "switches": True,
        "address": None,
        "opened_at": "http://localhost:8765",
        "changed_at": None,
    }
    asked = local.post("/api/settings/site", json={"address": SITE}, headers=AT_LOCAL)
    assert (asked.status_code, asked.json()["detail"]) == (409, "site.needs_passkey")
    options = local.post("/api/settings/site/options", json={"address": SITE}, headers=AT_LOCAL)
    assert options.json() == {"options": {"challenge": "site"}}
    saved = local.post(
        "/api/settings/site", json={"address": SITE, "credential": {"id": "x"}}, headers=AT_LOCAL
    )
    assert saved.json()["address"] == SITE
    # The browser holds the Secure cookie and sends it back over https (the proxy's side of the tunnel).
    remote = at(app, "https://team.example.com")
    signed_in(remote, AT_SITE)
    assert remote.get("/api/settings/site").json()["opened_at"] == SITE


def test_without_a_database_the_site_address_is_read_only(tmp_path: Path) -> None:
    client = at(app_with(tmp_path, sites(None)), "http://localhost:8765")
    signed_in(client, AT_LOCAL)
    assert client.get("/api/settings/site").json()["switches"] is False
    refused = client.post("/api/settings/site", json={"address": SITE}, headers=AT_LOCAL)
    assert (refused.status_code, refused.json()["detail"]) == (503, "site.read_only")
