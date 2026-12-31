"""The connector manager's ledger against the real database (F21 slice 5, migration 0033).

The ledger lists live connections behind each workspace's wall, names each
workspace's slug, reads a connection's status (``None`` once it is replaced by
a newer one), and writes down reads, probes and the manager's status moves as
``system:connector-manager``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from agentzaaheen.core.runner.connections import MANAGER, READ_OK, WRITE_REFUSED, StoreLedger
from agentzaaheen.core.store import Connections, Database
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run

TENANT = UUID("00000000-0000-4000-8000-0000000021d1")
ACME = UUID("00000000-0000-4000-8000-0000000021d2")
BETA = UUID("00000000-0000-4000-8000-0000000021d3")
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
LATER = NOW + timedelta(hours=1)


@pytest.fixture(autouse=True)
def _workspaces(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, ACME, BETA))


async def _connect(db: Database, workspace: UUID, connector: str = "stripe") -> None:
    await Connections(db.scoped(TENANT, workspace)).upsert(
        connector,
        settings={"account": "acct_1"},
        probe_codes=("probe.read_ok", "probe.write_refused"),
        probed_at=NOW,
        by="user:chairman",
        at=NOW,
    )


def test_lists_live_connections_and_slugs(test_db: ScratchDb) -> None:
    async def go() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db, ACME)
            await _connect(db, BETA, "github")
            ledger = StoreLedger(db.scoped(TENANT))
            rows = await ledger.live()
            assert {(row.project_id, row.connector) for row in rows} == {(ACME, "stripe"), (BETA, "github")}
            assert await ledger.slugs() == {ACME: f"w-{ACME.hex}", BETA: f"w-{BETA.hex}"}

    run(go())


def test_writes_reads_probes_and_status_as_the_manager(test_db: ScratchDb) -> None:
    async def go() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db, ACME)
            ledger = StoreLedger(db.scoped(TENANT))
            (row,) = await ledger.live()
            await ledger.record_read(row, READ_OK, at=LATER)
            await ledger.record_probe(row, [WRITE_REFUSED], at=LATER)
            assert await ledger.set_status(row, "failing", at=LATER)
            assert await ledger.status(row) == "failing"
            (failing,) = await ledger.live()  # still read, so it can come back by itself
            assert (failing.id, failing.status) == (row.id, "failing")
            now = await Connections(db.scoped(TENANT, ACME)).get("stripe")
            assert now is not None
            assert (now.last_read_code, now.last_read_at) == (READ_OK, LATER)
            assert (now.last_probe_codes, now.status_by) == ((WRITE_REFUSED,), MANAGER)
            assert await ledger.set_status(row, "live", at=LATER)  # back from failing
            assert await ledger.set_status(row, "refused_now_writes", at=LATER)
            assert await ledger.live() == []  # a key that can write is never read with again

    run(go())


def test_a_replaced_connection_has_no_status(test_db: ScratchDb) -> None:
    async def go() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db, ACME)
            ledger = StoreLedger(db.scoped(TENANT))
            (row,) = await ledger.live()
            repo = Connections(db.scoped(TENANT, ACME))
            assert await repo.set_status("stripe", "removed", by="user:chairman", at=LATER)
            assert await ledger.status(row) is None
            await _connect(db, ACME)  # a new connection beside the removed one
            assert await ledger.status(row) is None  # not this one

    run(go())
