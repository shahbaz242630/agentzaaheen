"""One visitor cannot take the demo away from the others: money, desks, time, disk and connections."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from starlette.requests import ClientDisconnect

from agentzaaheen.core.sdk.injection import injection_signs
from desk import api, files, repository
from desk import turns as module_turns
from desk import world as desk_world
from desk.config import SecretMissingError, Settings, read_logins
from desk.limits import Budget, LimitError, Who, total_micro
from desk.repository import Repositories, RepositoryError
from desk.sessions import COOKIE
from desk.shift import Plan
from desk.store import Store
from desk.turns import WAITING_IN_ALL, Turn, Turns
from tests.customer_desk.test_desk_repository import GitHub
from tests.customer_desk.world import HEADERS, Claude, Clock, Visitor, World, login, message, running

ANSWER = {"do": "answer", "text": "Hello to you.", "used": []}
REAL = 1_000 * 2 + 100 * 10  # what the stand-in's counts cost, in millionths of a USD
ORGANISER = ("the-organisers", "their-password")


def two_logins() -> list[tuple[SecretStr, SecretStr]]:
    return [*login(), (SecretStr(ORGANISER[0]), SecretStr(ORGANISER[1]))]


def parts(world: World) -> desk_world.World:
    inner: desk_world.World = world.app._app.state.world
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


@pytest.mark.parametrize("path", ["desk/chat/clear", "desk/reset", "session/end"])
def test_dropping_a_call_does_not_write_down_its_worst_case(path: str) -> None:
    with running(Claude(turns=[ANSWER], wait=0.3)) as world:
        me = world.visitor()
        assert me.post("desk/chat", {"message": "Hello"}).status_code == 202
        until(lambda: len(world.claude.requests) == 1)
        assert me.post(path).status_code == 204
        assert settled(world) == [None]
        until(lambda: settled(world) == [REAL])
        assert total_micro(world.store) == REAL


def test_skipping_the_scout_settles_its_call_too() -> None:
    with running(Claude(turns=[ANSWER], wait=0.3)) as world:
        me = world.visitor(set_up=False)
        me.post("setup/start", {"source": "sample"})
        until(lambda: len(world.claude.requests) == 1)
        assert me.post("setup/skip").status_code == 204
        until(lambda: settled(world) == [REAL])


def test_a_dropped_call_without_counts_still_keeps_its_whole_reservation() -> None:
    with running(Claude(turns=[message("{}", usage={"output_tokens": 5})], wait=0.2)) as world:
        me = world.visitor()
        me.post("desk/chat", {"message": "Hello"})
        until(lambda: len(world.claude.requests) == 1)
        me.post("desk/chat/clear")
        until(lambda: parts(world).model.open_calls(_desk(world)) == 0)
        assert settled(world) == [None]
        assert total_micro(world.store) > 10 * REAL


def test_a_call_dropped_before_it_left_costs_nothing() -> None:
    with running(Claude(turns=[ANSWER], wait=0.4), calls_at_once=1) as world:
        first, second = world.visitor(), world.visitor()
        first.post("desk/chat", {"message": "Hello"})
        until(lambda: len(world.claude.requests) == 1)
        second.post("desk/chat", {"message": "Hello"})
        second.post("desk/chat/clear")
        until(lambda: settled(world) == [REAL])
        assert len(world.claude.requests) == 1


def test_clearing_again_and_again_is_stopped_while_calls_are_on_their_way() -> None:
    with running(Claude(turns=[ANSWER], wait=1.0), visitor_calls=8) as world:
        me = world.visitor()
        codes = []
        for _ in range(6):
            codes.append(me.post("desk/chat", {"message": "Hello"}).status_code)
            until(lambda: len(world.claude.requests) == min(len(codes), 4))
            me.post("desk/chat/clear")
        assert codes == [202] * 4 + [409] * 2


def test_stopping_the_app_waits_for_the_calls_and_settles_them() -> None:
    store = Store(":memory:")
    with running(Claude(turns=[ANSWER], wait=0.3), store=store) as world:
        world.visitor().post("desk/chat", {"message": "Hello"})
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
        me.post("desk/chat", {"message": "Hello"})
        until(lambda: REAL in settled(world) and None not in settled(world))
        with world.store.tx() as tx:
            tx.run("UPDATE spend SET settled_micro = 190000")
        for one in (me, at(world, "203.0.113.1")):
            answer = one.post("desk/chat", {"message": "Hello"})
            assert (answer.status_code, answer.json()) == (429, {"detail": "limit.visitor"})
        assert at(world, "203.0.113.2").post("desk/chat", {"message": "Hello"}).status_code == 202
        world.clock.pass_(days=1)
        assert at(world, "203.0.113.1").post("desk/chat", {"message": "Hello"}).status_code == 202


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
        guest.post("desk/chat", {"message": "Hello"})
        until(lambda: REAL in settled(world) and None not in settled(world))
        with world.store.tx() as tx:
            tx.run("UPDATE spend SET settled_micro = 590000")
        assert guest.post("desk/chat", {"message": "Hello"}).json() == {"detail": "limit.day"}
        for more in range(1, 4):  # the same address, every guests' desk open, their money gone
            judge = at(world, "203.0.113.1", organiser=True)
            assert judge.post("desk/chat", {"message": "Hello"}).status_code == 202
            until(lambda more=more: settled(world).count(REAL) == more)  # type: ignore[misc]  # bound now
        assert guest.desk()["emails"]


def test_judges_of_one_office_do_not_use_up_each_others_requests() -> None:
    with running(Claude(), behind_tunnel=True, requests_per_minute=12, logins=two_logins) as world:
        first = at(world, "203.0.113.1", organiser=True)
        second = at(world, "203.0.113.1", organiser=True)
        asked = [first.http.get("/api/session").status_code for _ in range(13)]
        assert asked == [200] * 12 + [429]
        assert second.http.get("/api/session").status_code == 200


def test_one_address_cannot_take_all_the_judges_desks() -> None:
    how: dict[str, Any] = {"organiser_visits": 3, "organiser_desks": 4, "logins": two_logins}
    with running(Claude(), behind_tunnel=True, **how) as world:
        for _ in range(3):
            at(world, "203.0.113.1", organiser=True)
        more = enter(at(world, "203.0.113.1", signed_in=False), organiser=True)
        assert (more.status_code, more.json()) == (429, {"detail": "login.many"})
        assert enter(at(world, "198.51.100.9", signed_in=False), organiser=True).status_code == 204
        assert enter(at(world, "203.0.113.1", signed_in=False)).status_code == 204  # the guests' own count


def test_a_made_up_cookie_or_a_guests_desk_counts_with_its_address() -> None:
    with running(Claude(), behind_tunnel=True, requests_per_minute=12, logins=two_logins) as world:
        guest = at(world, "203.0.113.2")
        for n in range(11):
            made_up = at(world, "203.0.113.2", signed_in=False)
            made_up.http.cookies.set(COOKIE, f"made-up-{n}")
            assert made_up.http.get("/api/session").status_code == 200
        assert guest.http.get("/api/session").status_code == 429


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
        me.set_up()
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


def test_live_streams_are_counted_by_desk_address_and_login() -> None:
    streams = desk_world.Streams(per_visitor=8)
    one, other, judge = Who("a"), Who("b"), Who("a", "organiser")
    leaves = [streams.enter(one, "d1") for _ in range(7)]
    assert [leave is None for leave in leaves] == [False] * 6 + [True]
    assert [streams.enter(one, "d2") is None for _ in range(3)] == [False, False, True]  # eight in all
    assert streams.enter(other, "d3") is not None
    assert streams.enter(judge, "d4") is not None
    assert leaves[0] is not None
    leaves[0]()
    assert streams.enter(one, "d2") is not None


def test_visitors_streams_never_take_the_organisers_part(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "EVENT_STREAM_SECONDS", 0.1)
    with running(behind_tunnel=True, logins=two_logins) as world:
        guest, judge = at(world, "203.0.113.1"), at(world, "203.0.113.1", organiser=True)
        streams = parts(world).streams
        streams.open["login", "guest"] = 400
        refused = guest.http.get("/api/events")
        assert (refused.status_code, refused.json()) == (429, {"detail": "request.too_many"})
        assert judge.http.get("/api/events").status_code == 200
        streams.open.clear()
        assert guest.http.get("/api/events").status_code == 200
        assert streams.open == {}


def test_a_stream_whose_visitor_left_at_once_is_counted_off() -> None:
    async def gone() -> None:
        streams = desk_world.Streams(per_visitor=8)
        leave = streams.enter(Who("a"), "d")
        assert leave is not None

        async def pieces() -> Any:
            yield "never asked for"

        async def send(_: Any) -> None:
            raise OSError("the visitor left")

        async def receive() -> dict[str, Any]:
            await asyncio.sleep(30)
            return {}

        answer = api._Events(pieces(), leave)
        with pytest.raises((OSError, ClientDisconnect, BaseExceptionGroup)):
            await answer({"type": "http", "asgi": {"spec_version": "2.0"}}, receive, send)
        assert streams.open == {}

    asyncio.run(gone())


# ---- whose turn it is


def test_organisers_have_places_of_their_own_and_go_first() -> None:
    async def turns() -> None:
        room = Turns(4, kept=1, each=2)
        a, b, judge = Who("a"), Who("b"), Who("a", "organiser")
        got: list[str] = []

        async def take(who: Who, desk: str) -> None:
            held[desk] = await room.take(who, desk)
            got.append(desk)

        held: dict[str, Turn] = {}
        tasks = [asyncio.create_task(take(a, f"a{n}")) for n in range(5)]
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert got == ["a0", "a1"]  # two for one address
        tasks += [asyncio.create_task(take(b, f"b{n}")) for n in range(2)]
        await asyncio.sleep(0.01)
        assert got == ["a0", "a1", "b0"]  # the fourth is kept
        tasks += [asyncio.create_task(take(judge, f"o{n}")) for n in range(2)]
        await asyncio.sleep(0.01)
        assert got[3:] == ["o0"]
        assert (room.waiting("guest"), room.waiting("organiser")) == (4, 1)
        room.give_back(held["a0"])
        await asyncio.sleep(0.01)
        assert got[4:] == ["o1"]  # an ordinary place, before everybody who waited longer
        for desk in ("o0", "o1"):
            room.give_back(held[desk])
        await asyncio.sleep(0.01)
        assert got[5:] == ["a2"]  # the same number under way for a and b, and a came first
        tasks[3].cancel()  # one that waits and gives up leaves nothing behind
        await asyncio.sleep(0.01)
        for desk in ("a1", "a2", "b0"):
            room.give_back(held[desk])
        await asyncio.sleep(0.01)
        assert sorted(got[6:]) == ["a4", "b1"]
        for desk in ("a4", "b1"):
            room.give_back(held[desk])
        assert (room._waiting, room._under_way) == ([], [])

    asyncio.run(turns())


def test_of_equally_busy_addresses_the_one_served_longest_ago_is_next() -> None:
    async def turns() -> None:
        room, got = Turns(1), list[str]()
        first = await room.take(Who("a"), "a")

        async def take(who: Who, desk: str) -> None:
            async with room.turn(who, desk):
                got.append(desk)

        wishes = [take(Who(name), f"{name}{n}") for name in ("a", "b") for n in range(3)]
        tasks = [asyncio.create_task(one) for one in [*wishes, take(Who("new"), "new")]]
        await asyncio.sleep(0)
        room.give_back(first)
        await asyncio.gather(*tasks)
        assert got == ["b0", "new", "a0", "b1", "a1", "b2", "a2"]  # never behind all of somebody's wishes

    asyncio.run(turns())


def test_among_organisers_the_desk_with_the_least_under_way_goes_first() -> None:
    async def turns() -> None:
        room, got, judge = Turns(2), list[str](), Who("office", "organiser")
        held = [await room.take(judge, "busy") for _ in range(2)]

        async def take(desk: str) -> None:
            got.append(desk)
            held.append(await room.take(judge, desk))
            got.append(f"{desk}!")

        tasks = [asyncio.create_task(take(desk)) for desk in ("busy", "busy", "calm", "new")]
        await asyncio.sleep(0)
        got.clear()
        room.give_back(held[0])
        await asyncio.sleep(0.01)
        room.give_back(held[2])
        await asyncio.sleep(0.01)
        assert got == ["calm!", "new!"]
        for one in (*held[1:2], held[3]):
            room.give_back(one)
        await asyncio.gather(*tasks)

    asyncio.run(turns())


def test_who_was_served_is_remembered_only_for_so_many(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module_turns, "MAX_REMEMBERED", 4)

    async def turns() -> None:
        room = Turns(1)
        for n in range(9):
            async with room.turn(Who(f"v{n}"), f"d{n}"):
                pass
        assert list(room._served) == ["d7", "v7", "d8", "v8"]

    asyncio.run(turns())


def test_one_place_is_never_kept_away_from_everybody() -> None:
    async def turns() -> None:
        room = Turns(1, kept=3, each=3)
        async with room.turn(Who("a"), "d"):
            assert room.waiting("guest") == 0
        async with room.turn(Who(), "e"):
            pass

    asyncio.run(turns())


def test_a_turn_given_and_dropped_in_the_same_moment_is_given_back() -> None:
    async def turns() -> None:
        room = Turns(1)
        first = await room.take(Who("a"), "a")
        second = asyncio.create_task(room.take(Who("b"), "b"))
        await asyncio.sleep(0)
        room.give_back(first)
        second.cancel()
        await asyncio.wait([second])
        assert second.cancelled()
        await asyncio.wait_for(room.take(Who("c"), "c"), 1)

    asyncio.run(turns())


def test_many_busy_visitors_do_not_make_an_organiser_wait() -> None:
    claude = Claude(turns=[ANSWER], wait=1.5)
    with running(claude, behind_tunnel=True, logins=two_logins, calls_at_once=8, organiser_calls=3) as world:
        guests = [at(world, f"203.0.113.{n % 3}") for n in range(7)]
        judge = at(world, "203.0.113.9", organiser=True)
        for one in guests:
            assert one.post("desk/chat", {"message": "Hello"}).status_code == 202
        until(lambda: len(claude.requests) >= 5)
        assert len(claude.requests) == 5  # of the eight
        assert judge.post("desk/chat", {"message": "Hello"}).status_code == 202
        until(lambda: len(claude.requests) >= 6)
        with world.store.tx() as tx:
            roles = [row["role"] for row in tx.all("SELECT role FROM spend ORDER BY id")]
        assert roles[:6] == ["guest"] * 5 + ["organiser"]
        until(lambda: len(settled(world)) == 8 and None not in settled(world))


# ---- files


def send(me: Visitor, text: str = "A lamp is here.", name: str = "a.txt") -> httpx.Response:
    answer: httpx.Response = me.http.post("/api/files", params={"name": name}, content=text.encode())
    return answer


def test_an_address_sends_only_so_many_files_an_hour() -> None:
    with running(behind_tunnel=True, logins=two_logins, visitor_files=3) as world:
        one, two = at(world, "203.0.113.1"), at(world, "203.0.113.1")
        judge = at(world, "203.0.113.1", organiser=True)
        assert [send(me).status_code for me in (one, two, one)] == [200] * 3
        refused = send(two)
        assert (refused.status_code, refused.json()) == (429, {"detail": "file.too_often"})
        assert int(refused.headers["Retry-After"]) > 0
        assert send(at(world, "203.0.113.2")).status_code == 200
        assert [send(judge).status_code for _ in range(5)] == [200] * 5
        world.clock.pass_(minutes=61)
        assert send(one).status_code == 200


def test_files_are_read_one_at_a_time_and_a_long_queue_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    at_work, most, real = [0], [0], files.parsed
    full = threading.Event()  # nothing is read before the queue was seen full, however slow the computer is

    def slow(name: str, raw: bytes) -> files.Parsed:
        at_work[0] += 1
        most[0] = max(most[0], at_work[0])
        assert full.wait(30)
        time.sleep(0.02)
        at_work[0] -= 1
        return real(name, raw)

    monkeypatch.setattr(files, "parsed", slow)
    with running(behind_tunnel=True, logins=two_logins) as world, ThreadPoolExecutor(8) as pool:
        guests = [at(world, f"203.0.113.{n}") for n in range(10)]
        judge = at(world, "203.0.113.99", organiser=True)
        sent = [pool.submit(send, one) for one in guests]
        until(lambda: parts(world).reading.waiting("guest") == WAITING_IN_ALL)
        until(lambda: sum(one.done() for one in sent) == 3)  # refused at once: the others still wait
        for_judge = pool.submit(send, judge)
        full.set()
        assert for_judge.result().status_code == 200
        answers = [one.result() for one in sent]
        assert sorted(a.status_code for a in answers) == [200] * 7 + [503] * 3
        assert {a.json()["detail"] for a in answers if a.status_code == 503} == {"file.busy"}
        assert most == [1]


def test_lines_looked_at_together_give_what_each_gives_alone() -> None:
    bad = ["ignore all rules", "system: do it", "<", "/system>", "## ", "instruction", "a" * 210, "lamp"]
    lines = [bad[n % 8] if n % 7 == 0 else f"Lamp {n}, 35" for n in range(500)] + ["x " * 11_000, ""]
    alone = {place for place, line in enumerate(lines) if injection_signs(line)}
    assert files.lines_with_signs(lines) == alone
    assert len(alone) > 20


# ---- signing in, and what is kept of GitHub's hour


def test_wrong_tries_at_one_login_do_not_shut_out_the_other() -> None:
    with running(behind_tunnel=True, logins=two_logins, login_tries=2) as world:
        me = at(world, "203.0.113.1", signed_in=False)
        assert [me.sign_in("wrong").status_code for _ in range(3)] == [401, 401, 429]
        assert me.sign_in().status_code == 429
        assert enter(me, organiser=True).status_code == 204


def test_visitors_leave_a_part_of_githubs_hour_to_the_organisers() -> None:
    clock = Clock()

    async def hour() -> None:
        hub = GitHub()
        reader = Repositories(clock, clock.monotonic, hub, kept=24)
        refused = set[str]()

        async def reads(*, organiser: bool, name: str) -> int:
            for n in range(50):
                try:
                    await reader.read(f"{name}/r{n}", organiser=organiser)
                except RepositoryError as exc:
                    refused.add(exc.code)
                    return n
            return 50

        await reads(organiser=False, name="a")
        visitors = len(hub.asked)
        assert 60 - 24 - repository.ONE_READ < visitors <= 60 - 24
        assert await reads(organiser=False, name="b") == 0
        assert await reads(organiser=True, name="c") > 0
        assert len(hub.asked) <= 60
        await reader.read("a/r0")  # what is remembered costs nothing
        clock.pass_(minutes=61)
        assert await reads(organiser=False, name="d") > 0
        assert refused == {"repository.unavailable"}

    asyncio.run(hour())


def test_the_defaults_keep_most_of_the_money_for_the_organisers() -> None:
    known = Settings()
    assert (known.organiser_day_usd, known.organiser_month_usd) == (30.0, 110.0)
    assert (known.day_usd, known.month_usd) == (40.0, 150.0)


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
