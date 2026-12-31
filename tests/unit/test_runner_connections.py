"""ConnectorManager: a reader per live connection, the key opened per read, failing, daily re-check."""

from __future__ import annotations

import asyncio
import gc
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Any
from uuid import UUID

import pytest
from pydantic import SecretStr

from agentzaaheen.core.api.held import HeldRead
from agentzaaheen.core.api.live import LivePortfolio, Offer
from agentzaaheen.core.api.views import ProjectSummary
from agentzaaheen.core.metrics import Freshness
from agentzaaheen.core.runner import connections
from agentzaaheen.core.runner.connections import (
    KEY_CAN_WRITE,
    READ_CRASHED,
    READ_OK,
    READ_PASSED,
    READ_UNEXPECTED,
    STATE_EVERY,
    WRITE_REFUSED,
    WRITE_UNEXPECTED,
    ConnectorManager,
    Plug,
)
from agentzaaheen.core.sdk import (
    WRITE_UNVERIFIED,
    BackendHealth,
    BackendState,
    CardRecipe,
    ConnectorBatch,
    JsonReader,
    ProbeKind,
    ProbeResult,
    ProbeVerdict,
    ProjectState,
    RevenueBatch,
    SourceError,
    SourceErrorCode,
    judge_read,
)
from agentzaaheen.core.store import ConnectionRow
from agentzaaheen.core.store.connections import ConnectionStatus

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
FIVE = timedelta(minutes=5)
TENANT = UUID("00000000-0000-4000-8000-0000000021c0")
ACME = UUID("00000000-0000-4000-8000-0000000021c1")
BETA = UUID("00000000-0000-4000-8000-0000000021c2")
SLUGS = {ACME: "acme", BETA: "beta"}
RECIPE = CardRecipe(card_id="revenue", title="Revenue", source_label="Stripe (live)", currency="USD")
CLIENTS = CardRecipe(card_id="clients", title="Clients", source_label="Stripe (live)", kind="clients")


def _row(connector: str = "stripe", project: UUID = ACME, **changes: Any) -> ConnectionRow:
    row = ConnectionRow(
        id=UUID(int=hash((connector, project)) & ((1 << 64) - 1)),
        tenant_id=TENANT,
        project_id=project,
        connector=connector,
        status="live",
        settings={"account": "acct_1", "ids": ["a", "b"]},
        connected_by="user:chairman",
        connected_at=NOW,
        rotated_at=None,
        status_by="user:chairman",
        status_at=NOW,
        last_probe_at=NOW,
        last_probe_codes=("probe.read_ok", "probe.write_refused"),
        last_read_at=None,
        last_read_code=None,
        created_at=NOW,
        updated_at=NOW,
    )
    return replace(row, **changes)


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


class Sleeper:
    """Moves the clock on by each wait; after ``rounds`` waits it parks (waits for ever)."""

    def __init__(self, clock: Clock, rounds: int = 0) -> None:
        self.clock = clock
        self.left = rounds
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)
        if self.left == 0:
            await asyncio.Event().wait()
        self.left -= 1
        self.clock.now += timedelta(seconds=seconds)
        await asyncio.sleep(0)


class Ledger:
    def __init__(self, rows: Sequence[ConnectionRow] = ()) -> None:
        self.rows = list(rows)
        self.statuses: dict[UUID, ConnectionStatus] = {}
        self.reads: list[tuple[str, str]] = []
        self.probes: list[tuple[str, tuple[str, ...]]] = []
        self.moves: list[tuple[str, ConnectionStatus]] = []
        self.broken = False

    async def live(self) -> Sequence[ConnectionRow]:
        if self.broken:
            raise ConnectionError
        return list(self.rows)

    async def slugs(self) -> Mapping[UUID, str]:
        return SLUGS

    async def status(self, row: ConnectionRow) -> ConnectionStatus | None:
        return self.statuses.get(row.id)

    async def record_read(self, row: ConnectionRow, code: str, *, at: datetime) -> None:
        if self.broken:
            raise ConnectionError
        self.reads.append((row.connector, code))

    async def record_probe(self, row: ConnectionRow, codes: Sequence[str], *, at: datetime) -> None:
        self.probes.append((row.connector, tuple(codes)))

    async def set_status(self, row: ConnectionRow, status: ConnectionStatus, *, at: datetime) -> bool:
        self.moves.append((row.connector, status))
        self.statuses[row.id] = status
        return True


class Tracked(SecretStr):
    """A key whose life a test can watch through a weak reference."""


class Keys:
    """Opens a fresh key for each use and keeps only weak references to them."""

    def __init__(self) -> None:
        self.opened: list[weakref.ref[Tracked]] = []
        self.used: list[str] = []

    async def open(self, row: ConnectionRow) -> SecretStr:
        key = Tracked(f"rk_live_{row.connector}_{len(self.opened)}")
        self.opened.append(weakref.ref(key))
        return key

    def alive(self) -> int:
        gc.collect()
        return sum(1 for ref in self.opened if ref() is not None)

    @asynccontextmanager
    async def client(self, connector: str, key: SecretStr) -> AsyncIterator[JsonReader]:
        self.used.append(key.get_secret_value())
        yield object()  # type: ignore[misc]  # the fake connector never calls it


class Connector:
    """A connectable connector whose reads follow a script: a batch, or an error to raise."""

    def __init__(self, source: str = "stripe", script: Sequence[BaseException | None] = ()) -> None:
        self._source = source
        self.script = list(script)
        self.reads = 0
        self.settings: list[Mapping[str, object]] = []

    @property
    def source(self) -> str:
        return self._source

    async def read_probe(self, http: object, settings: object) -> ProbeResult:  # pragma: no cover
        raise NotImplementedError

    async def write_probe(self, http: object, settings: object) -> ProbeResult:  # pragma: no cover
        raise NotImplementedError

    async def reader(self, http: JsonReader, settings: Mapping[str, object], now: datetime) -> ConnectorBatch:
        self.reads += 1
        self.settings.append(dict(settings))
        step = self.script.pop(0) if self.script else None
        if step is not None:
            raise step
        return RevenueBatch(source="stripe", fetched_at=now)

    def card(self, batch: ConnectorBatch) -> CardRecipe:
        return RECIPE


class TwoCards(Connector):
    """A connector whose one read fills two cards (as Paddle fills Revenue and Clients)."""

    def cards(self, batch: ConnectorBatch) -> Sequence[CardRecipe]:
        return (RECIPE, CLIENTS)


class Said:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.lines: list[tuple[str, dict[str, object]]] = []
        monkeypatch.setattr(connections, "say", self)

    def __call__(self, log: object, name: str, /, **fields: object) -> None:
        self.lines.append((name, fields))

    def names(self) -> list[str]:
        return [name for name, _ in self.lines]


class Empty:
    def projects(self) -> tuple[ProjectSummary, ...]:
        return ()

    def project(self, project_id: str) -> None:
        return None

    def models(self) -> Any:  # never called here
        raise NotImplementedError


def _board(clock: Clock) -> LivePortfolio:
    return LivePortfolio(
        Empty(),
        offers=[Offer("stripe", "Stripe", "revenue", "any")],
        names=lambda: {"acme": "Acme", "beta": "Beta"},
        clock=clock,
    )


def _write(verdict: ProbeVerdict, status: int | None) -> ProbeResult:
    return ProbeResult(probe=ProbeKind.WRITE, verdict=verdict, status=status, code=None)


def _manager(  # each fake, named
    ledger: Ledger,
    board: Any,
    keys: Keys,
    sleep: Sleeper,
    *,
    plugs: Mapping[str, Plug],
    recheck: Callable[[ConnectionRow, SecretStr], Awaitable[ProbeResult]] | None = None,
    now_writes: Callable[[ConnectionRow], Awaitable[None]] | None = None,
    fail_after: int = 3,
) -> ConnectorManager:
    return ConnectorManager(
        ledger,
        plugs,
        board,
        open_key=keys.open,
        client_for=keys.client,
        recheck=recheck,
        now_writes=now_writes,
        clock=sleep.clock,
        sleep=sleep,
        fail_after=fail_after,
    )


async def _settle() -> None:
    """Let every reader run until it parks in its fake sleep."""
    for _ in range(2000):
        await asyncio.sleep(0)


# --- reading ---------------------------------------------------------------------------------------


def test_reads_at_start_then_on_schedule_and_shows_the_card(monkeypatch: pytest.MonkeyPatch) -> None:
    said = Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        sleep, keys, ledger, board, stripe = (
            Sleeper(clock, rounds=3),
            Keys(),
            Ledger(),
            _board(clock),
            Connector(),
        )
        manager = _manager(ledger, board, keys, sleep, plugs={"stripe": Plug(stripe, HOUR)})
        assert await manager.start(_row(), "acme")
        await _settle()
        assert stripe.reads == 4
        assert sleep.delays[:3] == [3600.0] * 3
        assert ledger.reads == [("stripe", READ_OK)] * 4
        detail = board.project("acme")
        assert detail is not None
        assert detail.project.live
        assert detail.cards[0].source == "Stripe (live)"
        assert stripe.settings[0] == {"account": "acct_1", "ids": ("a", "b")}
        assert manager.running == {(ACME, "stripe")}
        await manager.close()

    asyncio.run(go())
    assert said.names().count("connector_live") == 1  # said for the first read only


def test_a_connector_that_fills_two_cards_shows_both_from_one_read_on_any_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        sleep, keys, ledger, board = Sleeper(clock, rounds=1), Keys(), Ledger(), _board(clock)
        two = TwoCards(script=[None, SourceError(SourceErrorCode.UNAVAILABLE, "down")])
        manager = _manager(ledger, board, keys, sleep, plugs={"stripe": Plug(two, HOUR)})
        assert await manager.start(_row(project=BETA), "beta")
        await _settle()
        assert two.reads == 2  # a good read, then a failed one
        detail = board.project("beta")
        assert detail is not None
        assert [card.id for card in detail.cards] == ["revenue", "clients"]  # both kept after a failed read
        assert {card.last_success_at for card in detail.cards} == {NOW}  # the same read, the same age
        assert board.project("acme") is not None
        assert [card.id for card in board.project("acme").cards] == ["revenue"]  # type: ignore[union-attr]
        await manager.close()

    asyncio.run(go())


def test_the_key_is_opened_for_each_read_and_never_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        sleep, keys, ledger = Sleeper(clock, rounds=4), Keys(), Ledger()
        failing = SourceError(SourceErrorCode.UNAVAILABLE, "down")
        stripe = Connector(script=[None, failing, None, RuntimeError("odd"), None])
        manager = _manager(ledger, _board(clock), keys, sleep, plugs={"stripe": Plug(stripe, HOUR)})
        await manager.start(_row(), "acme")
        await _settle()
        assert stripe.reads == 5
        assert len(keys.opened) == 5
        assert len(set(keys.used)) == 5
        assert keys.alive() == 0  # nothing (closure, attribute, frame) still holds a key
        watch = manager._watches[(ACME, "stripe")]  # looking inside for a kept key
        held = [*vars(watch).values(), *vars(watch.tools).values(), *vars(manager).values()]
        assert not any(isinstance(value, SecretStr) for value in held)
        await manager.close()

    asyncio.run(go())


def test_a_failed_read_keeps_the_last_good_one(monkeypatch: pytest.MonkeyPatch) -> None:
    said = Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        sleep, keys, ledger, board = Sleeper(clock, rounds=1), Keys(), Ledger(), _board(clock)
        stripe = Connector(script=[None, SourceError(SourceErrorCode.AUTH, "no")])
        manager = _manager(ledger, board, keys, sleep, plugs={"stripe": Plug(stripe, HOUR)})
        await manager.start(_row(), "acme")
        await _settle()
        assert ledger.reads == [("stripe", READ_OK), ("stripe", "source.auth")]
        detail = board.project("acme")
        assert detail is not None
        assert detail.cards[0].freshness is Freshness.FRESH  # the last good read, still in date
        assert ledger.moves == []  # one failure is not "failing"
        await manager.close()

    asyncio.run(go())
    assert (
        "connector_read_failed",
        {"source": "stripe", "project": "acme", "code": "source.auth", "attempt": 1},
    ) in said.lines


def test_marked_failing_after_repeated_failures_and_live_again_after_a_good_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said = Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        sleep, keys, ledger = Sleeper(clock, rounds=4), Keys(), Ledger()
        down = SourceError(SourceErrorCode.UNAVAILABLE, "down")
        stripe = Connector(script=[down, down, RuntimeError("odd"), down, None])
        manager = _manager(ledger, _board(clock), keys, sleep, plugs={"stripe": Plug(stripe, HOUR)})
        await manager.start(_row(), "acme")
        await _settle()
        assert ledger.moves == [("stripe", "failing"), ("stripe", "live")]
        codes = [code for _, code in ledger.reads]
        assert codes == [
            "source.unavailable",
            "source.unavailable",
            READ_CRASHED,
            "source.unavailable",
            READ_OK,
        ]
        await manager.close()

    asyncio.run(go())
    names = said.names()
    assert names.count("connector_failing") == 1
    assert names.count("connector_reading_again") == 1
    assert "connector_read_crashed" in names
    assert "connector_live" not in names


def test_a_first_read_that_fails_shows_why_on_the_card(monkeypatch: pytest.MonkeyPatch) -> None:
    Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        sleep, keys, ledger, board = Sleeper(clock), Keys(), Ledger(), _board(clock)
        stripe = Connector(script=[SourceError(SourceErrorCode.AUTH, "no")])
        manager = _manager(ledger, board, keys, sleep, plugs={"stripe": Plug(stripe, HOUR)})
        await manager.start(_row(), "acme")
        await _settle()
        detail = board.project("acme")
        assert detail is not None
        assert not detail.cards[0].entries[0].text.startswith("Not connected")
        assert not detail.project.live
        await manager.close()

    asyncio.run(go())


def test_the_database_being_away_never_stops_the_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    said = Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        sleep, keys, ledger, board = Sleeper(clock, rounds=2), Keys(), Ledger(), _board(clock)
        ledger.broken = True
        stripe = Connector()
        manager = _manager(ledger, board, keys, sleep, plugs={"stripe": Plug(stripe, HOUR)})
        await manager.start(_row(), "acme")
        await _settle()
        assert stripe.reads == 3
        await manager.close()

    asyncio.run(go())
    assert ("connector_manager_failed", {"stage": "record a read", "kind": "ConnectionError"}) in said.lines


def test_an_odd_code_is_written_down_as_read_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        sleep, keys, ledger = Sleeper(clock), Keys(), Ledger()
        odd = SourceError(SourceErrorCode.UNAVAILABLE, "x", detail_code="Not A Code!")
        manager = _manager(
            ledger, _board(clock), keys, sleep, plugs={"stripe": Plug(Connector(script=[odd]), HOUR)}
        )
        await manager.start(_row(), "acme")
        await _settle()
        assert ledger.reads == [("stripe", "read.failed")]
        await manager.close()

    asyncio.run(go())


# --- start, stop, reconcile ------------------------------------------------------------------------


def test_stop_ends_the_reader_and_brings_back_not_connected(monkeypatch: pytest.MonkeyPatch) -> None:
    Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        sleep, keys, ledger, board = Sleeper(clock), Keys(), Ledger(), _board(clock)
        manager = _manager(ledger, board, keys, sleep, plugs={"stripe": Plug(Connector(), HOUR)})
        await manager.start(_row(), "acme")
        await _settle()
        task = manager._watches[(ACME, "stripe")].task
        assert await manager.stop(ACME, "stripe")
        assert task is not None
        assert task.cancelled()
        assert manager.running == frozenset()
        detail = board.project("acme")
        assert detail is not None
        assert detail.cards[0].entries[0].text.startswith("Not connected")
        assert not await manager.stop(ACME, "stripe")

    asyncio.run(go())


def test_start_twice_keeps_one_reader_and_new_settings_restart_it(monkeypatch: pytest.MonkeyPatch) -> None:
    Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        sleep, keys, ledger, stripe = Sleeper(clock), Keys(), Ledger(), Connector()
        manager = _manager(ledger, _board(clock), keys, sleep, plugs={"stripe": Plug(stripe, HOUR)})
        await manager.start(_row(), "acme")
        await _settle()
        assert await manager.start(_row(), "acme")
        await _settle()
        assert stripe.reads == 1
        await manager.start(_row(settings={"account": "acct_2"}), "acme")
        await _settle()
        assert stripe.reads == 2
        assert stripe.settings[-1] == {"account": "acct_2"}
        await manager.close()

    asyncio.run(go())


def test_a_connector_that_is_not_installed_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    said = Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        manager = _manager(Ledger(), _board(clock), Keys(), Sleeper(clock), plugs={})
        assert not await manager.start(_row("paddle"), "acme")
        assert manager.running == frozenset()

    asyncio.run(go())
    assert said.names() == ["connector_not_installed"]


def test_reconcile_starts_new_connections_and_stops_gone_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        stripe_a, stripe_b, paddle = _row(), _row(project=BETA), _row("paddle")
        ledger = Ledger([stripe_a, stripe_b])
        plugs = {"stripe": Plug(Connector(), HOUR), "paddle": Plug(Connector("paddle"), HOUR)}
        manager = _manager(ledger, _board(clock), Keys(), Sleeper(clock), plugs=plugs)
        await manager.reconcile()
        await _settle()
        assert manager.running == {(ACME, "stripe"), (BETA, "stripe")}
        assert manager._watches[(BETA, "stripe")].slug == "beta"
        ledger.rows = [stripe_a, paddle]
        await manager.reconcile()
        await _settle()
        assert manager.running == {(ACME, "stripe"), (ACME, "paddle")}
        await manager.close()
        assert manager.running == frozenset()

    asyncio.run(go())


def test_reconcile_keeps_reading_a_connection_it_marked_failing(monkeypatch: pytest.MonkeyPatch) -> None:
    Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        row = _row()
        ledger = Ledger([row])
        down = SourceError(SourceErrorCode.UNAVAILABLE, "down")
        plugs = {"stripe": Plug(Connector(script=[down] * 10), HOUR)}
        manager = _manager(ledger, _board(clock), Keys(), Sleeper(clock, rounds=1), plugs=plugs, fail_after=2)
        await manager.reconcile()
        await _settle()
        assert ledger.statuses[row.id] == "failing"
        ledger.rows = []  # failing is not live, so it drops out of the live list
        await manager.reconcile()
        assert manager.running == {(ACME, "stripe")}
        ledger.statuses[row.id] = "disconnected"  # the customer disconnected it meanwhile
        await manager.reconcile()
        assert manager.running == frozenset()

    asyncio.run(go())


def test_run_reconciles_every_minute_and_closes_when_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    said = Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        ledger = Ledger([_row()])
        ledger.broken = True
        sleep = Sleeper(clock, rounds=2)
        manager = _manager(ledger, _board(clock), Keys(), sleep, plugs={"stripe": Plug(Connector(), HOUR)})
        task = asyncio.create_task(manager.run())
        await _settle()
        ledger.broken = False
        await _settle()
        assert 60.0 in sleep.delays
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert manager.running == frozenset()

    asyncio.run(go())
    assert (
        "connector_manager_failed",
        {"stage": "check the connections", "kind": "ConnectionError"},
    ) in said.lines


def test_fail_after_must_be_positive() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        _manager(Ledger(), None, Keys(), Sleeper(Clock()), plugs={}, fail_after=0)


def test_plug_from_a_connect_block() -> None:
    class Spec:
        reread = timedelta(minutes=15)
        recheck = timedelta(days=1)
        keyless = False

    stripe = Connector()
    assert Plug.from_spec(stripe, Spec()) == Plug(stripe, timedelta(minutes=15), timedelta(days=1))  # type: ignore[arg-type]

    class NoKey(Spec):
        keyless = True

    assert Plug.from_spec(stripe, NoKey()).keyless  # type: ignore[arg-type]


# --- the daily re-check ----------------------------------------------------------------------------


class Checker:
    def __init__(self, results: Sequence[ProbeResult | BaseException]) -> None:
        self.results = list(results)
        self.calls: list[datetime] = []
        self.keys: list[str] = []

    def bind(self, clock: Clock) -> Callable[[ConnectionRow, SecretStr], Awaitable[ProbeResult]]:
        async def check(row: ConnectionRow, key: SecretStr) -> ProbeResult:
            self.calls.append(clock())
            self.keys.append(key.get_secret_value())
            result = self.results.pop(0) if self.results else _write(ProbeVerdict.REFUSED_AS_EXPECTED, 403)
            if isinstance(result, BaseException):
                raise result
            return result

        return check


def test_the_write_probe_runs_again_each_day(monkeypatch: pytest.MonkeyPatch) -> None:
    Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        sleep, keys, ledger, checker = Sleeper(clock, rounds=48), Keys(), Ledger(), Checker([])
        stripe = Connector()
        manager = _manager(
            ledger,
            _board(clock),
            keys,
            sleep,
            plugs={"stripe": Plug(stripe, HOUR)},
            recheck=checker.bind(clock),
        )
        await manager.start(_row(), "acme")
        await _settle()
        assert checker.calls == [NOW + timedelta(days=1), NOW + timedelta(days=2)]
        assert ledger.probes == [("stripe", (WRITE_REFUSED,))] * 2
        assert stripe.reads == 49
        assert len(keys.opened) == 49 + 2
        assert keys.alive() == 0
        await manager.close()

    asyncio.run(go())


def test_where_no_write_probe_is_possible_the_daily_check_reads_and_writes_stay_unverified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said = Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        row = _row(last_probe_at=NOW - timedelta(days=1))  # due for its check at once
        sleep, keys, ledger = Sleeper(clock, rounds=24), Keys(), Ledger()
        refused = ProbeResult(probe=ProbeKind.READ, verdict=ProbeVerdict.UNEXPECTED, status=401)
        checker = Checker([judge_read(200), refused])
        paddle = Connector()
        manager = _manager(
            ledger,
            _board(clock),
            keys,
            sleep,
            plugs={"stripe": Plug(paddle, HOUR)},
            recheck=checker.bind(clock),
        )
        await manager.start(row, "acme")
        await _settle()
        assert ledger.probes == [
            ("stripe", (READ_PASSED, WRITE_UNVERIFIED)),
            ("stripe", (READ_UNEXPECTED,)),
        ]
        assert ledger.moves == []  # a read check that fails never stops the reads by itself
        assert manager.running == {(ACME, "stripe")}
        await manager.close()

    asyncio.run(go())
    failed = [fields for name, fields in said.lines if name == "connector_recheck_failed"]
    assert failed == [
        {"source": "stripe", "project": "acme", "kind": "read", "status": "401", "code": "no_code"}
    ]


def test_a_key_that_can_now_write_is_stopped_and_stays_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    said = Said(monkeypatch)
    alerts: list[str] = []

    async def alert(row: ConnectionRow) -> None:
        alerts.append(row.connector)

    async def go() -> None:
        clock = Clock()
        row = _row(last_probe_at=NOW - timedelta(days=1))  # due for its check at once
        sleep, keys, ledger, board = Sleeper(clock), Keys(), Ledger([row]), _board(clock)
        checker = Checker([_write(ProbeVerdict.KEY_CAN_WRITE, 400)])
        stripe = Connector()
        manager = _manager(
            ledger,
            board,
            keys,
            sleep,
            plugs={"stripe": Plug(stripe, HOUR)},
            recheck=checker.bind(clock),
            now_writes=alert,
        )
        await manager.reconcile()
        await _settle()
        assert ledger.moves == [("stripe", "refused_now_writes")]
        assert ledger.probes == [("stripe", (KEY_CAN_WRITE,))]
        assert manager.running == frozenset()
        assert alerts == ["stripe"]
        detail = board.project("acme")
        assert detail is not None
        assert detail.cards[0].entries[0].text.startswith("Not connected")
        ledger.statuses.clear()  # even if its status was not saved, the same key is not read again
        await manager.reconcile()
        await _settle()
        assert manager.running == frozenset()
        assert stripe.reads == 1
        ledger.rows = [replace(row, rotated_at=NOW)]  # a new key: read again
        await manager.reconcile()
        await _settle()
        assert manager.running == {(ACME, "stripe")}
        assert stripe.reads == 2
        await manager.close()

    asyncio.run(go())
    assert ("connector_now_writes", {"source": "stripe", "project": "acme", "status": "400"}) in said.lines


def test_a_check_that_proves_nothing_keeps_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    said = Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        row = _row(last_probe_at=NOW - timedelta(days=1))
        sleep, keys, ledger = Sleeper(clock, rounds=24), Keys(), Ledger()
        results: list[ProbeResult | BaseException] = [
            _write(ProbeVerdict.UNEXPECTED, 503),
            SourceError(SourceErrorCode.UNAVAILABLE, "down", detail_code="net.timeout"),
        ]
        checker = Checker(results)
        stripe = Connector()
        manager = _manager(
            ledger,
            _board(clock),
            keys,
            sleep,
            plugs={"stripe": Plug(stripe, HOUR)},
            recheck=checker.bind(clock),
        )
        await manager.start(row, "acme")
        await _settle()
        assert ledger.probes == [
            ("stripe", (WRITE_UNEXPECTED,))
        ]  # the one that failed to answer is not written
        assert len(checker.calls) == 2
        assert ledger.moves == []
        assert manager.running == {(ACME, "stripe")}
        await manager.close()

    asyncio.run(go())
    failed = [fields for name, fields in said.lines if name == "connector_recheck_failed"]
    assert failed == [
        {"source": "stripe", "project": "acme", "kind": "write", "status": "503", "code": "no_code"},
        {
            "source": "stripe",
            "project": "acme",
            "kind": "write",
            "status": "no answer",
            "code": "net.timeout",
        },
    ]


def test_a_crashing_check_never_stops_the_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    said = Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        row = _row(last_probe_at=NOW - timedelta(days=1))
        sleep, keys, ledger = Sleeper(clock, rounds=2), Keys(), Ledger()
        checker = Checker([RuntimeError("odd")])
        stripe = Connector()
        manager = _manager(
            ledger,
            _board(clock),
            keys,
            sleep,
            plugs={"stripe": Plug(stripe, HOUR)},
            recheck=checker.bind(clock),
        )
        await manager.start(row, "acme")
        await _settle()
        assert stripe.reads == 3
        assert keys.alive() == 0
        await manager.close()

    asyncio.run(go())
    codes = [fields["code"] for name, fields in said.lines if name == "connector_recheck_failed"]
    assert codes == ["check.runtimeerror"]


# --- the less travelled paths ----------------------------------------------------------------------


class Board:
    """A card board that only writes down what it was asked to do."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def show(  # the CardBoard protocol's shape
        self,
        project_id: str,
        connector: str,
        recipe: CardRecipe | Sequence[CardRecipe],
        batch: ConnectorBatch,
        *,
        read_at: datetime,
        schedule: timedelta,
    ) -> None:
        self.calls.append(("show", project_id, connector))

    def fail(self, project_id: str, connector: str, code: str) -> None:
        self.calls.append(("fail", project_id, connector))

    def hide(self, project_id: str, connector: str) -> None:
        self.calls.append(("hide", project_id, connector))


def test_utc_now_is_an_aware_time_in_utc() -> None:
    before = datetime.now(UTC)
    now = connections.utc_now()
    assert now.tzinfo is UTC
    assert before <= now <= datetime.now(UTC)


def test_a_connection_with_no_project_slug_is_read_and_written_down_but_never_shown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said = Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        row = _row(last_probe_at=NOW - timedelta(days=1) + 2 * HOUR)  # its check falls on the third read
        sleep, keys, ledger, board = Sleeper(clock, rounds=2), Keys(), Ledger([row]), Board()
        checker = Checker([_write(ProbeVerdict.KEY_CAN_WRITE, 400)])
        stripe = Connector(script=[None, SourceError(SourceErrorCode.AUTH, "no")])
        manager = _manager(
            ledger, board, keys, sleep, plugs={"stripe": Plug(stripe, HOUR)}, recheck=checker.bind(clock)
        )  # no now_writes: nobody to alert, the key is still stopped
        assert await manager.start(row, None)
        await _settle()
        assert ledger.reads == [("stripe", READ_OK), ("stripe", "source.auth"), ("stripe", READ_OK)]
        assert ledger.moves == [("stripe", "refused_now_writes")]
        assert manager.running == frozenset()
        assert manager._watches[(ACME, "stripe")].stopped_for_writing
        assert await manager.stop(ACME, "stripe")  # its reader already ended: nothing to cancel
        assert board.calls == []  # no slug: nothing shown, failed or hidden on any project

    asyncio.run(go())
    assert said.names().count("connector_live") == 1
    assert ("connector_now_writes", {"source": "stripe", "project": "unknown", "status": "400"}) in said.lines
    projects = {fields["project"] for _, fields in said.lines if "project" in fields}
    assert projects == {"unknown"}


def test_a_check_due_before_the_next_read_runs_without_reading_early(monkeypatch: pytest.MonkeyPatch) -> None:
    Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        sleep, keys, ledger, checker = Sleeper(clock, rounds=1), Keys(), Ledger(), Checker([])
        stripe = Connector()
        plug = Plug(stripe, HOUR, recheck=timedelta(minutes=30))
        manager = _manager(ledger, Board(), keys, sleep, plugs={"stripe": plug}, recheck=checker.bind(clock))
        await manager.start(_row(), "acme")
        await _settle()
        assert checker.calls == [NOW + timedelta(minutes=30)]
        assert stripe.reads == 1  # the read is not due for another half hour
        assert ledger.probes == [("stripe", (WRITE_REFUSED,))]
        assert sleep.delays == [1800.0, 1800.0]  # woke for the check, then waits for the read
        await manager.close()

    asyncio.run(go())


def test_a_key_that_can_now_write_is_stopped_with_no_one_to_alert(monkeypatch: pytest.MonkeyPatch) -> None:
    Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        row = _row(last_probe_at=NOW - timedelta(days=1))
        sleep, keys, ledger, board = Sleeper(clock), Keys(), Ledger(), Board()
        checker = Checker([_write(ProbeVerdict.KEY_CAN_WRITE, 400)])
        manager = _manager(
            ledger, board, keys, sleep, plugs={"stripe": Plug(Connector(), HOUR)}, recheck=checker.bind(clock)
        )
        await manager.start(row, "acme")
        await _settle()
        assert ledger.moves == [("stripe", "refused_now_writes")]
        assert board.calls[-1] == ("hide", "acme", "stripe")
        assert manager.running == frozenset()
        # Stopping a reader that already ended takes its card down once more, and cancels nothing.
        assert await manager.stop(ACME, "stripe")
        assert board.calls[-1] == ("hide", "acme", "stripe")

    asyncio.run(go())


def test_without_a_checker_a_recheck_does_nothing() -> None:
    async def go() -> None:
        clock = Clock()
        ledger, keys = Ledger(), Keys()
        manager = _manager(ledger, Board(), keys, Sleeper(clock), plugs={"stripe": Plug(Connector(), HOUR)})
        await manager.start(_row(), "acme")
        await _settle()
        opened = len(keys.opened)
        assert await manager._watches[(ACME, "stripe")].check_once() is False
        assert len(keys.opened) == opened  # no key opened for a check that cannot run
        assert ledger.probes == []
        await manager.close()

    asyncio.run(go())


def test_a_new_slug_for_the_same_connection_moves_its_card(monkeypatch: pytest.MonkeyPatch) -> None:
    Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        board, stripe = Board(), Connector()
        manager = _manager(Ledger(), board, Keys(), Sleeper(clock), plugs={"stripe": Plug(stripe, HOUR)})
        await manager.start(_row(), "acme")
        await _settle()
        assert await manager.start(_row(), "acme-renamed")  # the project was renamed
        await _settle()
        assert board.calls == [
            ("show", "acme", "stripe"),
            ("hide", "acme", "stripe"),
            ("show", "acme-renamed", "stripe"),
        ]
        assert manager._watches[(ACME, "stripe")].slug == "acme-renamed"
        assert stripe.reads == 2
        await manager.close()

    asyncio.run(go())


def test_a_reader_that_ended_is_started_again(monkeypatch: pytest.MonkeyPatch) -> None:
    Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        stripe = Connector()
        manager = _manager(Ledger(), Board(), Keys(), Sleeper(clock), plugs={"stripe": Plug(stripe, HOUR)})
        await manager.start(_row(), "acme")
        await _settle()
        old = manager._watches[(ACME, "stripe")].task
        assert old is not None
        old.cancel()  # it ended for a reason other than a key that can write
        await asyncio.gather(old, return_exceptions=True)
        assert manager.running == frozenset()
        assert await manager.start(_row(), "acme")
        await _settle()
        assert manager.running == {(ACME, "stripe")}
        assert manager._watches[(ACME, "stripe")].task is not old
        assert stripe.reads == 2
        await manager.close()

    asyncio.run(go())


# --- a connection with no key (uptime) -------------------------------------------------------------------


def test_a_connection_with_no_key_opens_nothing_and_is_never_rechecked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Said(monkeypatch)
    made: list[ConnectionRow] = []

    @asynccontextmanager
    async def keyless(row: ConnectionRow) -> AsyncIterator[JsonReader]:
        made.append(row)
        yield object()  # type: ignore[misc]  # the fake connector never calls it

    async def go() -> None:
        clock = Clock()
        sleep, keys, ledger, checker = Sleeper(clock, rounds=30), Keys(), Ledger(), Checker([])
        watch = Connector("uptime")
        manager = ConnectorManager(
            ledger,
            {"uptime": Plug(watch, HOUR, keyless=True)},
            _board(clock),
            open_key=keys.open,
            client_for=keys.client,
            recheck=checker.bind(clock),
            clock=clock,
            sleep=sleep,
            keyless_client=keyless,
        )
        row = _row("uptime", settings={"addresses": ["https://shop.example.com"]})
        await manager.start(row, "acme")
        await _settle()
        assert watch.reads == 31
        assert keys.opened == []  # no key is ever opened
        assert checker.calls == []  # a day passed: still no re-check, there is no key to re-check
        assert {r.connector for r in made} == {"uptime"}
        assert watch.settings[0] == {"addresses": ("https://shop.example.com",)}
        await manager.close()

    asyncio.run(go())


def test_a_connection_with_no_key_and_no_client_fails_its_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    Said(monkeypatch)

    async def go() -> None:
        clock = Clock()
        ledger = Ledger()
        manager = _manager(
            ledger,
            _board(clock),
            Keys(),
            Sleeper(clock),
            plugs={"uptime": Plug(Connector("uptime"), HOUR, keyless=True)},
        )
        await manager.start(_row("uptime"), "acme")
        await _settle()
        assert ledger.reads == [("uptime", "source.refused")]
        await manager.close()

    asyncio.run(go())


# --- a backend's state alone, between full reads -------------------------------------------------------


class Backend(Connector):
    """A connector whose project can stop by itself: read in full every 5 minutes, its state each minute."""

    def __init__(self, states: Sequence[BaseException | None] = ()) -> None:
        super().__init__("supabase")
        self.states = list(states)
        self.asked: list[tuple[str, datetime]] = []
        self.busy = False

    async def _one(self, what: str, now: datetime) -> None:
        assert not self.busy  # two reads of one connection never overlap
        self.busy = True
        self.asked.append((what, now))
        await asyncio.sleep(0)
        self.busy = False

    async def reader(self, http: JsonReader, settings: Mapping[str, object], now: datetime) -> ConnectorBatch:
        await self._one("full", now)
        return BackendHealth(
            source="supabase",
            project_ref="refrefref",
            state=ProjectState.HEALTHY,
            services=(),
            fetched_at=now,
        )

    async def read_state(self, http: JsonReader, settings: object, now: datetime) -> BackendState:
        await self._one("state", now)
        step = self.states.pop(0) if self.states else None
        if step is not None:
            raise step
        return BackendState(state=ProjectState.PAUSED, fetched_at=now)

    def card(self, batch: ConnectorBatch) -> CardRecipe:
        return CardRecipe(card_id="supabase", title="Backend", source_label="Supabase")


def _seconds(backend: Backend) -> list[tuple[str, int]]:
    return [(what, int((at - NOW).total_seconds())) for what, at in backend.asked]


def _watched(backend: Backend, rounds: int, monkeypatch: pytest.MonkeyPatch) -> tuple[Said, HeldRead]:
    said = Said(monkeypatch)
    clock = Clock()
    board, keys, ledger = _board(clock), Keys(), Ledger()
    held: list[HeldRead | None] = []

    async def go() -> None:
        manager = _manager(
            ledger, board, keys, Sleeper(clock, rounds), plugs={"supabase": Plug(backend, FIVE)}
        )
        await manager.start(_row("supabase"), "acme")
        await _settle()
        held.append(board.held("acme", "supabase"))
        # Twice at once, as when someone changes an assignment while the reader is at work.
        await asyncio.gather(manager.read_again("supabase"), manager.read_again("supabase"))
        await manager.close()

    asyncio.run(go())
    assert keys.alive() == 0
    assert [code for _, code in ledger.reads] == ["read.ok"] * len(ledger.reads)  # full reads only
    assert len(ledger.reads) == sum(what == "full" for what, _ in backend.asked)
    assert held[0] is not None
    return said, held[0]


def test_a_backends_state_is_read_every_45_seconds_between_full_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = Backend()
    _, held = _watched(backend, 8, monkeypatch)
    assert _seconds(backend)[:-2] == [
        ("full", 0), *(("state", 45 * n) for n in range(1, 7)), ("full", 300), ("state", 345),
    ]  # fmt: skip
    assert held.backend is not None
    assert held.backend.state is ProjectState.PAUSED  # the full read said healthy, the state since then not


def test_a_state_that_cannot_be_read_costs_nothing_and_is_asked_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = Backend([SourceError(SourceErrorCode.UNAVAILABLE, "down"), RuntimeError("odd")])
    said, held = _watched(backend, 3, monkeypatch)
    assert _seconds(backend)[:4] == [("full", 0), ("state", 45), ("state", 90), ("state", 135)]
    assert said.names().count("connector_state_unread") == 2
    assert held.failures == 0


def test_a_clock_set_back_stops_no_read(monkeypatch: pytest.MonkeyPatch) -> None:
    Said(monkeypatch)
    clock, passed, asked_at = Clock(), [0.0], list[float]()

    class Noted(Backend):
        async def _one(self, what: str, now: datetime) -> None:
            asked_at.append(passed[0])
            await super()._one(what, now)

    class SetBack(Sleeper):
        """The clock is set back an hour at every tenth wait; the seconds that really passed go on."""

        async def __call__(self, seconds: float) -> None:
            await super().__call__(seconds)
            passed[0] += seconds
            if len(self.delays) % 10 == 0:
                clock.now -= HOUR

    async def go() -> None:
        manager = _manager(
            Ledger(), _board(clock), Keys(), SetBack(clock, 60), plugs={"supabase": Plug(Noted(), FIVE)}
        )
        await manager.start(_row("supabase"), "acme")
        await _settle()
        await manager.close()

    asyncio.run(go())
    assert clock.now < NOW  # it was set back, six times
    assert passed[0] > 40 * 60
    assert max(b - a for a, b in pairwise(asked_at)) <= STATE_EVERY.total_seconds()


def test_a_connection_marked_failing_is_read_again_after_a_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    Said(monkeypatch)
    ledger, clock = Ledger([_row("stripe", status="failing")]), Clock()

    async def go() -> None:
        manager = _manager(
            ledger, _board(clock), Keys(), Sleeper(clock), plugs={"stripe": Plug(Connector(), HOUR)}
        )
        await manager.reconcile()
        await _settle()
        assert len(manager.running) == 1
        await manager.close()

    asyncio.run(go())
    assert ledger.reads == [("stripe", READ_OK)]
    assert ledger.moves == [("stripe", "live")]  # its first good read brings it back


def test_a_full_read_that_hangs_ends_as_a_failed_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(connections, "READ_LIMIT_S", 0.01)

    class Hangs(Backend):
        async def reader(self, http: JsonReader, settings: object, now: datetime) -> ConnectorBatch:
            await asyncio.sleep(60)
            raise NotImplementedError

    clock = Clock()
    board = _board(clock)

    async def go() -> None:
        manager = _manager(Ledger(), board, Keys(), Sleeper(clock), plugs={"supabase": Plug(Hangs(), FIVE)})
        await manager.start(_row("supabase"), "acme")
        await asyncio.sleep(0.2)
        held = board.held("acme", "supabase")
        await manager.close()
        assert held is not None
        assert (held.failures, held.backend) == (1, None)

    asyncio.run(go())
