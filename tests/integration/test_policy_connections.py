"""Connecting a connector through the policy layer, against a real database and vault (F21 slice 4).

A proven key is sealed, its connection made and its audit entry written in one
transaction, and opens again only for its own slot; a refused key leaves no
trace but the audit entry; a new key replaces the old one in place; disconnect
and remove delete the key with the status change; if any part of a connect
fails, none of it is kept. The connector, its probe client and Windows Hello
are stand-ins; the vault, the store and the audit chain are real.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import asyncpg
import pytest
from pydantic import SecretStr

from agentzaaheen.core.broker import KeySealer, open_credential
from agentzaaheen.core.policy import (
    AttemptLimiter,
    AuditEntry,
    Channel,
    ConnectorControl,
    ConnectOutcome,
    ConnectPlan,
    ConnectVerdict,
    Ledger,
    Role,
)
from agentzaaheen.core.policy.ledger import entry_from_row
from agentzaaheen.core.registry.connectors import ConnectSpec
from agentzaaheen.core.sdk import ProbeAnswer, ProbeHttp, ProbeResult, WriteRefusal, judge_read, judge_write
from agentzaaheen.core.sdk.connect import ConnectSettings, ProbeMethod
from agentzaaheen.core.store import AuditRow, AuditRows, Connections, Database, SealedRow, SlotKey
from agentzaaheen.core.vault import CredentialSlot, Keyring, MasterKey
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run

TENANT = uuid4()
PROJECT = uuid4()
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
RING = Keyring([MasterKey.generate("laptop-test")], "laptop-test")
KEY = SecretStr("zk_live_" + "Q7" * 12)  # never a real key
NEW_KEY = SecretStr("zk_live_" + "W3" * 12)
SETTINGS = {"account": "acme-shop"}
ME: dict[str, Any] = {"role": Role.CHAIRMAN, "channel": Channel.DASHBOARD, "now": NOW}
SLOT = CredentialSlot(
    tenant_id=TENANT, project_id=PROJECT, connector="acme", name="api_key", environment="production"
)

SPEC = ConnectSpec.model_validate(
    {
        "display_name": "Acme Billing",
        "applies_to": "any",
        "key_format": r"^zk_(live|test)_[A-Za-z0-9]{10,200}$",
        "key_label": "Acme read key",
        "settings": [{"name": "account", "label": "Account name", "pattern": r"^[a-z0-9-]{1,40}$"}],
        "guide": {"steps": ["Make a read key."], "deep_link": "https://acme.test/keys"},
        "required_read_permissions": ["Items: read"],
        "read_probe": "GET /v1/items",
        "write_probe": "POST /v1/items",
        "cards": ["revenue"],
        "reread": "1h",
        "expiry": "default:90d",
    }
)


@pytest.fixture(autouse=True)
def _workspace(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, PROJECT))


class _Http:
    def __init__(self, write_status: int) -> None:
        self.write_status = write_status

    async def probe(
        self, method: ProbeMethod, path: str, *, params: Mapping[str, str], body: Mapping[str, object] | None
    ) -> ProbeAnswer:
        return ProbeAnswer(200 if method == "GET" else self.write_status)


class _Acme:
    source = "acme"

    async def read_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:
        return judge_read((await http.probe("GET", "/v1/items", params={}, body=None)).status)

    async def write_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:
        answer = await http.probe("POST", "/v1/items", params={}, body={})
        return judge_write(answer.status, None, WriteRefusal(statuses=frozenset({403})))

    async def reader(self, *_: object) -> Any:  # not used here
        raise NotImplementedError

    def card(self, _: object) -> Any:  # not used here
        raise NotImplementedError


class _Hello:
    async def step_up_options(self, purpose: str) -> dict[str, object]:
        return {"purpose": purpose}

    async def step_up(self, purpose: str, answer: dict[str, object]) -> datetime | None:
        return NOW


def _control(db: Database, write_status: int = 403) -> ConnectorControl:
    plan = ConnectPlan("acme", SPEC, _Acme(), "api.acme.test", lambda key: {"Authorization": key})

    @asynccontextmanager
    async def opener(_: ConnectPlan, __: SecretStr, ___: tuple[str, ...]) -> AsyncIterator[ProbeHttp]:
        yield _Http(write_status)

    return ConnectorControl(
        db, TENANT, PROJECT, project="shop", plans=lambda name: plan if name == "acme" else None,
        opener=opener, limiter=AttemptLimiter(), sealer=KeySealer(RING), passkeys=_Hello(),
    )  # fmt: skip


_COUNTS = {
    "sealed_secrets": "SELECT count(*) FROM agentzaaheen.sealed_secrets WHERE project_id = $1",
    "workspace_connectors": "SELECT count(*) FROM agentzaaheen.workspace_connectors WHERE project_id = $1",
}


async def _count(url: str, table: str) -> int:
    conn = await asyncpg.connect(url)
    try:
        return int(await conn.fetchval(_COUNTS[table], PROJECT))
    finally:
        await conn.close()


async def _connect(db: Database, write_status: int = 403) -> ConnectOutcome:
    return await _control(db, write_status).connect("acme", SETTINGS, KEY, {"id": "c"}, **ME)


def test_a_proven_key_is_sealed_connected_and_audited(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            outcome = await _connect(db)
            assert outcome.verdict is ConnectVerdict.DONE
            scope = db.scoped(TENANT, PROJECT)
            assert (await open_credential(scope, RING, SLOT)).get_secret_value() == KEY.get_secret_value()
            row = await Connections(scope).get("acme")
            assert row is not None
            assert row.status == "live"
            assert row.settings == SETTINGS
            assert row.last_probe_codes[0] == "probe.read.passed"
            report = await Ledger(db, TENANT).verify()
            assert report.ok
            entries = [e for e in await _entries(db) if e.action == "connections.connect"]
            assert [(e.outcome.value, e.reason_code) for e in entries] == [("allow", "connections.done")]
        conn = await asyncpg.connect(test_db.admin_url)
        try:
            stored = await conn.fetchrow(
                "SELECT expires_at, access, ciphertext FROM agentzaaheen.sealed_secrets"
                " WHERE project_id = $1",
                PROJECT,
            )
            assert stored is not None
            assert stored["access"] == "read_only"
            assert stored["expires_at"] == NOW + timedelta(days=90)
            assert KEY.get_secret_value().encode() not in bytes(stored["ciphertext"])
            dumped = await conn.fetchval(
                "SELECT string_agg(details::text || target_ref, ' ') FROM agentzaaheen.audit_log"
            )
            assert KEY.get_secret_value() not in dumped
        finally:
            await conn.close()

    run(body())


@pytest.mark.parametrize("write_status", [201, 400, 404])
def test_a_refused_key_leaves_only_its_audit_entry(test_db: ScratchDb, write_status: int) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            outcome = await _connect(db, write_status)
            assert outcome.verdict in {ConnectVerdict.KEY_REFUSED, ConnectVerdict.WRITE_WENT_THROUGH}
            assert outcome.alarm == (write_status == 201)
            entries = [e for e in await _entries(db) if e.action == "connections.connect"]
            assert [e.outcome.value for e in entries] == ["deny"]
        assert await _count(test_db.admin_url, "sealed_secrets") == 0
        assert await _count(test_db.admin_url, "workspace_connectors") == 0

    run(body())


def test_a_new_key_replaces_the_old_one_in_place(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            refused = await _control(db, 422).rotate("acme", NEW_KEY, {"id": "c"}, **ME)
            assert refused.verdict is ConnectVerdict.KEY_REFUSED
            scope = db.scoped(TENANT, PROJECT)
            assert (await open_credential(scope, RING, SLOT)).get_secret_value() == KEY.get_secret_value()
            later = {**ME, "now": NOW + timedelta(hours=1)}
            done = await _control(db).rotate("acme", NEW_KEY, {"id": "c"}, **later)
            assert done.verdict is ConnectVerdict.DONE
            assert (await open_credential(scope, RING, SLOT)).get_secret_value() == NEW_KEY.get_secret_value()
            row = await Connections(scope).get("acme")
            assert row is not None
            assert row.rotated_at == NOW + timedelta(hours=1)
            assert (await Ledger(db, TENANT).verify()).ok
        assert await _count(test_db.admin_url, "sealed_secrets") == 1

    run(body())


@pytest.mark.parametrize(("method", "status"), [("disconnect", "disconnected"), ("remove", "removed")])
def test_taking_away_deletes_the_key_with_the_status(test_db: ScratchDb, method: str, status: str) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect(db)
            control = _control(db)
            outcome = await getattr(control, method)(
                "acme", role=Role.CHAIRMAN, channel=Channel.TELEGRAM, now=NOW
            )
            assert outcome.verdict is ConnectVerdict.DONE
            rows = await Connections(db.scoped(TENANT, PROJECT)).list_for_workspace(include_removed=True)
            assert [r.status for r in rows] == [status]
            assert (await Ledger(db, TENANT).verify()).ok
        assert await _count(test_db.admin_url, "sealed_secrets") == 0

    run(body())


def test_if_the_audit_entry_fails_neither_the_key_nor_the_connection_is_kept(test_db: ScratchDb) -> None:
    def broken(_: AuditRow | None) -> AuditRow:
        raise ValueError("the chain step failed")

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            sealed = KeySealer(RING).seal(
                SlotKey(TENANT, PROJECT, "acme", "api_key", "production"),
                KEY,
                expires_at=None,
                access="read_only",
            )
            assert isinstance(sealed, SealedRow)
            with pytest.raises(ValueError, match="chain step"):
                await Connections(db.scoped(TENANT, PROJECT)).connect_sealed(
                    "acme", key=sealed, settings=SETTINGS, probe_codes=["probe.read.passed"], probed_at=NOW,
                    by="user:chairman", at=NOW, audit=broken,
                )  # fmt: skip
        assert await _count(test_db.admin_url, "sealed_secrets") == 0
        assert await _count(test_db.admin_url, "workspace_connectors") == 0

    run(body())


async def _entries(db: Database) -> list[AuditEntry]:
    return [entry_from_row(row) for row in await AuditRows(db.scoped(TENANT)).all_rows()]
