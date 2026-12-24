"""One visitor cannot take the demo away from the others: money, desks, time, disk and connections."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from starlette.requests import ClientDisconnect

from desk import api, repository
from desk.config import SecretMissingError, Settings, read_logins
from desk.limits import Budget, LimitError, total_micro
from desk.repository import Repositories, RepositoryError
from desk.shift import Plan
from desk.store import Store
from tests.customer_desk.test_desk_repository import GitHub
from tests.customer_desk.world import HEADERS, Claude, Clock, Visitor, World, login, message, running

ANSWER = {"do": "answer", "text": "Hello to you.", "used": []}
REAL = 1_000 * 2 + 100 * 10  # what the stand-in's counts cost, in millionths of a USD
ORGANISER = ("the-organisers", "their-password")


def two_logins() -> list[tuple[SecretStr, SecretStr]]:
    return [*login(), (SecretStr(ORGANISER[0]), SecretStr(ORGANISER[1]))]


def parts(world: World) -> api.World:
    inner: api.World = world.app._app.state.world
    return inner


def settled(world: World) -> list[int | None]:
    with world.store.tx() as tx:
        return [row["settled_micro"] for row in tx.all("SELECT settled_micro FROM spend ORDER BY id")]


def until(true: Callable[[], bool]) -> None:
    end = time.monotonic() + 20
    while not true():
        assert time.monotonic() < end
        time.sleep(0.01)


def at(world: World, address: str, *, organiser: bool = False, signed_in: bool = True) -> Visitor:
    """A browser at an address of its own."""
    me = world.visitor(signed_in=False)
    me.http.headers["CF-Connecting-IP"] = address
    if signed_in:
        assert enter(me, organiser=organiser).status_code == 204
    return me


def enter(me: Visitor, *, organiser: bool = False) -> httpx.Response:
    if not organiser:
        return me.sign_in()
    return me.post("session", {"username": ORGANISER[0], "password": ORGANISER[1]})


# ---- a call that began is settled at its real cost


@pytest.mark.parametrize("path", ["chat/clear", "desk/reset", "session/end"])
def test_dropping_a_call_does_not_write_down_its_worst_case(path: str) -> None:
    with running(Claude(turns=[ANSWER], wait=0.3)) as world:
        me = world.visitor()
        assert me.post("chat", {"message": "Hello"}).status_code == 202
        until(lambda: len(world.claude.requests) == 1)
        assert me.post(path).status_code == 204
        assert settled(world) == [None]
        until(lambda: settled(world) == [REAL])
        assert total_micro(world.store) == REAL


def test_skipping_the_scout_settles_its_call_too() -> None:
    with running(Claude(turns=[ANSWER], wait=0.3)) as world:
        me = world.visitor()
        me.post("setup/start", {"source": "sample"})
        until(lambda: len(world.claude.requests) == 1)
        assert me.post("setup/skip").status_code == 204
        until(lambda: settled(world) == [REAL])


def test_a_dropped_call_without_counts_still_keeps_its_whole_reservation() -> None:
    with running(Claude(turns=[message("{}", usage={"output_tokens": 5})], wait=0.2)) as world:
        me = world.visitor()
        me.post("chat", {"message": "Hello"})
        until(lambda: len(world.claude.requests) == 1)
        me.post("chat/clear")
        until(lambda: parts(world).model.open_calls(_desk(world)) == 0)
        assert settled(world) == [None]
        assert total_micro(world.store) > 10 * REAL


def test_a_call_dropped_before_it_left_costs_nothing() -> None:
    with running(Claude(turns=[ANSWER], wait=0.4), calls_at_once=1) as world:
        first, second = world.visitor(), world.visitor()
        first.post("chat", {"message": "Hello"})
        until(lambda: len(world.claude.requests) == 1)
        second.post("chat", {"message": "Hello"})
        second.post("chat/clear")
        until(lambda: settled(world) == [REAL])
        assert len(world.claude.requests) == 1


def test_clearing_again_and_again_is_stopped_while_calls_are_on_their_way() -> None:
    with running(Claude(turns=[ANSWER], wait=1.0)) as world:
        me = world.visitor()
        codes = []
        for _ in range(6):
            codes.append(me.post("chat", {"message": "Hello"}).status_code)
            until(lambda: len(world.claude.requests) == min(len(codes), 4))
            me.post("chat/clear")
        assert codes == [202] * 4 + [409] * 2


def test_stopping_the_app_waits_for_the_calls_and_settles_them() -> None:
    store = Store(":memory:")
    with running(Claude(turns=[ANSWER], wait=0.3), store=store) as world:
        world.visitor().post("chat", {"message": "Hello"})
        until(lambda: len(world.claude.requests) == 1)
    assert total_micro(store) == REAL


def _desk(world: World) -> str:
    with world.store.tx() as tx:
        return str(tx.all("SELECT id FROM desks")[0]["id"])


# ---- one address


def test_an_address_opens_only_so_many_desks_a_day_also_after_a_restart(tmp_path: Path) -> None:
    file, clock = tmp_path / "desk.sqlite3", Clock()
    how: dict[str, Any] = {"behind_tunnel": True, "visitor_desks": 3, "clock": clock}
    store = Store(file)
    with running(store=store, **how) as world:
        for _ in range(2):
            at(world, "203.0.113.1")
    store.close()
    store = Store(file)
    with running(store=store, **how) as world:
        me = at(world, "203.0.113.1")
        refused = enter(me)
        assert (refused.status_code, refused.json()) == (429, {"detail": "login.many"})
        assert me.desk()["emails"]  # the desk they have is still theirs
        at(world, "203.0.113.2")
        clock.pass_(days=1)
        at(world, "203.0.113.1")
        with store.tx() as tx:
            kept = str([tuple(row) for row in tx.all("SELECT * FROM visits")])
            kept += str([tuple(row) for row in tx.all("SELECT * FROM desks")])
        assert "203.0.113" not in kept
    store.close()


def test_an_address_has_its_share_of_the_days_money_whatever_desk_it_uses() -> None:
    with running(Claude(turns=[ANSWER]), behind_tunnel=True, visitor_usd=0.2) as world:
        me = at(world, "203.0.113.1")
        me.post("chat", {"message": "Hello"})
        until(lambda: REAL in settled(world) and None not in settled(world))
        with world.store.tx() as tx:
            tx.run("UPDATE spend SET settled_micro = 190000")
        for one in (me, at(world, "203.0.113.1")):
            answer = one.post("chat", {"message": "Hello"})
            assert (answer.status_code, answer.json()) == (429, {"detail": "limit.visitor"})
        assert at(world, "203.0.113.2").post("chat", {"message": "Hello"}).status_code == 202
        world.clock.pass_(days=1)
        assert at(world, "203.0.113.1").post("chat", {"message": "Hello"}).status_code == 202


# ---- when every desk is open


def test_the_longest_idle_desk_makes_room_and_one_just_used_never_does() -> None:
    with running(behind_tunnel=True, desks_open=2) as world:
        old, busy = at(world, "203.0.113.1"), at(world, "203.0.113.2")
        world.clock.pass_(minutes=20)
        busy.desk()
        world.clock.pass_(minutes=11)
        new = at(world, "203.0.113.3")
        assert old.http.get("/api/desk").status_code == 401
        assert new.desk()["emails"]
        assert busy.desk()["emails"]
        full = enter(at(world, "203.0.113.4", signed_in=False))
        assert (full.status_code, full.json()) == (503, {"detail": "login.full"})


def test_an_open_page_that_only_listens_does_not_count_as_use() -> None:
    with running() as world:
        me = world.visitor()
        desks, token = parts(world).desks, me.http.cookies["__Host-desk"]
        world.clock.pass_(minutes=31)
        assert desks.version(_desk(world), token) is not None
        with world.store.tx() as tx:
            before = tx.all("SELECT used_at, created_at FROM desks")[0]
        assert before["used_at"] == before["created_at"]
        assert desks.version(_desk(world), "another") is None


# ---- the organisers' own login


def test_visitors_cannot_lock_the_organisers_out() -> None:
    how: dict[str, Any] = {
        "behind_tunnel": True, "desks_open": 1, "visitor_desks": 1, "day_usd": 1.0, "organiser_day_usd": 0.4,
        "month_usd": 2.0, "organiser_month_usd": 0.5, "logins": two_logins,
    }  # fmt: skip
    with running(Claude(turns=[ANSWER]), **how) as world:
        guest = at(world, "203.0.113.1")
        guest.post("chat", {"message": "Hello"})
        until(lambda: REAL in settled(world) and None not in settled(world))
        with world.store.tx() as tx:
            tx.run("UPDATE spend SET settled_micro = 590000")
        assert guest.post("chat", {"message": "Hello"}).json() == {"detail": "limit.day"}
        for more in range(1, 4):  # the same address, every guests' desk open, their money gone
            judge = at(world, "203.0.113.1", organiser=True)
            assert judge.post("chat", {"message": "Hello"}).status_code == 202
            until(lambda more=more: settled(world).count(REAL) == more)  # type: ignore[misc]  # bound now
        assert guest.desk()["emails"]


def budget(store: Store, role: str, name: str, **caps: float) -> Budget:
    with store.tx() as tx:
        tx.run(
            "INSERT INTO desks (id, token_hash, created_at, ends_at, role) VALUES (?, ?, '', '', ?)",
            name,
            name,
            role,
        )
    wide = {"desk_usd": 900.0, "visitor_usd": 900.0, "desk_calls": 9_000}
    return Budget(store, Settings.model_validate({**wide, **caps}), Clock(), organisers=True)


def spend_all(one: Budget, desk: str) -> float:
    """How much this desk can still get, in steps of ten cents."""
    got = 0
    while True:
        try:
            one.reserve(desk, 100_000)
        except LimitError:
            return got / 10
        got += 1


@pytest.mark.parametrize(
    ("first", "guests", "organisers"),
    [("guest", 3.0, 1.0), ("organiser", 0.0, 4.0)],
)
def test_the_reserve_is_inside_the_caps(first: str, guests: float, organisers: float) -> None:
    caps = {"day_usd": 4.0, "month_usd": 90.0, "organiser_day_usd": 1.0, "organiser_month_usd": 9.0}
    store = Store(":memory:")
    guest, judge = budget(store, "guest", "g", **caps), budget(store, "organiser", "o", **caps)
    got = {}
    for role in (first, "organiser" if first == "guest" else "guest"):
        got[role] = spend_all(guest, "g") if role == "guest" else spend_all(judge, "o")
    assert got == {"guest": guests, "organiser": organisers}
    assert total_micro(store) == 4_000_000


def test_what_the_organisers_used_of_theirs_is_not_kept_twice() -> None:
    caps = {"day_usd": 40.0, "month_usd": 4.0, "organiser_day_usd": 1.0, "organiser_month_usd": 1.0}
    store = Store(":memory:")
    guest, judge = budget(store, "guest", "g", **caps), budget(store, "organiser", "o", **caps)
    for _ in range(6):
        judge.reserve("o", 100_000)
    assert spend_all(guest, "g") == 3.0  # 4.0 in all, 0.6 used and 0.4 still kept
    assert spend_all(judge, "o") == 0.4
    assert total_micro(store) == 4_000_000


def test_the_warnings_watch_the_visitors_part_too(capsys: pytest.CaptureFixture[str]) -> None:
    store = Store(":memory:")
    guest = budget(
        store, "guest", "g", day_usd=4.0, month_usd=90.0, organiser_day_usd=2.0, organiser_month_usd=9.0
    )
    for _ in range(10):
        guest.reserve("g", 100_000)
    assert '"period": "2026-12-23 visitors"' in capsys.readouterr().err


def test_without_a_second_login_nothing_is_kept_back_and_the_file_is_checked(tmp_path: Path) -> None:
    with running(day_usd=20.0) as world:
        assert parts(world).login == login
    file = tmp_path / "login"
    for held, good in (
        ("a\nb", 1), ("a\nb\nc\nd", 2), ("a\nb\nc", None), ("a\nb\na\nd", None), ("a", None),
    ):  # fmt: skip
        file.write_text(held, encoding="utf-8")
        settings = Settings(login_file=file)
        if good is None:
            with pytest.raises(SecretMissingError):
                read_logins(settings)
        else:
            assert len(read_logins(settings)) == good
    for much in ({"organiser_day_usd": 40.0}, {"organiser_month_usd": 150.0}):
        settings = Settings.model_validate(much)
        Budget(Store(":memory:"), settings, Clock())  # nothing is kept, so it does not matter
        with pytest.raises(ValueError, match="less than the whole"):
            Budget(Store(":memory:"), settings, Clock(), organisers=True)


# ---- GitHub


def test_a_large_list_is_refused_and_never_holds_up_the_app() -> None:
    many = GitHub({f"{'d' * 40}{n}/{n}": "" for n in range(9_000)})

    async def look() -> tuple[float, str]:
        reader = Repositories(Clock(), time.monotonic, many)
        longest, last = 0.0, time.perf_counter()
        task = asyncio.create_task(reader.read("a/b"))
        while not task.done():
            await asyncio.sleep(0.005)
            longest, last = max(longest, time.perf_counter() - last), time.perf_counter()
        with pytest.raises(RepositoryError) as caught:
            task.result()
        return longest, caught.value.code

    longest, code = asyncio.run(look())
    assert (longest < 2.0, code) == (True, "repository.too_large")
    assert repository._POLICY.max_response_bytes == 500 * 1024


def test_repositories_are_read_one_at_a_time_and_counted_by_address() -> None:
    at_work: list[int] = [0, 0]

    class Watched(GitHub):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            at_work[0] += 1
            at_work[1] = max(at_work)
            await asyncio.sleep(0.01)
            at_work[0] -= 1
            return await super().handle_async_request(request)

    async def three() -> None:
        reader = Repositories(Clock(), time.monotonic, Watched())
        await asyncio.gather(*(reader.read(f"a/b{n}") for n in range(3)))

    asyncio.run(three())
    assert at_work[1] == 1
    with running(github=GitHub(status=404), behind_tunnel=True) as world:
        first, second, other = at(world, "203.0.113.1"), at(world, "203.0.113.1"), at(world, "203.0.113.2")
        wish = {"source": "repository", "repository": "a/b"}
        codes = [one.post("setup/start", wish).status_code for one in (first, second) for _ in range(3)]
        assert codes == [404] * 5 + [429]
        assert other.post("setup/start", wish).status_code == 404


# ---- free work, steps and history


def test_free_runs_are_counted_and_a_reset_gives_none_back() -> None:
    with running(free_runs=2) as world:
        me = world.visitor()
        me.work("website")
        me.post("desk/reset")
        me.work("report")
        answer = me.post("run", {"job": "report"})
        assert (answer.status_code, answer.json()) == (429, {"detail": "limit.desk"})
        assert me.post("run", {"job": "inbox"}).status_code == 202


def test_steps_and_history_keep_only_the_newest() -> None:
    with running() as world:
        me = world.visitor()
        desk_id, now = _desk(world), world.clock()
        email = me.desk()["emails"][0]["id"]
        with world.store.tx() as tx:
            for n in range(130):
                tx.job_step(desk_id, "website", now, "read", f"Step {n}", by="code")
                tx.step(desk_id, email, now, "read", f"Step {n}", by="code")
            for n in range(1_100):
                tx.history(desk_id, now, "code", f"Line {n}")
            assert tx.number("SELECT COUNT(*) FROM history") == 1_000
        desk = me.desk()
        steps = desk["website"]["steps"]
        assert (len(steps), steps[0]["text"], steps[-1]["text"]) == (100, "Step 30", "Step 129")
        assert len(next(e for e in desk["emails"] if e["id"] == email)["steps"]) == 100


# ---- connections, half requests and other peoples' tasks


def raw(
    world: World, me: Visitor, path: str, sent: list[dict[str, Any]], **change: str
) -> list[dict[str, Any]]:
    """One request as the server hands it over, to send what no browser library would."""
    out: list[dict[str, Any]] = []
    waiting = iter(sent)

    async def receive() -> dict[str, Any]:
        return next(waiting)

    async def send(piece: Any) -> None:
        out.append(piece)

    names = {
        "host": "desk.test",
        "cookie": f"__Host-desk={me.http.cookies.get('__Host-desk')}",
        **HEADERS,
        **change,
    }
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "path": path,
        "raw_path": path.encode(), "query_string": b"", "root_path": "", "scheme": "https",
        "headers": [(k.lower().encode(), v.encode()) for k, v in names.items()],
        "client": ("127.0.0.1", 1), "server": ("desk.test", 443),
    }  # fmt: skip
    portal = me.http.portal
    assert portal is not None
    portal.call(world.app, scope, receive, send)
    return out


def test_a_request_cut_off_half_way_does_nothing() -> None:
    with running() as world:
        me = world.visitor()
        half: list[dict[str, Any]] = [
            {"type": "http.request", "body": b'{"job": "rep', "more_body": True},
            {"type": "http.disconnect"},
        ]
        assert raw(world, me, "/api/run", half) == []
        assert me.desk()["running"] is False
        assert me.desk()["report"] is None
        assert issubclass(ClientDisconnect, Exception)


@pytest.mark.parametrize("host", ["[", "[::1", "desk.test]", ""])
def test_a_host_that_is_none_is_refused_like_any_other(host: str) -> None:
    with running() as world:
        me = world.visitor()
        start, body = raw(world, me, "/api/run", [{"type": "http.request", "body": b""}], host=host)
        assert (start["status"], body["body"]) == (400, b'{"detail":"request.wrong_host"}')


def test_live_streams_are_counted_before_they_start_and_let_go(monkeypatch: pytest.MonkeyPatch) -> None:
    with running() as world:
        mine, theirs = world.visitor(), world.visitor()
        streams = parts(world).streams
        monkeypatch.setattr(api, "STREAMS_IN_ALL", 7)
        streams.update({"one": 4, "two": 3})
        assert mine.http.get("/api/events").status_code == 429
        streams.clear()
        monkeypatch.setattr(api, "EVENT_STREAM_SECONDS", 0.1)
        assert theirs.http.get("/api/events").status_code == 200
        assert streams == {}

    async def gone() -> None:
        counted = {"d": 1}

        async def pieces() -> Any:
            yield "never asked for"

        async def send(_: Any) -> None:
            raise OSError("the visitor left")

        async def receive() -> dict[str, Any]:
            await asyncio.sleep(30)
            return {}

        answer = api._Events(pieces(), lambda: api._stream_ended(counted, "d"))
        with pytest.raises((OSError, ClientDisconnect, BaseExceptionGroup)):
            await answer({"type": "http", "asgi": {"spec_version": "2.0"}}, receive, send)
        assert counted == {}

    asyncio.run(gone())


def test_stopping_a_run_never_forgets_one_that_began_after_it() -> None:
    with running(Claude(wait=0.2)) as world:
        me = world.visitor()
        inner, desk_id = parts(world), _desk(world)
        ids = [e["id"] for e in me.desk()["emails"]]

        async def race() -> bool:
            runner = inner.runner
            runner.start(desk_id, Plan(("inbox",), ids))
            await asyncio.sleep(0.05)

            async def next_one() -> None:
                while runner.running(desk_id):
                    await asyncio.sleep(0)
                runner.start(desk_id, Plan(("content",)))

            after = asyncio.create_task(next_one())
            stopping = asyncio.create_task(runner.stop(desk_id))
            await after
            known = runner.running(desk_id)
            await stopping
            return known

        portal = me.http.portal
        assert portal is not None
        assert portal.call(race) is True
        me.finish()
