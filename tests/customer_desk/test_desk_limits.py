"""Money fails closed: worst case first, never released without a count, caps that nothing resets."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from desk.config import MICRO, SecretMissingError, Settings
from desk.host import SONNET
from desk.limits import Budget, Counter, LimitError, total_micro, usage_of, visitor, worst_case_micro
from desk.store import Store, Tx
from tests.customer_desk.world import OWNER, Claude, Clock, Visitor, message, reply, running, sort_as

SAM = "Where is DR-1042?"


def budget(store: Store, clock: Clock | None = None, **caps: Any) -> Budget:
    return Budget(store, Settings.model_validate(caps), clock or Clock())


def refusal(call: Budget, desk: str = "a", micro: int = 100_000) -> str:
    with pytest.raises(LimitError) as caught:
        call.reserve(desk, micro)
    return caught.value.code


def test_the_decided_limits_are_the_defaults() -> None:
    s = Settings()
    assert (s.desk_usd, s.day_usd, s.month_usd, s.desk_calls) == (3.0, 40.0, 150.0, 200)
    assert (s.typed_emails, s.typed_chars, s.desks_open, s.desk_hours, s.login_tries) == (
        30,
        2_000,
        200,
        24,
        10,
    )
    assert s.login_minutes == 10


def test_the_worst_case_counts_every_byte_at_the_dearest_price() -> None:
    # 1,000 bytes and 1,000 around them at 4 USD per million, 100 out at 10 USD per million
    assert worst_case_micro(SONNET.price, 1_000, 100) == 2_000 * 4 + 100 * 10
    with pytest.raises(LimitError, match=r"limit\.unavailable"):
        worst_case_micro(None, 1, 1)


@pytest.mark.parametrize(
    ("caps", "code"),
    [
        ({"desk_usd": 0.25}, "limit.desk"),
        ({"desk_calls": 2}, "limit.desk"),
        ({"day_usd": 0.25}, "limit.day"),
        ({"month_usd": 0.25}, "limit.total"),
    ],
)
def test_each_cap_stops_the_third_call(caps: dict[str, float], code: str) -> None:
    call = Budget(Store(":memory:"), Settings.model_validate(caps), Clock())
    call.reserve("a", 100_000)
    call.reserve("a", 100_000)
    assert refusal(call) == code


def test_simultaneous_reservations_cannot_pass_a_cap() -> None:
    store = Store(":memory:")
    call = budget(store, day_usd=1.0)

    def one(place: int) -> bool:
        try:
            call.reserve(f"desk-{place % 7}", 100_000)
        except LimitError:
            return False
        return True

    with ThreadPoolExecutor(16) as pool:
        assert sum(pool.map(one, range(60))) == 10
    assert total_micro(store) == MICRO


def test_a_restart_keeps_what_was_spent_and_what_was_reserved(tmp_path: Path) -> None:
    file = tmp_path / "desk.sqlite3"
    first = Store(file)
    call = budget(first)
    call.settle(call.reserve("a", 100_000), 40_000)
    call.reserve("b", 200_000)  # the app dies before this one is settled
    first.close()
    second = Store(file)
    second.recover()
    assert total_micro(second) == 240_000
    assert refusal(budget(second, month_usd=0.30)) == "limit.total"
    assert refusal(budget(second, day_usd=0.30)) == "limit.day"
    second.close()


def test_a_new_day_opens_the_day_and_a_new_month_opens_the_month_in_utc() -> None:
    store, clock = Store(":memory:"), Clock()
    clock.now = datetime(2026, 12, 30, 23, 59, tzinfo=UTC)
    call = budget(store, clock, day_usd=0.15, month_usd=0.25)
    call.reserve("a", 100_000)
    assert refusal(call, "b") == "limit.day"
    clock.pass_(minutes=2)
    call.reserve("b", 100_000)
    clock.now = datetime(2026, 12, 31, 23, 59, tzinfo=UTC)  # already January in Dubai, not in UTC
    assert refusal(call, "c") == "limit.total"
    clock.pass_(minutes=2)
    call.reserve("c", 100_000)
    assert total_micro(store) == 300_000


def test_each_half_and_four_fifths_is_logged_once(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    file, clock = tmp_path / "desk.sqlite3", Clock()
    store = Store(file)
    for _ in range(9):
        call = budget(store, clock, day_usd=1.0, month_usd=10.0)
        call.settle(call.reserve("a", 100_000), 100_000)
        store.close()
        store = Store(file)  # a restart does not say it again
    said = [line for line in capsys.readouterr().err.splitlines() if "spend_passed" in line]
    assert [("2026-12-23" in s, '"percent": 50' in s, '"percent": 80' in s) for s in said] == [
        (True, True, False), (True, False, True)
    ]  # fmt: skip
    assert all('"level": "warning"' in s for s in said)
    budget(store, clock, month_usd=1.0).reserve("a", 1)
    assert capsys.readouterr().err.count('"period": "2026-12"') == 2
    store.close()


def test_a_reservation_settles_once() -> None:
    store = Store(":memory:")
    call = budget(store)
    held = call.reserve("a", 100_000)
    call.settle(held, 30_000)
    call.settle(held, 0)
    assert total_micro(store) == 30_000


def test_nothing_is_reserved_for_a_worst_case_of_nothing() -> None:
    assert refusal(budget(Store(":memory:")), micro=0) == "limit.unavailable"


def test_an_unreadable_or_locked_store_means_no_call(tmp_path: Path) -> None:
    file = tmp_path / "desk.sqlite3"
    store = Store(file)
    call = budget(store)
    held = call.reserve("a", 100_000)
    other = sqlite3.connect(file, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    assert refusal(call) == "limit.unavailable"
    with pytest.raises(LimitError, match=r"limit\.unavailable"):
        call.settle(held, 1)
    with pytest.raises(LimitError, match=r"limit\.unavailable"):
        call.check("a", 1)
    other.execute("ROLLBACK")
    other.close()
    assert total_micro(store) == 100_000  # still the whole reservation
    with store.tx() as tx:
        tx.run("DROP TABLE spend")
    assert refusal(call) == "limit.unavailable"
    store.close()


def test_a_broken_spend_table_stops_the_agent_before_any_call() -> None:
    with running() as world:
        me = world.visitor()
        with world.store.tx() as tx:
            tx.run("ALTER TABLE spend RENAME TO gone")
        answer = me.post("run")
        assert (answer.status_code, answer.json()) == (503, {"detail": "limit.unavailable"})
        assert world.claude.requests == []


def test_a_spend_table_that_breaks_during_a_run_stops_it(monkeypatch: pytest.MonkeyPatch) -> None:
    with running() as world:
        me = world.visitor()
        real = world.store.tx

        @contextmanager
        def broken() -> Iterator[Tx]:
            with real() as tx:
                run = tx.run

                def refuse(sql: str, *values: str | int | float | None) -> int:
                    if "INTO spend " in sql:
                        raise sqlite3.OperationalError("disk full: planted detail")
                    return run(sql, *values)

                monkeypatch.setattr(tx, "run", refuse)
                yield tx

        monkeypatch.setattr(world.store, "tx", broken)
        me.run(SAM)
        email = me.email(SAM)
        assert (email["state"], email["steps"][-1]["detail"]) == ("failed", "limit.unavailable")
        assert world.claude.requests == []
        assert "planted" not in str(me.desk())


@pytest.mark.parametrize(
    "ending",
    [
        httpx.ReadTimeout("x"),
        httpx.ConnectError("x"),
        httpx.Response(500),
        httpx.Response(401),
        httpx.Response(200, text="cut"),
        message("{}", usage={"output_tokens": 5}),
        message("{}", usage={"input_tokens": 0, "output_tokens": 5}),
        ZeroDivisionError("x"),
    ],
)
def test_a_call_without_usable_counts_keeps_its_whole_reservation(ending: httpx.Response | Exception) -> None:
    with running(Claude(sort=ending)) as world:
        world.visitor().run(SAM)
        with world.store.tx() as tx:
            row = tx.one("SELECT * FROM spend")
        assert row is not None
        assert row["settled_micro"] is None
        assert total_micro(world.store) == row["reserved_micro"] > 20_000


@pytest.mark.parametrize("busy", [429, 529])
def test_a_call_that_was_turned_away_costs_nothing_but_counts_as_a_call(busy: int) -> None:
    with running(Claude(sort=httpx.Response(busy)), ask_again_seconds=(0.0, 0.0)) as world:
        me = world.visitor()
        me.run(SAM)
        assert (total_micro(world.store), me.desk()["usage"]["calls"], len(world.claude.requests)) == (
            0,
            3,
            3,
        )


def test_a_counted_call_settles_at_its_real_cost() -> None:
    counts = {"input_tokens": 1_000, "output_tokens": 100, "cache_read_input_tokens": 500}
    with running(Claude(sort=message("not json", usage=counts))) as world:
        me = world.visitor()
        me.run(SAM)
        assert total_micro(world.store) == 1_000 * 2 + 100 * 10 + int(500 * Decimal("0.2"))
        assert me.email(SAM)["cost_usd"] == me.desk()["usage"]["cost_usd"] == 0.0031


def test_a_missing_key_costs_nothing_because_nothing_was_sent() -> None:
    def none() -> SecretStr:
        raise SecretMissingError(SecretMissingError.code)

    with running(keys=none) as world:
        me = world.visitor()
        me.run(SAM)
        assert me.email(SAM)["state"] == "needs_owner"
        assert total_micro(world.store) == 0
        assert world.claude.requests == []


def spend(me: Visitor) -> tuple[int, dict[str, str]]:
    answer = me.post("run")
    me.finish()
    return answer.status_code, answer.json()


def test_a_desk_at_its_cap_keeps_working_without_the_model_and_a_reset_gives_nothing_back() -> None:
    claude = Claude(turns=[reply("Thank you for writing to us.")])
    with running(claude, desk_calls=7, emails_at_once=1) as world:
        me = world.visitor()
        assert spend(me)[0] == 202
        assert me.desk()["usage"]["calls"] == 7
        assert spend(me) == (429, {"detail": "limit.desk"})
        offers = [e["proposal"] for e in me.desk()["emails"] if e["state"] == "needs_approval"]
        assert len(offers) == 2  # the Board read both, and those calls count too
        assert me.post(f"proposals/{offers[0]['id']}/turn-down").status_code == 204
        for offer in offers[1:]:
            edited = me.post(f"proposals/{offer['id']}/edit", {"body": "My words."}).json()
            assert (
                me.post(f"proposals/{offer['id']}/approve", {"digest": edited["digest"]}).status_code == 204
            )
        assert len(me.desk()["outbox"]) == 1
        assert me.post("emails", {"from_name": "a", "subject": "b", "body": "c"}).status_code == 200
        assert me.post(f"emails/{me.email('b')['id']}/not-important").status_code == 204
        assert me.post("desk/reset").status_code == 204
        me.set_up()
        assert me.desk()["usage"]["calls"] == 7
        assert spend(me) == (429, {"detail": "limit.desk"})
        assert (len(claude.requests), len(claude.reviewed)) == (5, 2)


@pytest.mark.parametrize(("cap", "code"), [("day_usd", "limit.day"), ("month_usd", "limit.total")])
def test_new_sign_ins_and_ended_desks_give_nothing_back(cap: str, code: str) -> None:
    caps: dict[str, Any] = {cap: 0.05}
    with running(Claude(sort=sort_as("L0", "sales")), **caps) as world:
        me = world.visitor()
        me.run(SAM)
        with world.store.tx() as tx:  # as if that call had cost almost everything
            tx.run("UPDATE spend SET settled_micro = 45000")
        assert me.post("desk/reset").status_code == 204
        me.set_up()
        assert spend(me) == (429, {"detail": code})
        assert me.post("session/end").status_code == 204
        assert total_micro(world.store) == 45_000
        assert spend(world.visitor()) == (429, {"detail": code})
        world.clock.pass_(hours=6)  # still the same day in UTC
        assert spend(world.visitor()) == (429, {"detail": code})


def test_an_expired_desk_leaves_its_spend_behind() -> None:
    clock = Clock()
    with running(Claude(sort=sort_as("L0", "sales")), clock=clock, month_usd=0.05) as world:
        world.visitor().run(SAM)
        with world.store.tx() as tx:
            tx.run("UPDATE spend SET settled_micro = 45000")
        clock.pass_(hours=25)
        other = world.visitor()  # signing in sweeps the ended desk
        with world.store.tx() as tx:
            assert tx.number("SELECT COUNT(*) FROM desks") == 1
        assert total_micro(world.store) == 45_000
        assert spend(other) == (429, {"detail": "limit.total"})


def test_many_desks_running_at_once_stay_under_the_day_cap() -> None:
    with running(Claude(wait=0.01, turns=[OWNER]), day_usd=0.30) as world:
        everyone = [world.visitor() for _ in range(5)]
        for me in everyone:
            me.post("run")
        for me in everyone:
            me.finish()
        assert 0 < total_micro(world.store) <= 300_000
        assert any(e["state"] in {"failed", "new"} for me in everyone for e in me.desk()["emails"])


def test_usage_is_counted_per_desk() -> None:
    store = Store(":memory:")
    call = budget(store)
    call.settle(call.reserve("a", 100), 60)
    call.reserve("b", 100)
    with store.tx() as tx:
        assert (usage_of(tx, "a").calls, usage_of(tx, "a").micro, usage_of(tx, "b").micro) == (1, 60, 100)


def test_the_counter_forgets_after_its_window_and_stays_small(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    counter = Counter(2, 60, clock.monotonic)
    counter.add("a")
    clock.pass_(seconds=30)
    counter.add("a")
    assert counter.wait("a") == 30
    assert counter.wait("b") == 0
    clock.pass_(seconds=30)
    assert counter.wait("a") == 0
    monkeypatch.setattr(Counter, "MAX_VISITORS", 3)
    for place in range(10):
        counter.add(str(place))
    assert len(counter._seen) <= 3


def test_an_address_is_counted_as_one_visitor() -> None:
    assert visitor("203.0.113.9") == visitor("::ffff:203.0.113.9") == "203.0.113.9"
    assert visitor("2001:db8:1:200::5") == visitor("2001:db8:1:2ff:ffff::9") != visitor("2001:db8:1:300::5")
    assert visitor("not an address") == "unknown"
