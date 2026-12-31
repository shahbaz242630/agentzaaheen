"""ConnectorManager and a shared account: each workspace's card shows only its own items (20 Dec 2026).

One made-up Healthchecks-like account holds items for two made-up workspaces, ``acme`` and ``beta``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from uuid import UUID

import pytest

from agentzaaheen.core.runner.connections import (
    ConnectorManager,
    OwnerBook,
    Plug,
    UnownedItems,
    owners_from,
)
from agentzaaheen.core.sdk import (
    CardRecipe,
    CheckStatus,
    ConnectorBatch,
    HeartbeatCheck,
    HeartbeatReport,
    JsonReader,
    ProbeResult,
    SharedItem,
    SharedRead,
)
from agentzaaheen.core.store import ConnectionRow
from tests.unit.test_runner_connections import (
    ACME,
    BETA,
    SLUGS,
    Clock,
    Keys,
    Ledger,
    Said,
    Sleeper,
    _row,
    _settle,
)

HC = "hcfake"
RECIPE = CardRecipe(card_id="heartbeats", title="Heartbeats", source_label="Fake")
ITEMS = (
    SharedItem(key="k-acme", slug="acme-backup", name="Acme backup", status="up"),
    SharedItem(key="k-beta", slug="nightly", tags=("beta",), status="down"),
    SharedItem(key="k-lost", slug="mystery", name="Mystery job", status="up"),
    SharedItem(key="k-mine", slug="mine-job", tags=("writer",), status="up"),
)


class SharedConnector:
    """A shared account: every read gives ITEMS; the batch is a heartbeat report of the kept keys."""

    def __init__(self) -> None:
        self.reads = 0
        self.fail = False

    @property
    def source(self) -> str:
        return HC

    async def read_probe(self, http: object, settings: object) -> ProbeResult:  # pragma: no cover
        raise NotImplementedError

    async def write_probe(self, http: object, settings: object) -> ProbeResult:  # pragma: no cover
        raise NotImplementedError

    async def reader(self, http: JsonReader, settings: Mapping[str, object], now: datetime) -> ConnectorBatch:
        raise AssertionError("a shared account is read through shared_read")  # pragma: no cover

    def tag_of(self, settings: Mapping[str, object]) -> str | None:
        tag = settings.get("tag")
        return tag if isinstance(tag, str) and tag else None

    async def shared_read(
        self, http: JsonReader, settings: Mapping[str, object], now: datetime
    ) -> SharedRead:
        self.reads += 1
        if self.fail:
            raise RuntimeError("boom")

        def keep(keys: frozenset[str]) -> ConnectorBatch:
            checks = tuple(
                HeartbeatCheck(slug=i.slug or "x", status=CheckStatus.UP) for i in ITEMS if i.key in keys
            )
            return HeartbeatReport(checks=checks, fetched_at=now)

        return SharedRead(items=ITEMS, keep=keep)

    def card(self, batch: ConnectorBatch) -> CardRecipe:
        return RECIPE


class OwnerLedgerFake(Ledger):
    """The fake ledger, also knowing the workspaces, each connection's settings and the assignments."""

    def __init__(self, rows: Sequence[ConnectionRow] = (), names: Mapping[UUID, str] | None = None) -> None:
        super().__init__(rows)
        self.names = dict(names or {ACME: "Acme", BETA: "Beta"})
        self.assigned: dict[str, UUID] = {}
        self.books = 0

    async def owner_book(self, connector: str) -> OwnerBook:
        self.books += 1
        return OwnerBook(
            workspaces=tuple((wid, SLUGS[wid], name) for wid, name in self.names.items()),
            settings={row.project_id: row.settings for row in self.rows if row.connector == connector},
            assigned=dict(self.assigned),
        )


class Board:
    def __init__(self) -> None:
        self.shown: dict[str, list[str]] = {}
        self.failed: list[tuple[str, str]] = []

    def show(
        self, project_id: str, connector: str, recipe: object, batch: ConnectorBatch, **_: object
    ) -> None:
        assert isinstance(batch, HeartbeatReport)
        self.shown[project_id] = [c.slug for c in batch.checks]

    def fail(self, project_id: str, connector: str, code: str) -> None:
        self.failed.append((project_id, code))

    def saw_state(self, project_id: str, connector: str, state: object) -> None:
        raise AssertionError("a shared account has no backend state")

    def hide(self, project_id: str, connector: str) -> None:
        self.shown.pop(project_id, None)


def _manager(ledger: Ledger, board: Board, connector: SharedConnector) -> tuple[ConnectorManager, Clock]:
    clock = Clock()
    keys = Keys()
    manager = ConnectorManager(
        ledger,
        {HC: Plug(connector, timedelta(hours=1))},
        board,
        open_key=keys.open,
        client_for=keys.client,
        clock=clock,
        sleep=Sleeper(clock),
    )
    return manager, clock


def _rows() -> list[ConnectionRow]:
    return [_row(HC, ACME, settings={}), _row(HC, BETA, settings={})]


def test_each_workspace_sees_only_its_own_items_and_the_rest_are_listed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said = Said(monkeypatch)

    async def go() -> None:
        ledger, board, hc = OwnerLedgerFake(_rows()), Board(), SharedConnector()
        manager, _ = _manager(ledger, board, hc)
        assert await manager.unowned() == UnownedItems(checked=False)
        await manager.reconcile()
        await _settle()
        assert board.shown == {"acme": ["acme-backup"], "beta": ["nightly"]}
        found = await manager.unowned()
        assert found.checked
        assert [(g.connector, [i.key for i in g.items]) for g in found.groups] == [(HC, ["k-lost", "k-mine"])]
        assert sorted(i.key for i in manager.items_of(HC)) == ["k-acme", "k-beta", "k-lost", "k-mine"]
        assert manager.items_of("other") == ()
        # The owner assigns the lost one to beta: listed no more, and beta's card shows it after a new read.
        ledger.assigned["k-lost"] = BETA
        assert [i.key for i in (await manager.unowned()).groups[0].items] == ["k-mine"]
        await manager.read_again(HC)
        assert board.shown["beta"] == ["nightly", "mystery"]
        await manager.read_again("other")  # nothing of that connector: nothing happens
        await manager.close()

    asyncio.run(go())
    sorted_lines = [fields for name, fields in said.lines if name == "shared_items_sorted"]
    assert {"source": HC, "project": "acme", "checks": 1, "count": 2} in sorted_lines
    assert {"source": HC, "project": "beta", "checks": 2, "count": 1} in sorted_lines
    for fields in sorted_lines:  # counts and our own names only: never an item's name
        assert "Mystery" not in str(fields)


def test_a_connection_with_its_own_tag_claims_the_items_carrying_it(monkeypatch: pytest.MonkeyPatch) -> None:
    Said(monkeypatch)

    async def go() -> None:
        rows = [_row(HC, ACME, settings={"tag": "writer"}), _row(HC, BETA, settings={})]
        ledger, board, hc = OwnerLedgerFake(rows), Board(), SharedConnector()
        manager, _ = _manager(ledger, board, hc)
        await manager.reconcile()
        await _settle()
        # acme's tag is "writer" now, so its slug no longer tags, but its name still matches acme-backup.
        assert board.shown["acme"] == ["acme-backup", "mine-job"]
        found = await manager.unowned()
        assert [i.key for i in found.groups[0].items] == ["k-lost"]
        await manager.close()

    asyncio.run(go())


def test_nothing_unowned_means_no_groups(monkeypatch: pytest.MonkeyPatch) -> None:
    Said(monkeypatch)

    async def go() -> None:
        ledger, board, hc = OwnerLedgerFake(_rows()), Board(), SharedConnector()
        ledger.assigned = {"k-lost": ACME, "k-mine": BETA}
        manager, _ = _manager(ledger, board, hc)
        await manager.reconcile()
        await _settle()
        assert await manager.unowned() == UnownedItems(checked=True, groups=())
        await manager.close()

    asyncio.run(go())


def test_a_failed_shared_read_keeps_nothing_and_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    said = Said(monkeypatch)

    async def go() -> None:
        ledger, board, hc = OwnerLedgerFake(_rows()[:1]), Board(), SharedConnector()
        hc.fail = True
        manager, _ = _manager(ledger, board, hc)
        await manager.reconcile()
        await _settle()
        assert board.failed == [("acme", "read.crashed")]
        assert await manager.unowned() == UnownedItems(checked=False)
        await manager.close()

    asyncio.run(go())
    assert "connector_read_crashed" in said.names()


def test_without_an_owner_ledger_a_shared_connector_is_read_the_plain_way(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Said(monkeypatch)

    class Plain(SharedConnector):
        async def reader(
            self, http: JsonReader, settings: Mapping[str, object], now: datetime
        ) -> ConnectorBatch:
            return HeartbeatReport(checks=(), fetched_at=now)

    async def go() -> None:
        ledger, board, hc = Ledger(_rows()[:1]), Board(), Plain()
        manager, _ = _manager(ledger, board, hc)
        await manager.reconcile()
        await _settle()
        assert board.shown == {"acme": []}
        assert hc.reads == 0
        assert await manager.unowned() == UnownedItems(checked=False)
        await manager.close()

    asyncio.run(go())


def test_owners_come_from_each_workspaces_own_data() -> None:
    gone = UUID(int=99)
    book = OwnerBook(
        workspaces=((ACME, "acme", "Acme"), (BETA, "beta", "Beta")),
        settings={ACME: {"tag": "writer"}},
        assigned={"k1": BETA, "k2": gone},  # an assignment to a workspace no longer active is dropped
    )
    owners = owners_from(book, SharedConnector())
    assert [(m.slug, m.own_tag) for m in owners.marks] == [("acme", "writer"), ("beta", "beta")]
    assert owners.assigned == {"k1": "beta"}
