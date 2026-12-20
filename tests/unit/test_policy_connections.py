"""Connecting a connector from the dashboard, without a database or a network (F21 slice 4).

A stand-in pool records every statement and the connection it ran on, so these
show what reaches the database: a sealed key, its connection and its audit
entry on one connection (one transaction), and nothing stored when a key is
refused. The connector, its probe client, the sealer and Windows Hello are
stand-ins too. The database's own rules are held by
``tests/integration/test_policy_connections.py``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Coroutine, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.access import Channel
from agentzaaheen.core.policy.connections import (
    KEYLESS_SAYS,
    MAX_ATTEMPTS,
    SAVED_ACTION,
    AddressCheck,
    AttemptLimiter,
    ConnectorControl,
    ConnectOutcome,
    ConnectPlan,
    ConnectVerdict,
    connect_purpose,
    key_problem,
    keyless_purpose,
    probe_codes,
    recheck_probe,
    settings_print,
    settings_problem,
)
from agentzaaheen.core.registry.connectors import ConnectSpec
from agentzaaheen.core.sdk import (
    ProbeAnswer,
    ProbeHttp,
    ProbeResult,
    ProbeVerdict,
    SourceError,
    SourceErrorCode,
    WriteRefusal,
    fill_path,
    judge_key,
    judge_read,
    judge_write,
    write_unverified,
)
from agentzaaheen.core.sdk.connect import ConnectSettings, ProbeMethod
from agentzaaheen.core.store import Access, Database, SealedRow, SlotKey
from tests.fixtures.principals import ADMIN, OWNER, VIEWER

TENANT = UUID("00000000-0000-4000-8000-0000000021c1")
WORKSPACE = UUID("00000000-0000-4000-8000-0000000021d1")
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
# Never a real key, and in no shape the log redactor knows: if it leaked anywhere, these tests would see it.
KEY = SecretStr("zk_live_" + "Q7" * 12)
WRONG_KEY = "sk" + "_live_" + "abcdefghijklmnop"  # another vendor's shape, made up, split so no scanner trips
NEW_KEY = SecretStr("zk_live_" + "W3" * 12)
SETTINGS: dict[str, Any] = {"account": "acme-shop"}
SIGNED: dict[str, object] = {"id": "credential-1"}

SPEC_FIELDS: dict[str, Any] = {
    "display_name": "Acme Billing",
    "applies_to": "any",
    "key_format": r"^zk_(live|test)_[A-Za-z0-9]{10,200}$",
    "key_label": "Acme read key",
    "settings": [
        {"name": "account", "label": "Account name", "pattern": r"^[a-z0-9-]{1,40}$"},
        {"name": "site", "label": "Site address", "kind": "url", "required": False},
        {"name": "repos", "label": "Repositories", "kind": "list", "required": False},
    ],
    "guide": {"steps": ["Make a read key."], "deep_link": "https://acme.test/keys"},
    "required_read_permissions": ["Items: read"],
    "read_probe": "GET /v1/items",
    "write_probe": "POST /v1/items",
    "cards": ["revenue"],
    "reread": "1h",
    "expiry": "default:30d",
}
SPEC = ConnectSpec.model_validate(SPEC_FIELDS)
# A vendor that checks content before permissions (like Paddle): no write probe can be tested.
UNVERIFIABLE = ConnectSpec.model_validate(
    {**SPEC_FIELDS, "write_probe": "unavailable", "unverified_reason": "Acme checks content first"}
)
# A write probe on this connection's own account, named by its setting.
PER_ACCOUNT = ConnectSpec.model_validate({**SPEC_FIELDS, "write_probe": "POST /shops/{account}/items"})


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


# ---- a stand-in database ----------------------------------------------------------------------------


class _Borrowed:
    def __init__(self, value: object) -> None:
        self._value = value

    async def __aenter__(self) -> object:
        return self._value

    async def __aexit__(self, *_exc: object) -> None:
        return None


class _Conn:
    def __init__(self, pool: _Pool, number: int) -> None:
        self._pool, self._number = pool, number

    def transaction(self) -> _Borrowed:
        return _Borrowed(None)

    async def _record(self, sql: str, args: tuple[object, ...]) -> object:
        self._pool.calls.append((self._number, sql, args))
        return self._pool.answer(sql, args)

    async def execute(self, sql: str, *args: object) -> object:
        return await self._record(sql, args)

    async def fetchval(self, sql: str, *args: object) -> object:
        return await self._record(sql, args)

    async def fetchrow(self, sql: str, *args: object) -> object:
        return await self._record(sql, args)

    async def fetch(self, sql: str, *args: object) -> object:
        return await self._record(sql, args)


class _Pool:
    """Answers like the database would for one workspace with (or without) one connection."""

    def __init__(self, row: dict[str, object] | None = None) -> None:
        self.calls: list[tuple[int, str, tuple[object, ...]]] = []
        self.row = row
        self._borrowed = 0

    def acquire(self) -> _Borrowed:
        self._borrowed += 1
        return _Borrowed(_Conn(self, self._borrowed))

    def answer(self, sql: str, _args: tuple[object, ...]) -> object:
        if "FROM agentzaaheen.workspace_connectors WHERE" in sql and sql.lstrip().startswith("SELECT"):
            return self.row
        if "INSERT INTO agentzaaheen.workspace_connectors" in sql:
            return self.row is not None and self.row["status"] != "disconnected"  # rotated?
        if "UPDATE agentzaaheen.workspace_connectors SET status" in sql:
            return None if self.row is None else uuid4()
        if "DELETE FROM agentzaaheen.sealed_secrets" in sql:
            return "api_key"
        return None  # the audit chain's head: empty

    def statements(self) -> list[tuple[int, str, tuple[object, ...]]]:
        return [call for call in self.calls if "set_config" not in call[1]]

    def touching(self, table: str) -> list[tuple[int, str, tuple[object, ...]]]:
        return [call for call in self.statements() if f"agentzaaheen.{table}" in call[1]]

    def audits(self) -> list[tuple[object, ...]]:
        return [args for _, sql, args in self.touching("audit_log") if sql.lstrip().startswith("INSERT")]


def _row(status: str = "live", settings: dict[str, object] | None = None) -> dict[str, object]:
    return {
        "id": uuid4(),
        "tenant_id": TENANT,
        "project_id": WORKSPACE,
        "connector": "acme",
        "status": status,
        "settings": dict(SETTINGS) if settings is None else settings,
        "connected_by": "user:chairman",
        "connected_at": NOW - timedelta(days=3),
        "rotated_at": None,
        "status_by": "user:chairman",
        "status_at": NOW - timedelta(days=3),
        "last_probe_at": NOW - timedelta(days=3),
        "last_probe_codes": ["probe.read.passed"],
        "last_read_at": None,
        "last_read_code": None,
        "created_at": NOW - timedelta(days=3),
        "updated_at": NOW - timedelta(days=3),
    }


# ---- stand-in connector, probe client, sealer and passkey ---------------------------------------


class _Http:
    """A probe client that answers each route with a scripted status, and remembers what was sent."""

    def __init__(self, answers: Mapping[str, ProbeAnswer | Exception]) -> None:
        self._answers = answers
        self.sent: list[tuple[str, str]] = []

    async def probe(
        self, method: ProbeMethod, path: str, *, params: Mapping[str, str], body: Mapping[str, object] | None
    ) -> ProbeAnswer:
        self.sent.append((method, path))
        answer = self._answers[method]
        if isinstance(answer, Exception):
            raise answer
        return answer


class _Acme:
    """A connector's connect.py: one GET, one POST with its name left out, refused with 403."""

    source = "acme"
    refusal = WriteRefusal(statuses=frozenset({403}))

    def __init__(self) -> None:
        self.settings_seen: list[ConnectSettings] = []

    async def read_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:
        self.settings_seen.append(settings)
        answer = await http.probe("GET", "/v1/items", params={"limit": "1"}, body=None)
        ends = answer.header("x-key-ends")
        return judge_read(answer.status, key_expires_at=datetime.fromisoformat(ends) if ends else None)

    async def write_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:
        answer = await http.probe("POST", "/v1/items", params={}, body={})
        return judge_write(answer.status, None, self.refusal)

    async def reader(self, *_: object) -> Any:  # not used here
        raise NotImplementedError

    def card(self, _: object) -> Any:  # not used here
        raise NotImplementedError


class _Sealer:
    def __init__(self) -> None:
        self.sealed: list[tuple[SlotKey, datetime | None, Access]] = []

    def seal(
        self, slot: SlotKey, secret: SecretStr, *, expires_at: datetime | None, access: Access
    ) -> SealedRow:
        self.sealed.append((slot, expires_at, access))
        return SealedRow(slot, 1, "test-key", b"w" * 60, b"c" * 40, expires_at, access)


class _Hello:
    def __init__(self, *, good: bool = True) -> None:
        self.good = good
        self.purposes: list[str] = []

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        self.purposes.append(purpose)
        return {"challenge": "x"}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        self.purposes.append(purpose)
        return NOW if self.good else None


class _Setup:
    def __init__(  # each stand-in, named
        self,
        *,
        row: dict[str, object] | None = None,
        read: ProbeAnswer | Exception | None = None,
        write: ProbeAnswer | Exception | None = None,
        hello: _Hello | None = None,
        limiter: AttemptLimiter | None = None,
        project: str = "shop",
        vault: bool = True,
        spec: ConnectSpec = SPEC,
        connector: _Acme | None = None,
        address_check: AddressCheck | None = None,
    ) -> None:
        self.pool = _Pool(row)
        self.http = _Http(
            {
                "GET": read if read is not None else ProbeAnswer(200),
                "POST": write if write is not None else ProbeAnswer(403),
            }
        )
        self.connector = connector or _Acme()
        self.sealer = _Sealer()
        self.hello = hello or _Hello()
        self.opened: list[tuple[str, str]] = []
        self.routes: list[tuple[str, ...]] = []
        plan = ConnectPlan(
            connector="acme",
            spec=spec,
            connectable=self.connector,
            host="api.acme.test",
            key_headers=lambda key: {"Authorization": SecretStr(f"Bearer {key.get_secret_value()}")},
            address_check=address_check,
        )

        @asynccontextmanager
        async def opener(
            given: ConnectPlan, key: SecretStr, routes: tuple[str, ...]
        ) -> AsyncIterator[ProbeHttp]:
            self.opened.append((given.host, _short(key)))
            self.routes.append(routes)
            yield self.http

        self.control = ConnectorControl(
            Database(self.pool),  # type: ignore[arg-type]  # a stand-in pool: no database needed
            TENANT,
            WORKSPACE,
            project=project,
            plans=lambda name: plan if name == "acme" else None,
            opener=opener,
            limiter=limiter or AttemptLimiter(),
            sealer=self.sealer if vault else None,
            passkeys=self.hello,
        )

    def connect(
        self, key: SecretStr = KEY, settings: Mapping[str, Any] | None = None, **kw: Any
    ) -> ConnectOutcome:
        values: dict[str, Any] = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": NOW}
        values.update(kw)
        credential = values.pop("credential", SIGNED)
        given = SETTINGS if settings is None else settings
        return run(self.control.connect("acme", given, key, credential, **values))

    def rotate(self, key: SecretStr = NEW_KEY, **kw: Any) -> ConnectOutcome:
        values: dict[str, Any] = {"principal": OWNER, "channel": Channel.DASHBOARD, "now": NOW}
        values.update(kw)
        credential = values.pop("credential", SIGNED)
        return run(self.control.rotate("acme", key, credential, **values))


def _short(key: SecretStr) -> str:
    return key.get_secret_value()[-4:]


def _kind(sql: str) -> str:
    """What a statement writes (or ``read``)."""
    if "pg_advisory_xact_lock" in sql:
        return "chain lock"
    if not sql.lstrip().startswith(("INSERT", "UPDATE", "DELETE")):
        return "read"
    return next(
        t for t in ("sealed_secrets", "workspace_connectors", "audit_log") if f"agentzaaheen.{t}" in sql
    )


def _nothing_stored(setup: _Setup) -> None:
    assert [_kind(sql) for _, sql, _ in setup.pool.statements() if _kind(sql) != "read"] in (
        [],
        ["chain lock", "audit_log"],  # the refusal's own audit entry, and nothing else
    )
    assert setup.sealer.sealed == []


def _audit_details(args: tuple[object, ...]) -> dict[str, object]:
    details = args[10]
    assert isinstance(details, dict)
    return details


def _lines(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    err = capsys.readouterr().err
    assert KEY.get_secret_value() not in err
    assert NEW_KEY.get_secret_value() not in err
    return [json.loads(line) for line in err.splitlines() if line.startswith("{")]


# ---- the pure checks --------------------------------------------------------------------------------


def test_the_limiter_allows_five_tries_in_ten_minutes_per_tenant() -> None:
    limiter = AttemptLimiter()
    other = uuid4()
    assert [limiter.allow(TENANT, NOW + timedelta(seconds=n)) for n in range(MAX_ATTEMPTS)] == [True] * 5
    assert not limiter.allow(TENANT, NOW + timedelta(minutes=9))
    assert limiter.allow(other, NOW + timedelta(minutes=9))  # another tenant has its own count
    assert limiter.allow(TENANT, NOW + timedelta(minutes=10))  # the first try has left the window


@pytest.mark.parametrize(
    ("raw", "why"),
    [
        ("zk_li", "too short"),
        ("zk_live_ abcdefghijk", "spaces"),
        ("zk_live_abcdéfghijkl", "spaces"),
        (WRONG_KEY, "not a Acme read key"),
        ("zk_live_" + "a" * 600, "not a Acme read key"),
    ],
)
def test_a_key_of_the_wrong_shape_is_refused_without_quoting_it(raw: str, why: str) -> None:
    problem = key_problem(SPEC, SecretStr(raw))
    assert problem is not None
    assert why in problem
    assert raw not in problem


def test_a_key_of_the_right_shape_passes() -> None:
    assert key_problem(SPEC, KEY) is None


@pytest.mark.parametrize(
    ("settings", "verdict"),
    [
        ({}, ConnectVerdict.BAD_SETTINGS),  # the account is required
        ({"account": "Not Allowed!"}, ConnectVerdict.BAD_SETTINGS),
        ({"account": "acme", "token": "x"}, ConnectVerdict.BAD_SETTINGS),  # no such setting
        ({"account": "acme", "site": "http://plain.test"}, ConnectVerdict.BAD_SETTINGS),
        ({"account": "acme", "repos": "one"}, ConnectVerdict.BAD_SETTINGS),  # a list kind needs a list
        ({"account": "acme", "site": ["https://a.test"]}, ConnectVerdict.BAD_SETTINGS),
        ({"account": "acme", "repos": ["r"] * 21}, ConnectVerdict.BAD_SETTINGS),
        ({"account": "acme", "repos": ["ghp_" + "a" * 36]}, ConnectVerdict.SECRET_IN_SETTINGS),
        ({"account": "acme", "site": "https://x.test/?token=abc"}, ConnectVerdict.SECRET_IN_SETTINGS),
        ({"account": "acme", "repos": [KEY.get_secret_value()]}, ConnectVerdict.SECRET_IN_SETTINGS),
    ],
)
def test_settings_are_checked_and_secret_looking_ones_refused(
    settings: dict[str, Any], verdict: ConnectVerdict
) -> None:
    found = settings_problem(SPEC, settings, KEY)
    assert found is not None
    assert found[0] is verdict
    assert KEY.get_secret_value() not in found[1]


def test_good_settings_pass() -> None:
    good = {"account": "acme", "site": "https://acme.test", "repos": ["a/b", "c/d"]}
    assert settings_problem(SPEC, good, KEY) is None


def test_the_passkey_purpose_binds_workspace_connector_settings_and_key() -> None:
    purpose = connect_purpose(WORKSPACE, "acme", SETTINGS, KEY)
    assert purpose.startswith(f"step:conn:{WORKSPACE}:acme:")
    assert KEY.get_secret_value() not in purpose
    _ws, _conn, prints, key = purpose.split(":")[2:]
    assert len(prints) == len(key) == 16
    others = {
        connect_purpose(uuid4(), "acme", SETTINGS, KEY),
        connect_purpose(WORKSPACE, "other", SETTINGS, KEY),
        connect_purpose(WORKSPACE, "acme", {"account": "acme-shop2"}, KEY),
        connect_purpose(WORKSPACE, "acme", SETTINGS, NEW_KEY),
    }
    assert purpose not in others
    assert len(others) == 4
    # The same settings in another order, or as a tuple instead of a list, sign the same change.
    assert settings_print({"b": ["x"], "a": "y"}) == settings_print({"a": "y", "b": ("x",)})


def test_probe_codes_are_short_codes_only() -> None:
    read, write = judge_read(200), judge_write(403, "forbidden", _Acme.refusal)
    assert probe_codes(read, write) == [
        "probe.read.passed",
        "probe.read.http_200",
        "probe.write.refused_as_expected",
        "probe.write.http_403",
    ]


# ---- connect ----------------------------------------------------------------------------------------


def test_a_proven_key_is_sealed_connected_and_audited_in_one_transaction(
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = _Setup()
    outcome = setup.connect()
    assert outcome.verdict is ConnectVerdict.DONE
    assert not outcome.alarm
    assert outcome.key is not None
    assert outcome.key.accepted
    assert setup.http.sent == [("GET", "/v1/items"), ("POST", "/v1/items")]
    assert setup.opened == [("api.acme.test", _short(KEY))]
    assert setup.routes == [("GET /v1/items", "POST /v1/items")]
    assert setup.connector.settings_seen == [{"account": "acme-shop"}]
    # The sealed key, the connection and the audit entry: one connection, in that order.
    writes = [(n, _kind(sql)) for n, sql, _ in setup.pool.statements() if _kind(sql) != "read"]
    assert [kind for _, kind in writes] == [
        "sealed_secrets",
        "workspace_connectors",
        "chain lock",
        "audit_log",
    ]
    assert len({n for n, _ in writes}) == 1
    (slot, ends, access) = setup.sealer.sealed[0]
    assert slot == SlotKey(TENANT, WORKSPACE, "acme", "api_key", "production")
    assert (ends, access) == (NOW + timedelta(days=30), "read_only")  # the manifest's default
    (audit,) = setup.pool.audits()
    assert (audit[4], audit[5], audit[6]) == ("connections.connect", "allow", "connections.done")
    assert _audit_details(audit)["key_reason"] == "connect.accepted"
    (upsert,) = [args for _, sql, args in setup.pool.touching("workspace_connectors") if "INSERT" in sql]
    assert upsert[8] == ["probe.read.passed", "probe.read.http_200", "probe.write.refused_as_expected",
                         "probe.write.http_403"]  # fmt: skip
    assert setup.hello.purposes == [connect_purpose(WORKSPACE, "acme", SETTINGS, KEY)]
    events = [line["event"] for line in _lines(capsys)]
    assert events.count("connector_probe_passed") == 2
    assert "connector_connect_started" in events
    assert "connector_connected" in events


def test_the_key_end_date_comes_from_the_vendor_then_the_person_then_the_default() -> None:
    vendor = NOW + timedelta(days=7)
    setup = _Setup(read=ProbeAnswer(200, headers={"x-key-ends": vendor.isoformat()}))
    setup.connect(expires_at=NOW + timedelta(days=60))
    assert setup.sealer.sealed[0][1] == vendor
    setup = _Setup()
    setup.connect(expires_at=NOW + timedelta(days=60))
    assert setup.sealer.sealed[0][1] == NOW + timedelta(days=60)


@pytest.mark.parametrize(
    ("read", "write", "reason"),
    [
        (ProbeAnswer(401), ProbeAnswer(403), "connect.read_refused"),
        (ProbeAnswer(500), ProbeAnswer(403), "connect.read_failed"),
        (ProbeAnswer(200), ProbeAnswer(400), "connect.key_can_write"),
        (ProbeAnswer(200), ProbeAnswer(404), "connect.write_unexpected"),
        (SourceError(SourceErrorCode.UNAVAILABLE, "down"), ProbeAnswer(403), "connect.read_failed"),
        (ProbeAnswer(200), SourceError(SourceErrorCode.UNAVAILABLE, "down"), "connect.write_unexpected"),
    ],
)
def test_a_key_not_proven_read_only_stores_nothing_and_says_why(
    read: ProbeAnswer | Exception,
    write: ProbeAnswer | Exception,
    reason: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = _Setup(read=read, write=write)
    outcome = setup.connect()
    assert outcome.verdict is ConnectVerdict.KEY_REFUSED
    assert not outcome.alarm
    assert outcome.key is not None
    assert outcome.key.reason.value == reason
    assert "not stored" in outcome.says
    _nothing_stored(setup)
    (audit,) = setup.pool.audits()
    assert (audit[5], audit[6]) == ("deny", "connections.key_refused")
    assert _audit_details(audit)["key_reason"] == reason
    refused = [line for line in _lines(capsys) if line["event"] == "connector_probe_refused"]
    assert [line["reason"] for line in refused] == [reason]


def test_a_write_that_went_through_rings_the_alarm_and_stores_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = _Setup(write=ProbeAnswer(201))
    outcome = setup.connect()
    assert outcome.verdict is ConnectVerdict.WRITE_WENT_THROUGH
    assert outcome.alarm
    assert "delete this key" in outcome.says
    _nothing_stored(setup)
    (audit,) = setup.pool.audits()
    assert _audit_details(audit)["alarm"] is True
    (alarm,) = [line for line in _lines(capsys) if line["event"] == "connector_write_went_through"]
    assert (alarm["level"], alarm["status"]) == ("error", 201)


def test_a_probe_client_that_cannot_be_made_proves_nothing() -> None:
    setup = _Setup()

    @asynccontextmanager
    async def refused(_: ConnectPlan, __: SecretStr, ___: tuple[str, ...]) -> AsyncIterator[ProbeHttp]:
        raise SourceError(SourceErrorCode.REFUSED, "blocked", detail_code="net.blocked")
        yield setup.http  # pragma: no cover

    setup.control._opener = refused  # swap in the failing client
    outcome = setup.connect()
    assert outcome.verdict is ConnectVerdict.KEY_REFUSED
    assert outcome.key is not None
    assert outcome.key.read.code == "net.blocked"
    _nothing_stored(setup)


@pytest.mark.parametrize(
    ("change", "verdict"),
    [
        ({"key": SecretStr(WRONG_KEY)}, ConnectVerdict.BAD_KEY),
        ({"settings": {"account": "acme", "repos": ["ghp_" + "b" * 36]}}, ConnectVerdict.SECRET_IN_SETTINGS),
        ({"settings": {}}, ConnectVerdict.BAD_SETTINGS),
        ({"expires_at": NOW - timedelta(days=1)}, ConnectVerdict.BAD_EXPIRY),
        ({"principal": VIEWER}, ConnectVerdict.NOT_ALLOWED),
        ({"channel": Channel.TELEGRAM}, ConnectVerdict.NOT_ALLOWED),
    ],
)
def test_a_refusal_before_the_probes_sends_nothing_and_stores_nothing(
    change: dict[str, Any], verdict: ConnectVerdict, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = _Setup()
    outcome = setup.connect(**change)
    assert outcome.verdict is verdict
    assert setup.http.sent == []
    assert setup.opened == []
    _nothing_stored(setup)
    (audit,) = setup.pool.audits()
    assert (audit[5], audit[6]) == ("deny", verdict.value)
    _lines(capsys)


def test_an_unknown_connector_or_one_not_offered_to_this_project_is_refused() -> None:
    setup = _Setup()
    outcome = run(setup.control.connect("nope", SETTINGS, KEY, SIGNED, principal=OWNER,
                                        channel=Channel.DASHBOARD, now=NOW))  # fmt: skip
    assert outcome.verdict is ConnectVerdict.UNKNOWN_CONNECTOR
    only_shop = SPEC.model_copy(update={"applies_to": ("other-project",)})
    setup = _Setup()
    plan = ConnectPlan("acme", only_shop, setup.connector, "api.acme.test", lambda key: {"K": key})
    setup.control._plans = lambda _: plan  # a plan for another project only
    assert setup.connect().verdict is ConnectVerdict.NOT_FOR_PROJECT
    assert setup.http.sent == []


def test_without_a_signature_it_asks_for_windows_hello_and_counts_no_try() -> None:
    limiter = AttemptLimiter(limit=1)
    setup = _Setup(limiter=limiter)
    assert setup.connect(credential=None).verdict is ConnectVerdict.NEEDS_PASSKEY
    assert setup.pool.audits() == []
    assert setup.connect().verdict is ConnectVerdict.DONE  # the one try was still there


def test_a_signature_that_does_not_hold_stores_nothing() -> None:
    setup = _Setup(hello=_Hello(good=False))
    outcome = setup.connect()
    assert outcome.verdict is ConnectVerdict.PASSKEY_FAILED
    assert setup.http.sent == []
    _nothing_stored(setup)


def test_the_sixth_try_in_ten_minutes_is_refused_before_anything_else() -> None:
    limiter = AttemptLimiter()
    for _ in range(MAX_ATTEMPTS):
        _Setup(limiter=limiter).connect(key=SecretStr("bad"))
    setup = _Setup(limiter=limiter)
    outcome = setup.connect()
    assert outcome.verdict is ConnectVerdict.RATE_LIMITED
    assert "Wait a few minutes" in outcome.says
    assert setup.hello.purposes == []
    assert setup.http.sent == []


def test_no_vault_means_no_connect() -> None:
    setup = _Setup(vault=False)
    assert setup.connect().verdict is ConnectVerdict.NO_VAULT
    assert setup.http.sent == []
    with pytest.raises(PasskeyError) as caught:
        run(setup.control.connect_options("acme", SETTINGS, KEY))
    assert caught.value.code == ConnectVerdict.NO_VAULT.value


def test_the_last_step_never_seals_without_the_vault_even_if_reached() -> None:
    # The vault is checked before the probes; this guard is the last line, and it fails closed
    # (an explicit check, not an assert that optimised Python would strip).
    setup = _Setup(vault=False)
    plan = setup.control._plans("acme")  # the defensive step, reached directly
    assert plan is not None
    proven = judge_key(judge_read(200), judge_write(403, "forbidden", _Acme.refusal))
    assert proven.accepted
    with pytest.raises(RuntimeError, match="no key is sealed"):
        run(
            setup.control._store(
                "connect", plan, SETTINGS, KEY, proven, actor="user:chairman", now=NOW, expires_at=None
            )
        )
    assert setup.sealer.sealed == []


def test_options_sign_exactly_this_connect_and_refuse_a_bad_key() -> None:
    setup = _Setup()
    assert run(setup.control.connect_options("acme", SETTINGS, KEY)) == {"challenge": "x"}
    assert setup.hello.purposes == [connect_purpose(WORKSPACE, "acme", SETTINGS, KEY)]
    with pytest.raises(PasskeyError) as caught:
        run(setup.control.connect_options("acme", SETTINGS, SecretStr(WRONG_KEY)))
    assert caught.value.code == ConnectVerdict.BAD_KEY.value
    assert "sk_live" not in str(caught.value)


def test_a_connected_connector_is_not_connected_twice() -> None:
    setup = _Setup(row=_row("live"))
    assert setup.connect().verdict is ConnectVerdict.ALREADY_CONNECTED
    _nothing_stored(setup)


def test_a_disconnected_connector_connects_again() -> None:
    setup = _Setup(row=_row("disconnected"))
    assert setup.connect().verdict is ConnectVerdict.DONE
    assert len(setup.sealer.sealed) == 1


# ---- a new key --------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["live", "failing", "refused_now_writes"])
def test_a_new_key_replaces_the_old_in_one_transaction_with_the_settings_kept(
    status: str, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = _Setup(row=_row(status))
    outcome = setup.rotate()
    assert outcome.verdict is ConnectVerdict.DONE
    assert setup.opened == [("api.acme.test", _short(NEW_KEY))]
    writes = {n for n, sql, _ in setup.pool.statements() if "sealed_secrets" in sql or "INSERT" in sql}
    assert len(writes) == 1  # the new ciphertext and the connection's update land together
    (audit,) = setup.pool.audits()
    assert audit[4] == "connections.rotate"
    assert setup.hello.purposes == [connect_purpose(WORKSPACE, "acme", SETTINGS, NEW_KEY)]
    assert "connector_rotated" in [line["event"] for line in _lines(capsys)]


def test_a_refused_new_key_leaves_the_old_one_serving() -> None:
    setup = _Setup(row=_row("live"), write=ProbeAnswer(422))
    outcome = setup.rotate()
    assert outcome.verdict is ConnectVerdict.KEY_REFUSED
    _nothing_stored(setup)  # the old key's slot and the connection were not touched


@pytest.mark.parametrize("row", [None, _row("disconnected")])
def test_a_new_key_needs_a_connection(row: dict[str, object] | None) -> None:
    setup = _Setup(row=row)
    assert setup.rotate().verdict is ConnectVerdict.NOT_CONNECTED
    _nothing_stored(setup)


def test_a_new_key_may_bring_new_settings_which_are_signed_too() -> None:
    setup = _Setup(row=_row("live"))
    changed = {"account": "acme-two"}
    outcome = setup.rotate(settings=changed)
    assert outcome.verdict is ConnectVerdict.DONE
    assert setup.hello.purposes == [connect_purpose(WORKSPACE, "acme", changed, NEW_KEY)]


# ---- disconnect and remove --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "status", "action", "event"),
    [
        ("disconnect", "disconnected", "connections.disconnect", "connector_disconnected"),
        ("remove", "removed", "connections.remove", "connector_removed"),
    ],
)
def test_taking_away_needs_no_passkey_and_deletes_the_key_with_the_status(
    method: str, status: str, action: str, event: str, capsys: pytest.CaptureFixture[str]
) -> None:
    setup = _Setup(row=_row("live"))
    call: Callable[..., Coroutine[Any, Any, ConnectOutcome]] = getattr(setup.control, method)
    outcome = run(call("acme", principal=OWNER, channel=Channel.TELEGRAM, now=NOW))
    assert outcome.verdict is ConnectVerdict.DONE
    assert setup.hello.purposes == []
    statements = setup.pool.statements()
    assert len({n for n, _, _ in statements}) == 1  # one transaction
    (update,) = [args for _, sql, args in statements if "SET status" in sql]
    assert update[3] == status
    (delete,) = [args for _, sql, args in statements if "DELETE FROM agentzaaheen.sealed_secrets" in sql]
    assert delete == (TENANT, WORKSPACE, "acme", "api_key", "production")
    (audit,) = setup.pool.audits()
    assert (audit[4], audit[5]) == (action, "allow")
    assert event in [line["event"] for line in _lines(capsys)]


def test_taking_away_what_is_not_there_changes_nothing() -> None:
    setup = _Setup(row=None)
    outcome = run(setup.control.disconnect("acme", principal=OWNER, channel=Channel.DASHBOARD, now=NOW))
    assert outcome.verdict is ConnectVerdict.NOT_CONNECTED
    assert setup.pool.touching("sealed_secrets") == []
    (audit,) = setup.pool.audits()
    assert audit[5] == "deny"
    bad = run(setup.control.remove("Not An Id", principal=OWNER, channel=Channel.DASHBOARD, now=NOW))
    assert bad.verdict is ConnectVerdict.NOT_CONNECTED


def test_a_viewer_cannot_take_away() -> None:
    setup = _Setup(row=_row("live"))
    outcome = run(setup.control.remove("acme", principal=VIEWER, channel=Channel.DASHBOARD, now=NOW))
    assert outcome.verdict is ConnectVerdict.NOT_ALLOWED
    assert setup.pool.touching("sealed_secrets") == []


# ---- the key goes nowhere -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "setup_kw",
    [
        {},
        {"write": ProbeAnswer(201)},
        {"read": ProbeAnswer(401)},
        {"read": SourceError(SourceErrorCode.AUTH, "no")},
    ],
)
def test_the_key_is_in_no_statement_audit_entry_outcome_or_log_line(
    setup_kw: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    setup = _Setup(**setup_kw)
    outcome = setup.connect()
    raw = KEY.get_secret_value()
    assert raw not in repr(setup.pool.calls)
    assert raw not in repr(outcome)
    assert raw not in outcome.says
    _lines(capsys)  # checks the log lines


# ---- a write probe on the connection's own account (a setting in the route) ----------------------


class _Shop(_Acme):
    """A connector whose write probe is on the connection's own account."""

    async def write_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:
        answer = await http.probe("POST", fill_path("/shops/{account}/items", settings), params={}, body={})
        return judge_write(answer.status, None, self.refusal)


def test_a_route_with_a_setting_is_filled_from_this_connections_checked_settings() -> None:
    setup = _Setup(spec=PER_ACCOUNT, connector=_Shop())
    outcome = setup.connect()
    assert outcome.verdict is ConnectVerdict.DONE
    assert setup.routes == [("GET /v1/items", "POST /shops/acme-shop/items")]
    assert setup.http.sent == [("GET", "/v1/items"), ("POST", "/shops/acme-shop/items")]


def test_a_setting_that_fails_its_pattern_never_reaches_a_route() -> None:
    setup = _Setup(spec=PER_ACCOUNT, connector=_Shop())
    outcome = setup.connect(settings={"account": "../admin"})
    assert outcome.verdict is ConnectVerdict.BAD_SETTINGS
    assert setup.routes == []
    assert setup.http.sent == []


# ---- a vendor that allows no write probe ----------------------------------------------------------


def test_without_the_owners_word_nothing_is_sent_or_stored(capsys: pytest.CaptureFixture[str]) -> None:
    setup = _Setup(spec=UNVERIFIABLE)
    outcome = setup.connect()
    assert outcome.verdict is ConnectVerdict.NEEDS_ATTESTATION
    assert "Acme checks content first" in outcome.says
    assert setup.http.sent == []
    assert setup.hello.purposes == []
    _nothing_stored(setup)
    _lines(capsys)
    with pytest.raises(PasskeyError, match="needs_attestation"):
        run(setup.control.connect_options("acme", SETTINGS, KEY))


def test_with_the_owners_word_the_read_runs_and_the_write_is_never_sent(
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = _Setup(spec=UNVERIFIABLE)
    outcome = setup.connect(attested=True)
    assert outcome.verdict is ConnectVerdict.DONE
    assert outcome.key is not None
    assert outcome.key.write_unverified
    assert "not verified" in outcome.says
    assert setup.http.sent == [("GET", "/v1/items")]
    assert setup.routes == [("GET /v1/items",)]  # the client cannot even send a write
    assert setup.hello.purposes == [connect_purpose(WORKSPACE, "acme", SETTINGS, KEY, attested=True)]
    assert setup.hello.purposes[0].endswith(":attested")
    (upsert,) = [args for _, sql, args in setup.pool.touching("workspace_connectors") if "INSERT" in sql]
    assert upsert[8] == ["probe.read.passed", "probe.read.http_200", "probe.write_unverified"]
    (audit,) = setup.pool.audits()
    details = _audit_details(audit)
    assert (details["key_reason"], details["write_unverified"]) == ("connect.accepted_write_unverified", True)
    events = [line["event"] for line in _lines(capsys)]
    assert "connector_write_unverified" in events
    assert "connector_connected" in events


def test_the_owners_word_never_rescues_a_key_that_cannot_read() -> None:
    setup = _Setup(spec=UNVERIFIABLE, read=ProbeAnswer(401))
    outcome = setup.connect(attested=True)
    assert outcome.verdict is ConnectVerdict.KEY_REFUSED
    _nothing_stored(setup)


def test_a_tested_write_is_still_tested_when_the_owner_attests() -> None:
    setup = _Setup(write=ProbeAnswer(400))
    outcome = setup.connect(attested=True)
    assert outcome.verdict is ConnectVerdict.KEY_REFUSED
    assert setup.http.sent == [("GET", "/v1/items"), ("POST", "/v1/items")]
    _nothing_stored(setup)


def test_the_codes_of_an_unverified_write() -> None:
    assert probe_codes(judge_read(200), write_unverified()) == [
        "probe.read.passed",
        "probe.read.http_200",
        "probe.write_unverified",
    ]


# ---- the daily re-check ---------------------------------------------------------------------------


def _plan(spec: ConnectSpec, connector: _Acme | None = None) -> ConnectPlan:
    return ConnectPlan(
        connector="acme",
        spec=spec,
        connectable=connector or _Acme(),
        host="api.acme.test",
        key_headers=lambda key: {"Authorization": key},
    )


def _opener(http: _Http, routes_seen: list[tuple[str, ...]]) -> Callable[..., Any]:
    @asynccontextmanager
    async def opener(_: ConnectPlan, __: SecretStr, routes: tuple[str, ...]) -> AsyncIterator[ProbeHttp]:
        routes_seen.append(routes)
        yield http

    return opener


def test_the_daily_recheck_runs_the_write_probe_again() -> None:
    http, seen = _Http({"GET": ProbeAnswer(200), "POST": ProbeAnswer(403)}), list[tuple[str, ...]]()
    result = run(recheck_probe(_plan(SPEC), SETTINGS, KEY, _opener(http, seen)))
    assert result.verdict is ProbeVerdict.REFUSED_AS_EXPECTED
    assert http.sent == [("POST", "/v1/items")]
    assert seen == [("GET /v1/items", "POST /v1/items")]


def test_the_daily_recheck_reads_when_no_write_probe_is_possible() -> None:
    http, seen = _Http({"GET": ProbeAnswer(200), "POST": ProbeAnswer(400)}), list[tuple[str, ...]]()
    result = run(recheck_probe(_plan(UNVERIFIABLE), SETTINGS, KEY, _opener(http, seen)))
    assert (result.probe.value, result.verdict) == ("read", ProbeVerdict.PASSED)
    assert http.sent == [("GET", "/v1/items")]
    assert seen == [("GET /v1/items",)]


def test_a_recheck_with_settings_that_no_longer_fit_proves_nothing() -> None:
    http, seen = _Http({"GET": ProbeAnswer(200), "POST": ProbeAnswer(403)}), list[tuple[str, ...]]()
    result = run(recheck_probe(_plan(PER_ACCOUNT, _Shop()), {"account": "A/B"}, KEY, _opener(http, seen)))
    assert (result.verdict, result.code) == (ProbeVerdict.UNEXPECTED, "connect.bad_route")
    assert http.sent == []


# ---- a service with no key (uptime) ---------------------------------------------------------------------

NO_KEY = SecretStr("")
WATCH: dict[str, Any] = {"addresses": ["https://shop.example.com", "https://shop.example.com/sign-in"]}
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


class _Addresses:
    """A stand-in for ``core.net.public_url_problem``: names under ``.example.com`` are public."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def __call__(self, url: str) -> str | None:
        self.asked.append(url)
        host = urlsplit(url).hostname or ""
        return None if host.endswith(".example.com") else "points inside a private network"


def _connections_written(setup: _Setup) -> list[str]:
    return [sql for _, sql, _ in setup.pool.statements() if _kind(sql) == "workspace_connectors"]


def _keyless(**kw: Any) -> tuple[_Setup, _Addresses]:
    addresses = _Addresses()
    return _Setup(spec=KEYLESS, address_check=addresses, **kw), addresses


def test_a_service_with_no_key_connects_with_its_settings_alone_in_one_transaction(
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup, addresses = _keyless(vault=False)  # no vault needed: there is nothing to seal
    outcome = setup.connect(NO_KEY, WATCH)
    assert (outcome.verdict, outcome.says, outcome.key, outcome.alarm) == (
        ConnectVerdict.DONE,
        KEYLESS_SAYS,
        None,
        False,
    )
    assert setup.opened == []  # no probe client, no probe
    assert setup.http.sent == []
    assert setup.sealer.sealed == []
    assert addresses.asked == WATCH["addresses"]
    # Windows Hello signed these settings, marked as having no key.
    assert setup.hello.purposes == [keyless_purpose(WORKSPACE, "acme", WATCH)]
    assert setup.hello.purposes[0].endswith(":keyless")
    writes = [(n, _kind(sql)) for n, sql, _ in setup.pool.statements() if _kind(sql) != "read"]
    assert [kind for _, kind in writes] == ["workspace_connectors", "chain lock", "audit_log"]
    assert len({n for n, _ in writes}) == 1
    (upsert,) = [args for _, sql, args in setup.pool.touching("workspace_connectors") if "INSERT" in sql]
    assert upsert[8] == ["probe.keyless", "probe.addresses_public"]
    (audit,) = setup.pool.audits()
    assert (audit[4], audit[5], audit[6]) == ("connections.connect", "allow", "connections.done")
    events = [line["event"] for line in _lines(capsys)]
    assert "connector_connected_keyless" in events
    assert "connector_connect_started" not in events


def test_the_keyless_purpose_binds_the_settings_and_never_a_key() -> None:
    purpose = keyless_purpose(WORKSPACE, "acme", WATCH)
    other = keyless_purpose(WORKSPACE, "acme", {"addresses": ["https://other.example.com"]})
    assert purpose != other
    assert purpose != connect_purpose(WORKSPACE, "acme", WATCH, NO_KEY)


def test_options_for_a_service_with_no_key_sign_its_settings() -> None:
    setup, _ = _keyless(vault=False)
    options = run(setup.control.connect_options("acme", WATCH, NO_KEY))
    assert options == {"challenge": "x"}
    assert setup.hello.purposes == [keyless_purpose(WORKSPACE, "acme", WATCH)]


def test_a_service_with_no_key_still_needs_windows_hello() -> None:
    setup, _ = _keyless()
    asked = setup.connect(NO_KEY, WATCH, credential=None)
    assert asked.verdict is ConnectVerdict.NEEDS_PASSKEY
    failed, _ = _keyless(hello=_Hello(good=False))
    assert failed.connect(NO_KEY, WATCH).verdict is ConnectVerdict.PASSKEY_FAILED
    assert _connections_written(failed) == []


def test_a_key_given_to_a_service_with_no_key_is_refused() -> None:
    setup, _ = _keyless()
    outcome = setup.connect(KEY, WATCH)
    assert outcome.verdict is ConnectVerdict.BAD_KEY
    assert "needs no key" in outcome.says
    assert KEY.get_secret_value() not in outcome.says
    assert setup.hello.purposes == []


@pytest.mark.parametrize(
    ("addresses", "why"),
    [
        (["http://shop.example.com"], "not in the expected form"),  # plain http: the pattern refuses it
        (["https://10.0.0.1"], "points inside a private network"),  # an IP number: the address check
        (["https://router.lan"], "points inside a private network"),
        (["https://shop.example.com", "https://intranet.internal"], "points inside a private network"),
        ([], "Addresses to watch is needed"),
    ],
)
def test_an_address_that_is_not_public_https_is_refused_before_windows_hello(
    addresses: list[str], why: str
) -> None:
    setup, _ = _keyless()
    outcome = setup.connect(NO_KEY, {"addresses": addresses})
    assert outcome.verdict is ConnectVerdict.BAD_SETTINGS
    assert why in outcome.says
    assert setup.hello.purposes == []
    assert _connections_written(setup) == []


def test_addresses_that_cannot_be_checked_are_never_watched() -> None:
    setup = _Setup(spec=KEYLESS)  # a plan with public settings but no address check
    outcome = setup.connect(NO_KEY, WATCH)
    assert outcome.verdict is ConnectVerdict.BAD_SETTINGS
    assert "cannot be checked here" in outcome.says


def test_a_service_with_no_key_has_no_new_key() -> None:
    setup, _ = _keyless(row=_row("live", settings=dict(WATCH)))
    outcome = setup.rotate(NO_KEY)
    assert outcome.verdict is ConnectVerdict.NO_KEY_TO_REPLACE
    assert "no key to replace" in outcome.says
    assert setup.hello.purposes == []


def test_a_service_with_no_key_disconnects_without_windows_hello() -> None:
    setup, _ = _keyless(row=_row("live", settings=dict(WATCH)))
    outcome = run(setup.control.disconnect("acme", principal=OWNER, channel=Channel.DASHBOARD, now=NOW))
    assert outcome.verdict is ConnectVerdict.DONE
    assert setup.hello.purposes == []


# ---- several write probes: every one must be refused ----------------------------------------------------

ROUTES = ("/v1/items", "/v1/refunds", "/v1/payouts")
MULTI = ConnectSpec.model_validate(
    {
        **{k: v for k, v in SPEC_FIELDS.items() if k != "write_probe"},
        "write_probes": [f"POST {r}" for r in ROUTES],
    }
)


class _RouteHttp(_Http):
    """Answers each write route on its own (403 unless named), the read with 200."""

    def __init__(self, writable: Mapping[str, ProbeAnswer]) -> None:
        super().__init__({"GET": ProbeAnswer(200), "POST": ProbeAnswer(403)})
        self._writable = writable

    async def probe(
        self, method: ProbeMethod, path: str, *, params: Mapping[str, str], body: Mapping[str, object] | None
    ) -> ProbeAnswer:
        answer = await super().probe(method, path, params=params, body=body)
        return self._writable.get(path, answer) if method == "POST" else answer


class _Every(_Acme):
    """A connector that tries each write route in turn and stops at the first not refused (Stripe's way)."""

    async def write_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:
        result = write_unverified()
        for route in ROUTES:
            answer = await http.probe("POST", route, params={}, body={})
            result = judge_write(answer.status, None, self.refusal)
            if result.verdict is not ProbeVerdict.REFUSED_AS_EXPECTED:
                return result
        return result


class _Lazy(_Acme):
    """A broken connector: it says "refused" after trying the first route only."""

    async def write_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:
        answer = await http.probe("POST", ROUTES[0], params={}, body={})
        return judge_write(answer.status, None, self.refusal)


class _Liar(_Acme):
    """A broken connector: it sends every route but says "refused" whatever the answers."""

    async def write_probe(self, http: ProbeHttp, settings: ConnectSettings) -> ProbeResult:
        for route in ROUTES:
            await http.probe("POST", route, params={}, body={})
        return judge_write(403, None, self.refusal)


def _recheck(
    connector: _Acme, writable: Mapping[str, ProbeAnswer]
) -> tuple[ProbeResult, _RouteHttp, list[Any]]:
    http, seen = _RouteHttp(writable), list[tuple[str, ...]]()
    return run(recheck_probe(_plan(MULTI, connector), SETTINGS, KEY, _opener(http, seen))), http, seen


def test_a_key_refused_on_every_write_route_is_accepted() -> None:
    setup = _Setup(spec=MULTI, connector=_Every())
    setup.http = _RouteHttp({})
    outcome = run(
        setup.control.connect(
            "acme", SETTINGS, KEY, SIGNED, principal=OWNER, channel=Channel.DASHBOARD, now=NOW
        )
    )
    assert outcome.verdict is ConnectVerdict.DONE
    assert setup.routes == [
        ("GET /v1/items", *(f"POST {r}" for r in ROUTES))
    ]  # the client may send all of them


def test_a_key_refused_on_all_but_one_write_route_is_refused() -> None:
    setup = _Setup(spec=MULTI, connector=_Every())
    setup.http = _RouteHttp({"/v1/refunds": ProbeAnswer(400)})
    outcome = run(
        setup.control.connect(
            "acme", SETTINGS, KEY, SIGNED, principal=OWNER, channel=Channel.DASHBOARD, now=NOW
        )
    )
    assert outcome.verdict is ConnectVerdict.KEY_REFUSED
    assert outcome.key is not None
    assert (outcome.key.reason.value, outcome.key.write.status) == ("connect.key_can_write", 400)
    assert ("POST", "/v1/payouts") not in setup.http.sent  # it stopped at the first that was not refused
    assert setup.sealer.sealed == []


def test_the_daily_recheck_runs_every_write_route_and_catches_one_turning_writable() -> None:
    fine, http, seen = _recheck(_Every(), {})
    assert fine.verdict is ProbeVerdict.REFUSED_AS_EXPECTED
    assert [path for method, path in http.sent if method == "POST"] == list(ROUTES)
    assert seen == [("GET /v1/items", *(f"POST {r}" for r in ROUTES))]
    later, _, _ = _recheck(_Every(), {"/v1/payouts": ProbeAnswer(201)})
    assert (later.verdict, later.status) == (ProbeVerdict.KEY_CAN_WRITE, 201)


def test_the_core_does_not_take_a_connectors_word_for_every_route() -> None:
    lazy, _, _ = _recheck(_Lazy(), {})
    assert (lazy.verdict, lazy.code) == (ProbeVerdict.UNEXPECTED, "connect.write_probes_incomplete")
    liar, _, _ = _recheck(_Liar(), {"/v1/refunds": ProbeAnswer(422)})
    assert (liar.verdict, liar.status) == (ProbeVerdict.KEY_CAN_WRITE, 422)
    odd, _, _ = _recheck(_Liar(), {"/v1/payouts": ProbeAnswer(404)})
    assert (odd.verdict, odd.status) == (ProbeVerdict.UNEXPECTED, 404)


def test_a_single_write_probe_works_as_before() -> None:
    result, http, seen = _recheck_single()
    assert result.verdict is ProbeVerdict.REFUSED_AS_EXPECTED
    assert seen == [("GET /v1/items", "POST /v1/items")]
    assert http.sent == [("POST", "/v1/items")]


def _recheck_single() -> tuple[ProbeResult, _Http, list[tuple[str, ...]]]:
    http, seen = _Http({"GET": ProbeAnswer(200), "POST": ProbeAnswer(403)}), list[tuple[str, ...]]()
    return run(recheck_probe(_plan(SPEC), SETTINGS, KEY, _opener(http, seen))), http, seen


# ---- probes plus the owner's word (attest: required) ----------------------------------------------------

PROBED_AND_ATTESTED = MULTI.model_copy(update={"attest": "required"})


def _attesting(**kw: Any) -> _Setup:
    setup = _Setup(spec=PROBED_AND_ATTESTED, connector=_Every())
    setup.http = _RouteHttp(kw.pop("writable", {}))
    return setup


def test_without_the_owners_word_nothing_is_sent_even_where_writes_can_be_probed() -> None:
    setup = _attesting()
    outcome = setup.connect()
    assert outcome.verdict is ConnectVerdict.NEEDS_ATTESTATION
    assert setup.http.sent == []
    assert setup.hello.purposes == []


def test_every_probe_refused_and_the_owners_word_connects_and_both_are_audited() -> None:
    setup = _attesting()
    outcome = setup.connect(attested=True)
    assert outcome.verdict is ConnectVerdict.DONE
    assert outcome.key is not None
    assert outcome.key.reason.value == "connect.accepted_proven_and_attested"
    assert [path for method, path in setup.http.sent if method == "POST"] == list(ROUTES)
    assert setup.hello.purposes[0].endswith(":attested")
    (audit,) = setup.pool.audits()
    details = _audit_details(audit)
    assert (details["key_reason"], details["write_attested_for_rest"], details["write_unverified"]) == (
        "connect.accepted_proven_and_attested",
        True,
        False,
    )


def test_the_owners_word_never_rescues_a_probe_that_was_not_refused() -> None:
    setup = _attesting(writable={"/v1/payouts": ProbeAnswer(400)})
    outcome = setup.connect(attested=True)
    assert outcome.verdict is ConnectVerdict.KEY_REFUSED
    assert outcome.key is not None
    assert outcome.key.reason.value == "connect.key_can_write"
    assert setup.sealer.sealed == []


# ---- the key already saved on this server ------------------------------------------------------------


def test_the_saved_key_purpose_ends_saved_and_fits_no_pasted_connect() -> None:
    pasted = connect_purpose(WORKSPACE, "acme", SETTINGS, KEY)
    saved = connect_purpose(WORKSPACE, "acme", SETTINGS, KEY, saved=True)
    assert saved == f"{pasted}:saved"
    assert (
        connect_purpose(WORKSPACE, "acme", SETTINGS, KEY, attested=True, saved=True)
        == f"{pasted}:attested:saved"
    )
    assert KEY.get_secret_value() not in saved


def test_the_owner_connects_with_the_saved_key_through_the_same_proof(
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = _Setup()
    assert run(setup.control.connect_options("acme", SETTINGS, KEY, saved=True)) == {"challenge": "x"}
    outcome = setup.connect(saved=True)
    assert outcome.verdict is ConnectVerdict.DONE
    assert setup.http.sent == [("GET", "/v1/items"), ("POST", "/v1/items")]  # both probes, as a paste
    saved = connect_purpose(WORKSPACE, "acme", SETTINGS, KEY, saved=True)
    assert setup.hello.purposes == [saved, saved]
    assert len(setup.sealer.sealed) == 1
    (audit,) = setup.pool.audits()
    assert (audit[4], audit[5], audit[6]) == (SAVED_ACTION, "allow", "connections.done")
    events = [line["event"] for line in _lines(capsys)]
    assert "connector_saved_key_used" in events
    assert "connector_connected" in events


def test_an_admin_may_paste_a_key_but_never_use_the_saved_one() -> None:
    setup = _Setup()
    outcome = setup.connect(saved=True, principal=ADMIN)
    assert outcome.verdict is ConnectVerdict.NOT_ALLOWED
    assert setup.hello.purposes == []
    assert setup.http.sent == []
    _nothing_stored(setup)
    (audit,) = setup.pool.audits()
    assert (audit[4], audit[6]) == (SAVED_ACTION, "connections.not_allowed")
    assert _Setup().connect(principal=ADMIN).verdict is ConnectVerdict.DONE


def test_a_saved_key_that_is_not_read_only_is_refused_like_a_pasted_one() -> None:
    setup = _Setup(write=ProbeAnswer(400))
    outcome = setup.connect(saved=True)
    assert outcome.verdict is ConnectVerdict.KEY_REFUSED
    assert setup.sealer.sealed == []
    (audit,) = setup.pool.audits()
    assert (audit[4], audit[6]) == (SAVED_ACTION, "connections.key_refused")
