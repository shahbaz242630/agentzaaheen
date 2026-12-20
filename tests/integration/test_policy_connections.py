"""Connecting a connector through the policy layer, against a real database and vault (F21 slice 4).

A proven key is sealed, its connection made and its audit entry written in one
transaction, and opens again only for its own slot; a refused key leaves no
trace but the audit entry; a new key replaces the old one in place; disconnect
and remove delete the key with the status change; if any part of a connect
fails, none of it is kept. A service with no key (uptime) is connected with its
settings and audit entry together and nothing sealed, and is taken away with no
sealed slot to delete. The connector, its probe client and Windows Hello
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
    Principal,
)
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import entry_from_row
from agentzaaheen.core.registry.connectors import ConnectSpec
from agentzaaheen.core.sdk import ProbeAnswer, ProbeHttp, ProbeResult, WriteRefusal, judge_read, judge_write
from agentzaaheen.core.sdk.connect import ConnectSettings, ProbeMethod
from agentzaaheen.core.store import AuditRow, AuditRows, Connections, Database, SealedRow, SlotKey
from agentzaaheen.core.vault import CredentialSlot, Keyring, MasterKey
from tests.fixtures.principals import OWNER
from tests.integration.conftest import ScratchDb, add_workspaces, open_db, run

TENANT = uuid4()
PROJECT = uuid4()
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
RING = Keyring([MasterKey.generate("laptop-test")], "laptop-test")
KEY = SecretStr("zk_live_" + "Q7" * 12)  # never a real key
NEW_KEY = SecretStr("zk_live_" + "W3" * 12)
SETTINGS = {"account": "acme-shop"}
ME: dict[str, Any] = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": NOW}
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

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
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


def test_the_owner_connects_with_the_key_saved_on_this_server_sealed_and_audited_as_such(
    test_db: ScratchDb,
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            outcome = await _control(db).connect("acme", SETTINGS, KEY, {"id": "c"}, saved=True, **ME)
            assert outcome.verdict is ConnectVerdict.DONE
            scope = db.scoped(TENANT, PROJECT)
            assert (await open_credential(scope, RING, SLOT)).get_secret_value() == KEY.get_secret_value()
            assert (await Ledger(db, TENANT).verify()).ok
            entries = [e for e in await _entries(db) if e.action == "connections.connect_saved"]
            assert [(e.outcome.value, e.reason_code) for e in entries] == [("allow", "connections.done")]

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
                "acme", principal=OWNER, channel=Channel.TELEGRAM, now=NOW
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


# ---- a service with no key (uptime, key_format: none) ---------------------------------------------------

WATCH = {"addresses": ["https://shop.example.com", "https://shop.example.com/sign-in"]}
KEYLESS = ConnectSpec.model_validate(
    {
        "display_name": "Watch",
        "applies_to": "any",
        "key_format": "none",
        "settings": [
            {
                "name": "addresses",
                "label": "Addresses to watch",
                "kind": "list",
                "public": True,
                "pattern": r"^https://[a-z0-9.-]+(/[A-Za-z0-9._~/-]*)?$",
            }
        ],
        "guide": {"steps": ["Type the addresses to watch."]},
        "cards": ["uptime"],
        "reread": "5m",
    }
)


async def _public(url: str) -> str | None:
    """A stand-in for ``core.net.public_url_problem``: every address here counts as public."""
    return None


def _keyless_control(db: Database) -> ConnectorControl:
    plan = ConnectPlan("watch", KEYLESS, _Acme(), "unused.example.com", address_check=_public)

    @asynccontextmanager
    async def opener(_: ConnectPlan, __: SecretStr, ___: tuple[str, ...]) -> AsyncIterator[ProbeHttp]:
        raise AssertionError("a service with no key sends no probe")
        yield _Http(403)  # pragma: no cover  # makes this a generator

    return ConnectorControl(
        db, TENANT, PROJECT, project="shop", plans=lambda name: plan if name == "watch" else None,
        opener=opener, limiter=AttemptLimiter(), sealer=None, passkeys=_Hello(),
    )  # fmt: skip


async def _connect_keyless(db: Database) -> ConnectOutcome:
    return await _keyless_control(db).connect("watch", WATCH, SecretStr(""), {"id": "c"}, **ME)


def test_a_service_with_no_key_is_connected_and_audited_with_nothing_sealed(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            outcome = await _connect_keyless(db)
            assert outcome.verdict is ConnectVerdict.DONE
            assert outcome.key is None
            row = await Connections(db.scoped(TENANT, PROJECT)).get("watch")
            assert row is not None
            assert row.status == "live"
            assert row.settings == WATCH
            assert row.last_probe_codes == ("probe.keyless", "probe.addresses_public")
            assert (await Ledger(db, TENANT).verify()).ok
            entries = [e for e in await _entries(db) if e.action == "connections.connect"]
            assert [(e.outcome.value, e.reason_code, e.target_ref) for e in entries] == [
                ("allow", "connections.done", "connector:watch")
            ]
        assert await _count(test_db.admin_url, "sealed_secrets") == 0
        assert await _count(test_db.admin_url, "workspace_connectors") == 1

    run(body())


def test_a_plain_connect_writes_the_connection_and_its_audit_entry_together(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            done = await Connections(db.scoped(TENANT, PROJECT)).connect_plain(
                "watch", settings=WATCH, probe_codes=["probe.keyless"], probed_at=NOW, by="user:chairman",
                at=NOW, audit=Ledger(db, TENANT).chained(_draft()),
            )  # fmt: skip
            assert done == "connected"
            again = await Connections(db.scoped(TENANT, PROJECT)).connect_plain(
                "watch", settings={"addresses": ["https://other.example.com"]}, probe_codes=["probe.keyless"],
                probed_at=NOW + timedelta(hours=1), by="user:chairman", at=NOW + timedelta(hours=1),
                audit=Ledger(db, TENANT).chained(_draft(NOW + timedelta(hours=1))),
            )  # fmt: skip
            assert again == "rotated"  # a working connection got new settings
            row = await Connections(db.scoped(TENANT, PROJECT)).get("watch")
            assert row is not None
            assert row.settings == {"addresses": ["https://other.example.com"]}
            assert (await Ledger(db, TENANT).verify()).ok
            assert len([e for e in await _entries(db) if e.action == "connections.connect"]) == 2
        assert await _count(test_db.admin_url, "sealed_secrets") == 0

    run(body())


def test_if_the_audit_entry_fails_a_plain_connect_keeps_no_connection(test_db: ScratchDb) -> None:
    def broken(_: AuditRow | None) -> AuditRow:
        raise ValueError("the chain step failed")

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            with pytest.raises(ValueError, match="chain step"):
                await Connections(db.scoped(TENANT, PROJECT)).connect_plain(
                    "watch", settings=WATCH, probe_codes=["probe.keyless"], probed_at=NOW,
                    by="user:chairman", at=NOW, audit=broken,
                )  # fmt: skip
            assert [e for e in await _entries(db) if e.action == "connections.connect"] == []
        assert await _count(test_db.admin_url, "workspace_connectors") == 0
        assert await _count(test_db.admin_url, "sealed_secrets") == 0

    run(body())


@pytest.mark.parametrize(("method", "status"), [("disconnect", "disconnected"), ("remove", "removed")])
def test_taking_away_a_service_with_no_key_needs_no_sealed_slot(
    test_db: ScratchDb, method: str, status: str
) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect_keyless(db)
            outcome = await getattr(_keyless_control(db), method)(
                "watch", principal=OWNER, channel=Channel.DASHBOARD, now=NOW
            )
            assert outcome.verdict is ConnectVerdict.DONE
            rows = await Connections(db.scoped(TENANT, PROJECT)).list_for_workspace(include_removed=True)
            assert [(r.connector, r.status) for r in rows] == [("watch", status)]
            assert (await Ledger(db, TENANT).verify()).ok
            actions = [(e.action, e.outcome.value) for e in await _entries(db)]
            assert (f"connections.{method}", "allow") in actions
        assert await _count(test_db.admin_url, "sealed_secrets") == 0

    run(body())


def test_a_disconnected_service_with_no_key_connects_again(test_db: ScratchDb) -> None:
    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            await _connect_keyless(db)
            control = _keyless_control(db)
            await control.disconnect("watch", principal=OWNER, channel=Channel.DASHBOARD, now=NOW)
            again = await control.connect("watch", WATCH, SecretStr(""), {"id": "c"}, **ME)
            assert again.verdict is ConnectVerdict.DONE
            row = await Connections(db.scoped(TENANT, PROJECT)).get("watch")
            assert row is not None
            assert (row.status, row.rotated_at) == ("live", None)
            assert (await Ledger(db, TENANT).verify()).ok

    run(body())


def _draft(at: datetime = NOW) -> AuditDraft:
    return AuditDraft(
        at=at,
        actor="user:chairman",
        action="connections.connect",
        outcome=AuditOutcome.ALLOW,
        reason_code="connections.done",
        correlation_id=uuid4(),
        project_id=PROJECT,
        target_ref="connector:watch",
        details={"verdict": "connections.done", "project": "shop"},
    )
