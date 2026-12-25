"""Requests that never end: over real sockets, against the real server, with the real start and stop."""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn

from desk import guard, main
from desk.api import create_app
from desk.config import Settings
from desk.guard import _Bodies, _Held, _Refused
from desk.limits import total_micro
from desk.store import Store
from tests.customer_desk.test_desk_availability import ANSWER, ORGANISER, REAL, two_logins
from tests.customer_desk.world import NAME, PASSWORD, Claude, key


class Server:
    """The app as ``main`` serves it, on a free port of this computer."""

    def __init__(self, server: uvicorn.Server, app: guard.Guard, store: Store, port: int) -> None:
        self.server, self.app, self.store, self.port = server, app, store, port
        self.site = f"http://localhost:{port}"
        self.thread = threading.Thread(target=server.run)
        self.opened: list[socket.socket | httpx.Client] = []

    @property
    def held(self) -> int:
        return len(self.app.bodies.held)

    def browser(self, address: str, login: tuple[str, str] | None = None) -> httpx.Client:
        headers = {"X-AgentZaaheen-Request": "1", "Origin": self.site, "CF-Connecting-IP": address}
        http = httpx.Client(base_url=self.site, headers=headers, timeout=20)
        self.opened.append(http)
        if login:
            answer = http.post("/api/session", json={"username": login[0], "password": login[1]})
            assert answer.status_code == 204, answer.text
            http.headers["Cookie"] = answer.headers["set-cookie"].split(";")[0]  # plain http, so by hand
        return http

    def slow(
        self, address: str, size: int, sent: bytes = b"{", *, cookie: str = "", path: str = "run"
    ) -> socket.socket:
        """A request that says how much will come, sends a little and then nothing."""
        line = socket.create_connection(("127.0.0.1", self.port), timeout=20)
        self.opened.append(line)
        line.sendall(
            f"POST /api/{path} HTTP/1.1\r\nHost: localhost:{self.port}\r\nOrigin: {self.site}\r\n"
            f"X-AgentZaaheen-Request: 1\r\nCF-Connecting-IP: {address}\r\nCookie: {cookie}\r\n"
            f"Content-Type: application/json\r\nContent-Length: {size}\r\n\r\n".encode()
            + sent
        )
        return line


def answer_of(line: socket.socket) -> tuple[int, str]:
    """What came back, read until the server closes the connection."""
    raw = b""
    with line:
        while piece := line.recv(4_096):
            raw += piece
    head, _, body = raw.partition(b"\r\n\r\n")
    return int(head.split()[1]), json.loads(body)["detail"]


@contextmanager
def serving(tmp_path: Path, claude: Claude | None = None) -> Iterator[Server]:
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    settings = Settings(
        site=f"http://localhost:{port}", port=port, behind_tunnel=True, web_folder=Path("no-such-folder")
    )
    store = Store(tmp_path / "desk.sqlite3")
    app = create_app(
        settings, store, login=two_logins, key=key, transport=claude or Claude(), first_page=True
    )
    assert isinstance(app, guard.Guard)
    config = uvicorn.Config(
        app, port=port, access_log=False, log_config=None, timeout_graceful_shutdown=main.STREAM_SECONDS
    )
    running = Server(uvicorn.Server(config), app, store, port)
    running.thread.start()
    try:
        until(lambda: running.server.started)
        yield running
    finally:
        for one in running.opened:
            one.close()
        running.server.should_exit = True
        running.thread.join(30)
        store.close()


def until(true: Callable[[], bool], seconds: float = 20) -> None:
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end
        time.sleep(0.01)


def test_a_body_that_never_comes_is_given_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard, "BODY_SECONDS", 1.0)
    with serving(tmp_path) as server:
        began = time.monotonic()
        line = server.slow("203.0.113.1", 500, path="session")
        until(lambda: server.held == 1)
        for _ in range(4):  # a byte now and then does not buy more time
            time.sleep(0.2)
            line.sendall(b" ")
        assert answer_of(line) == (408, "request.slow")
        assert time.monotonic() - began < 5
        assert server.held == 0


def test_a_caller_who_goes_away_is_forgotten_at_once(tmp_path: Path) -> None:
    with serving(tmp_path) as server:
        lines = [server.slow("203.0.113.1", 500, path="session") for _ in range(5)]
        until(lambda: server.held == 5)
        for line in lines:
            line.close()
        until(lambda: server.held == 0, 5)


def test_one_address_holds_ten_and_others_go_on(tmp_path: Path) -> None:
    with serving(tmp_path) as server:
        lines = [server.slow("203.0.113.1", 500, path="session") for _ in range(10)]
        until(lambda: server.held == 10)
        assert answer_of(server.slow("203.0.113.1", 500, path="session")) == (503, "request.busy")
        server.browser("203.0.113.2", (NAME, PASSWORD))
        for line in lines:
            line.close()


def test_without_a_session_nothing_large_is_even_read(tmp_path: Path) -> None:
    with serving(tmp_path) as server:
        lines = [
            server.slow(f"203.0.113.{n}", 102_400, b"a" * 60_000, path="files?name=a.txt") for n in range(30)
        ]
        assert {answer_of(line) for line in lines} == {(401, "login.needed")}
        assert server.held == 0
        assert answer_of(server.slow("203.0.113.90", 9_000, path="session")) == (413, "request.too_large")
        guest = server.browser("203.0.113.91", (NAME, PASSWORD))
        cookie = guest.headers["Cookie"]
        huge = server.slow("203.0.113.91", 200_000, b"a", cookie=cookie, path="files?name=a.txt")
        assert answer_of(huge) == (413, "file.too_large")
        assert guest.post("/api/files?name=a.txt", content=b"a lamp\n" * 1_500).status_code == 200


def test_an_organiser_gets_in_and_works_while_every_place_is_held(tmp_path: Path) -> None:
    with serving(tmp_path, Claude(turns=[ANSWER])) as server:
        cookies = [server.browser(f"198.51.100.{n}", (NAME, PASSWORD)).headers["Cookie"] for n in range(4)]
        lines = [server.slow(f"203.0.113.{n % 8}", 500, path="session") for n in range(40)]
        lines += [server.slow(f"198.51.100.{n % 4}", 500, cookie=cookies[n % 4]) for n in range(40)]
        until(lambda: server.held == 80)
        judge = server.browser("192.0.2.1", ORGANISER)  # at once: an address that held five gave one up
        assert server.held == 79
        assert judge.post("/api/files?name=a.txt", content=b"a lamp\n" * 9_000).status_code == 413  # lines
        assert judge.post("/api/files?name=a.txt", content=b"a lamp\n" * 1_500).status_code == 200
        assert judge.post("/api/desk/chat", json={"message": "Hello"}).status_code == 202
        assert server.held == 79
        for line in lines:
            line.close()


def test_a_stop_with_an_open_page_is_quick_and_settles_the_calls(tmp_path: Path) -> None:
    with serving(tmp_path, Claude(turns=[ANSWER], wait=3.0)) as server:
        me = server.browser("203.0.113.1", (NAME, PASSWORD))
        with me.stream("GET", "/api/events") as events:
            assert events.status_code == 200
            assert me.post("/api/desk/chat", json={"message": "Hello"}).status_code == 202
            until(lambda: total_micro(server.store) > 0)
            began = time.monotonic()
            server.server.should_exit = True
            server.thread.join(20)
        assert not server.thread.is_alive()
        assert time.monotonic() - began < main.STREAM_SECONDS + 5
        assert total_micro(server.store) == REAL


# ---- the places, without a server


def filled(role: str | None, many: int, since: float) -> _Bodies:
    bodies = _Bodies()
    for n in range(many):
        bodies.held.append(_Held(f"visitor {n}", role, since, asyncio.timeout(None)))
    return bodies


async def whole() -> dict[str, Any]:
    return {"type": "http.request", "body": b"{}"}


@pytest.mark.parametrize("role", list(guard.BODIES))
def test_bodies_that_all_came_just_now_do_not_push_each_other_out(role: str | None) -> None:
    async def run() -> None:
        now = asyncio.get_running_loop().time()
        full = filled(role, guard.BODIES[role], now)
        with pytest.raises(_Refused) as caught:
            await full.read(whole, 10, "one more", role)
        assert (caught.value.status, caught.value.code) == (503, "request.busy")
        for other in set(guard.BODIES) - {role}:
            assert await full.read(whole, 10, "one more", other) == b"{}"

    asyncio.run(run())


def test_an_address_never_gains_a_place_by_sending_more() -> None:
    async def run() -> None:
        now = asyncio.get_running_loop().time()
        bodies = _Bodies()
        for n in range(40):
            bodies.held.append(_Held(f"visitor {n % 8}", "guest", now, asyncio.timeout(None)))
        with pytest.raises(_Refused):
            await bodies.read(whole, 10, "visitor 3", "guest")
        assert len(bodies.held) == 40
        with contextlib.suppress(TimeoutError):  # long enough: the slowest makes room for anybody
            async with asyncio.timeout(None) as slowest:
                bodies.held[0] = _Held("visitor 0", "guest", now - 5, slowest)
                assert await bodies.read(whole, 10, "visitor 3", "guest") == b"{}"
                assert slowest.when() == pytest.approx(now, abs=1)
        assert len(bodies.held) == 39

    asyncio.run(run())


def test_there_are_a_hundred_places_in_all() -> None:
    assert sum(guard.BODIES.values()) == 100


def test_organisers_who_share_an_address_are_not_counted_by_it() -> None:
    async def run() -> None:
        bodies = _Bodies()
        now = asyncio.get_running_loop().time()
        for role in ["guest"] * 10 + ["organiser"] * 15:
            bodies.held.append(_Held("office", role, now, asyncio.timeout(None)))
        assert await bodies.read(whole, 10, "office", "organiser") == b"{}"
        with pytest.raises(_Refused):
            await bodies.read(whole, 10, "office", None)

    asyncio.run(run())
