"""The app as ``main`` serves it: the first page's routes, a way round the owner's yes, are not there."""

from __future__ import annotations

import inspect
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from desk import api
from desk import main as module
from desk.config import Settings
from desk.store import Store
from tests.customer_desk.live_page import L, refused
from tests.customer_desk.world import SITE, Visitor, login, running

UI = Path(__file__).resolve().parents[2] / "apps" / "customer-desk" / "ui" / "src"
FIRST_PAGE = {
    ("POST", "/api/session/end"), ("GET", "/api/desk"), ("POST", "/api/run"),
    ("POST", "/api/files/sample"), ("GET", "/api/files/{file_id}"), ("POST", "/api/files/{file_id}/remove"),
    ("POST", "/api/proposals/{proposal_id}/edit"), ("POST", "/api/proposals/{proposal_id}/approve"),
    ("POST", "/api/proposals/{proposal_id}/turn-down"), ("POST", "/api/emails"),
    ("POST", "/api/emails/{email_id}/prepare"), ("POST", "/api/emails/{email_id}/handled"),
    ("POST", "/api/emails/{email_id}/not-important"), ("POST", "/api/lessons/{lesson_id}"),
    ("POST", "/api/setup/start"), ("POST", "/api/setup/scout"), ("POST", "/api/setup/team"),
    ("POST", "/api/setup/finish"), ("POST", "/api/setup/skip"), ("POST", "/api/connections/{name}"),
    ("POST", "/api/desk/chat"), ("POST", "/api/desk/chat/clear"),
}  # fmt: skip


def routes(*, first_page: bool) -> set[tuple[str, str]]:
    settings = Settings(site=SITE, web_folder=Path("no-such-folder"))
    app = api.create_app(settings, Store(":memory:"), login=login, first_page=first_page)
    return {
        (method, route.path)
        for route in app._app.routes  # type: ignore[attr-defined]  # the app behind its guard
        for method in getattr(route, "methods", None) or ()
        if method != "HEAD"
    }


@pytest.fixture(scope="module")
def me() -> Iterator[Visitor]:
    with running(first_page=False) as world:
        yield world.visitor()


def test_the_list_of_the_first_pages_routes_is_whole() -> None:
    assert routes(first_page=True) - routes(first_page=False) == FIRST_PAGE


@pytest.mark.parametrize(("method", "path"), sorted(FIRST_PAGE))
def test_the_real_app_has_none_of_them(me: Visitor, method: str, path: str) -> None:
    address = re.sub(r"{\w+}", "x", path)
    answer = me.http.get(address) if method == "GET" else me.http.post(address, json={})
    if path == "/api/connections/{name}":  # the dashboard's own address for a key: closed in the demo
        assert refused(answer) == (409, "demo.not_here")
    else:
        assert refused(answer) == (404, "request.unknown")


def test_main_never_asks_for_them() -> None:
    assert "first_page" not in inspect.getsource(module)
    assert inspect.signature(api.create_app).parameters["first_page"].default is False


def test_every_address_the_demos_own_page_calls_is_there(me: Visitor) -> None:
    called = {
        path
        for file in UI.glob("*.ts*")
        for path in re.findall(r"[`\"'](/api/[\w/-]+)", file.read_text(encoding="utf-8"))
        if not path.endswith("/")
    }
    assert {
        "/api/desk/reset",
        "/api/events",
        "/api/demo",
        "/api/session",
        "/api/files",
        "/api/platform",
    } <= called
    there = {path for _, path in routes(first_page=False)}
    assert called <= there
    assert me.http.get("/api/health").status_code == 204
    assert me.http.post("/api/files", params={"name": "a.txt"}, content=b"Lamps").status_code == 200
    assert me.http.get(f"/api/{L}folders").status_code == 200
    assert me.post("desk/reset").status_code == 204
