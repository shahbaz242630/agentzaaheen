"""Importing the keys we kept outside the vault, without a database or a network (F21 slice 7).

The policy's :meth:`ConnectorControl.import_key` runs a connect's every check
(shape, settings, both probes, the owner's word) for an actor already allowed;
:class:`KeyImport` lets the owner sign a whole list with one Windows Hello touch
(on the laptop) or the server's one-time tool run without one, audited as
``system:server-import``. The banner's routes answer each key's result in plain
words. A key never reaches an answer, an audit entry or a log line.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.connection_import import ImportOffer
from agentzaaheen.core.api.connections import ConnectionsDesk
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import (
    ConnectOutcome,
    ConnectVerdict,
    ImportItem,
    ImportLine,
    KeyImport,
    Principal,
    import_purpose,
)
from agentzaaheen.core.policy.connections import IMPORT_ACTION, SERVER_IMPORT, connect_purpose
from agentzaaheen.core.sdk import KeyReason, KeyVerdict, ProbeAnswer, judge_key, judge_read, write_unverified
from agentzaaheen.core.store import ConnectionRow, StoreError, StoreErrorCode, WorkspaceRow
from tests.fixtures.principals import MEMBER, OWNER, as_owner
from tests.unit.test_api_connections import OURS
from tests.unit.test_policy_connections import (
    KEY,
    NEW_KEY,
    NOW,
    SETTINGS,
    SIGNED,
    SPEC,
    UNVERIFIABLE,
    WORKSPACE,
    WRONG_KEY,
    _Hello,
    _lines,
    _row,
    _Setup,
    run,
)

SHOP = WorkspaceRow(workspace_id=WORKSPACE, slug="shop", name="Shop")


def _item(key: SecretStr = KEY, **changes: Any) -> ImportItem:
    item = ImportItem(
        workspace=SHOP, connector="acme", settings=dict(SETTINGS), source="ACME_KEY_TEST", key=key
    )
    return dataclasses.replace(item, **changes)


def _actors_and_actions(setup: _Setup) -> list[tuple[object, ...]]:
    return [
        tuple(a for a in args if isinstance(a, str) and a in {SERVER_IMPORT, OWNER.actor, IMPORT_ACTION})
        for args in setup.pool.audits()
    ]


# ---- the policy: import_key ------------------------------------------------------------------------


def test_an_imported_key_is_proven_then_sealed_with_its_connection_and_audited_as_an_import() -> None:
    setup = _Setup()
    outcome = run(setup.control.import_key("acme", SETTINGS, KEY, actor=SERVER_IMPORT, now=NOW))
    assert outcome.verdict is ConnectVerdict.DONE
    assert setup.http.sent == [("GET", "/v1/items"), ("POST", "/v1/items")]
    assert len(setup.sealer.sealed) == 1
    assert setup.hello.purposes == []  # no Windows Hello: the import was allowed before
    assert _actors_and_actions(setup) == [(SERVER_IMPORT, IMPORT_ACTION)]


def test_a_key_that_can_write_is_not_imported_and_nothing_is_stored() -> None:
    setup = _Setup(write=ProbeAnswer(400))
    outcome = run(setup.control.import_key("acme", SETTINGS, KEY, actor=OWNER.actor, now=NOW))
    assert outcome.verdict is ConnectVerdict.KEY_REFUSED
    assert outcome.key is not None
    assert setup.sealer.sealed == []
    assert _actors_and_actions(setup) == [(OWNER.actor, IMPORT_ACTION)]


@pytest.mark.parametrize(
    ("row", "key", "verdict"),
    [
        (_row("live"), KEY, ConnectVerdict.ALREADY_CONNECTED),
        (None, SecretStr(WRONG_KEY), ConnectVerdict.BAD_KEY),
    ],
)
def test_an_import_refused_before_the_probes_sends_nothing(
    row: dict[str, object] | None, key: SecretStr, verdict: ConnectVerdict
) -> None:
    setup = _Setup(row=row)
    outcome = run(setup.control.import_key("acme", SETTINGS, key, actor=SERVER_IMPORT, now=NOW))
    assert outcome.verdict is verdict
    assert setup.http.sent == []
    assert setup.sealer.sealed == []


def test_without_the_vault_an_import_is_refused() -> None:
    setup = _Setup(vault=False)
    outcome = run(setup.control.import_key("acme", SETTINGS, KEY, actor=SERVER_IMPORT, now=NOW))
    assert outcome.verdict is ConnectVerdict.NO_VAULT
    assert setup.http.sent == []


def test_a_service_with_no_write_probe_needs_the_owners_word() -> None:
    refused = _Setup(spec=UNVERIFIABLE)
    outcome = run(refused.control.import_key("acme", SETTINGS, KEY, actor=SERVER_IMPORT, now=NOW))
    assert outcome.verdict is ConnectVerdict.NEEDS_ATTESTATION
    worded = _Setup(spec=UNVERIFIABLE)
    outcome = run(
        worded.control.import_key("acme", SETTINGS, KEY, actor=SERVER_IMPORT, now=NOW, attested=True)
    )
    assert outcome.verdict is ConnectVerdict.DONE
    assert worded.http.sent == [("GET", "/v1/items")]  # no write is sent to such a service


@pytest.mark.parametrize("actor", ["system:ai-operator", "user:chairman", "user:viewer"])
def test_only_a_person_by_id_or_the_servers_import_may_import(actor: str) -> None:
    setup = _Setup()
    with pytest.raises(ValueError, match="only a person"):
        run(setup.control.import_key("acme", SETTINGS, KEY, actor=actor, now=NOW))


# ---- the list's one signature ---------------------------------------------------------------------


def test_the_list_purpose_fits_exactly_these_keys_settings_and_words() -> None:
    one = import_purpose([_item()])
    assert one.startswith("step:conn-import:1:")
    assert import_purpose([_item()]) == one
    assert import_purpose([_item(NEW_KEY)]) != one  # another key
    assert import_purpose([_item(settings={"account": "other"})]) != one
    assert import_purpose([_item(attested=True)]) != one  # the owner's word is signed too
    assert import_purpose([_item(), _item(connector="zonly")]).startswith("step:conn-import:2:")
    assert KEY.get_secret_value() not in one
    assert _item().purpose() == connect_purpose(WORKSPACE, "acme", SETTINGS, KEY)


def test_the_owner_signs_the_list_once_and_every_key_is_imported(capsys: pytest.CaptureFixture[str]) -> None:
    setup = _Setup()
    importer = KeyImport(lambda _: setup.control, passkeys=setup.hello)
    options = run(importer.options([_item()]))
    assert options == {"challenge": "x"}
    lines = run(importer.signed([_item()], SIGNED, now=NOW, principal=OWNER))
    assert isinstance(lines, list)
    assert [(line.project, line.connector, line.imported) for line in lines] == [("shop", "acme", True)]
    assert setup.hello.purposes == [import_purpose([_item()])] * 2  # one challenge, one signature
    assert _actors_and_actions(setup) == [(OWNER.actor, IMPORT_ACTION)]
    events = [line["event"] for line in _lines(capsys)]
    assert "connector_import_started" in events
    assert "connector_imported" in events


def test_without_a_signature_nothing_is_tried() -> None:
    setup = _Setup()
    importer = KeyImport(lambda _: setup.control, passkeys=setup.hello)
    assert run(importer.signed([_item()], None, now=NOW, principal=OWNER)) is ConnectVerdict.NEEDS_PASSKEY
    failed = KeyImport(lambda _: setup.control, passkeys=_Hello(good=False))
    assert run(failed.signed([_item()], SIGNED, now=NOW, principal=OWNER)) is ConnectVerdict.PASSKEY_FAILED
    none = KeyImport(lambda _: setup.control, passkeys=None)
    assert run(none.signed([_item()], SIGNED, now=NOW, principal=OWNER)) is ConnectVerdict.NO_VAULT
    assert setup.http.sent == []


def test_an_empty_or_too_long_list_is_refused() -> None:
    setup = _Setup()
    importer = KeyImport(lambda _: setup.control, passkeys=setup.hello)
    with pytest.raises(PasskeyError, match="nothing_to_import"):
        run(importer.options([]))
    with pytest.raises(PasskeyError, match="too_many"):
        run(importer.options([_item()] * 21))
    with pytest.raises(PasskeyError, match="no_vault"):
        run(KeyImport(lambda _: setup.control, passkeys=None).options([_item()]))


def test_the_servers_import_needs_no_passkey_and_names_each_refusal(
    capsys: pytest.CaptureFixture[str],
) -> None:
    setup = _Setup(write=ProbeAnswer(400))
    lines = run(KeyImport(lambda _: setup.control, passkeys=None).from_server([_item()], now=NOW))
    assert [line.imported for line in lines] == [False]
    assert lines[0].outcome.verdict is ConnectVerdict.KEY_REFUSED
    refused = [line for line in _lines(capsys) if line["event"] == "connector_import_refused"]
    assert refused[0]["kind"] == "write"
    assert refused[0]["status"] == "400"


# ---- the banner's routes ---------------------------------------------------------------------------


class _Imports:
    """The laptop's import, scripted."""

    def __init__(self, offers: Sequence[ImportOffer], done: list[ImportLine] | ConnectVerdict) -> None:
        self._offers = list(offers)
        self._done = done
        self.asked: list[tuple[str, frozenset[str], object]] = []

    async def offers(self) -> Sequence[ImportOffer]:
        return self._offers

    async def options(self, attested: frozenset[str]) -> dict[str, object]:
        self.asked.append(("options", attested, None))
        return {"challenge": "c"}

    async def run(
        self, attested: frozenset[str], credential: dict[str, object] | None, now: datetime
    ) -> list[ImportLine] | ConnectVerdict:
        self.asked.append(("run", attested, credential))
        return self._done


def _accepted() -> KeyVerdict:
    return judge_key(judge_read(200), write_unverified(), attested=True)


READY = ImportOffer("zaaheen", "acme", "ACME_KEY_TEST", "ready")
UNPROVEN = ImportOffer("zaaheen", "zonly", "ZONLY_KEY_TEST", "ready")


class _Nothing:
    """A project with nothing connected (only what the grid reads)."""

    async def connections(self) -> list[ConnectionRow]:
        return []

    async def key_ends(self, rows: Sequence[ConnectionRow]) -> dict[str, datetime | None]:
        return {}


def _client(imports: _Imports | None) -> TestClient:
    desk = ConnectionsDesk(
        {"acme": SPEC, "zonly": UNVERIFIABLE},
        lambda workspace, limiter: _Nothing(),  # type: ignore[arg-type,return-value]  # the grid reads only these
        lambda: NOW,
        importer=imports,
    )
    app = create_app(SamplePortfolio(NOW), connections=desk, owner=as_owner)
    return TestClient(app, base_url="http://127.0.0.1")


def test_without_keys_to_import_the_banner_is_not_offered() -> None:
    page = _client(None).get("/api/connections/import").json()
    assert page == {"available": False, "ready": 0, "offers": []}
    assert _client(None).post("/api/connections/import", json={}, headers=OURS).status_code == 503


def test_the_banner_lists_what_could_be_imported_by_name_only() -> None:
    gone = ImportOffer("zaaheen", "acme", "ACME_KEY_TEST", "in_vault")
    unknown = ImportOffer("no-such-project", "acme", "ACME_KEY_TEST", "ready")
    page = _client(_Imports([READY, UNPROVEN, gone, unknown], [])).get("/api/connections/import").json()
    assert page["ready"] == 2
    assert [(o["id"], o["state"], o["write_proof"]) for o in page["offers"]] == [
        ("zaaheen/acme", "ready", "probe"),
        ("zaaheen/zonly", "ready", "unavailable"),
        ("zaaheen/acme", "in_vault", "probe"),
    ]
    assert page["offers"][1]["unverified_reason"] == "Acme checks content first"
    assert page["offers"][0]["name"] == "Zaaheen"


def test_the_owners_word_is_needed_for_a_service_with_no_write_probe() -> None:
    imports = _Imports([READY, UNPROVEN], [])
    client = _client(imports)
    refused = client.post("/api/connections/import/options", json={"attest": []}, headers=OURS)
    assert (refused.status_code, refused.json()) == (422, {"detail": "connect.needs_attestation"})
    signed = client.post("/api/connections/import/options", json={"attest": ["zaaheen/zonly"]}, headers=OURS)
    assert signed.json() == {"options": {"challenge": "c"}}
    assert imports.asked == [("options", frozenset({"zaaheen/zonly"}), None)]


def test_an_import_answers_each_keys_result_and_the_new_grid() -> None:
    done = [
        ImportLine(
            "zaaheen", "acme", "ACME_KEY_TEST", ConnectOutcome(ConnectVerdict.DONE, "Done.", _accepted())
        ),
        ImportLine(
            "zaaheen", "zonly", "ZONLY_KEY_TEST", ConnectOutcome(ConnectVerdict.BAD_KEY, "Not a key.")
        ),
    ]
    client = _client(_Imports([READY], done))
    answer = client.post("/api/connections/import", json={"credential": SIGNED}, headers=OURS)
    assert answer.status_code == 200
    body = answer.json()
    assert (body["imported"], body["refused"]) == (1, 1)
    first, second = body["lines"]
    assert (first["imported"], first["code"], len(first["probes"])) == (
        True,
        KeyReason.ACCEPTED_WRITE_UNVERIFIED.value,
        2,
    )
    assert (second["imported"], second["code"], second["probes"]) == (False, "connect.bad_key", [])
    assert body["page"]["available"] is True
    assert KEY.get_secret_value() not in answer.text


@pytest.mark.parametrize(
    ("verdict", "status", "code"),
    [
        (ConnectVerdict.NEEDS_PASSKEY, 409, "connect.needs_passkey"),
        (ConnectVerdict.PASSKEY_FAILED, 409, "connect.passkey_failed"),
        (ConnectVerdict.NOT_ALLOWED, 403, "connect.not_allowed"),
    ],
)
def test_an_import_not_signed_says_why(verdict: ConnectVerdict, status: int, code: str) -> None:
    answer = _client(_Imports([READY], verdict)).post("/api/connections/import", json={}, headers=OURS)
    assert (answer.status_code, answer.json()) == (status, {"detail": code})


def test_an_import_from_elsewhere_is_refused() -> None:
    client = _client(_Imports([READY], []))
    assert client.post("/api/connections/import", json={}).status_code == 403
    assert client.post("/api/connections/import/options", json={}).status_code == 403


def test_the_import_paths_are_never_read_as_a_project_and_a_service() -> None:
    # "import" and "options" would otherwise fit /api/connections/{slug}/{connector}/...
    client = _client(_Imports([READY], []))
    assert client.get("/api/connections/import").status_code == 200
    assert client.get("/api/connections/import/options/guide").status_code == 404


def test_a_database_that_does_not_answer_is_said_plainly() -> None:
    class _Down(_Imports):
        async def offers(self) -> Sequence[ImportOffer]:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    answer = _client(_Down([], [])).get("/api/connections/import")
    assert (answer.status_code, answer.json()) == (503, {"detail": "connect.store_unavailable"})


def test_a_clock_without_a_time_zone_is_refused_before_windows_hello_is_asked() -> None:
    # The access policy only trusts aware times: a naive clock fails closed, and nothing is tried.
    setup = _Setup()
    importer = KeyImport(lambda _: setup.control, passkeys=setup.hello)
    naive = NOW.replace(tzinfo=None)
    assert run(importer.signed([_item()], SIGNED, now=naive, principal=OWNER)) is ConnectVerdict.NOT_ALLOWED
    assert setup.hello.purposes == []
    assert setup.http.sent == []
    assert setup.sealer.sealed == []


def test_a_signature_whose_time_the_policy_cannot_trust_imports_nothing() -> None:
    class _NaiveHello(_Hello):
        async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
            self.purposes.append(purpose)
            return NOW.replace(tzinfo=None)  # signed, but at a time with no zone

    setup = _Setup()
    hello = _NaiveHello()
    importer = KeyImport(lambda _: setup.control, passkeys=hello)
    assert run(importer.signed([_item()], SIGNED, now=NOW, principal=OWNER)) is ConnectVerdict.NOT_ALLOWED
    assert hello.purposes == [import_purpose([_item()])]  # the signature was checked, then refused
    assert setup.http.sent == []
    assert setup.sealer.sealed == []
    assert setup.pool.audits() == []


def test_a_key_refused_before_any_probe_is_logged_as_not_run(capsys: pytest.CaptureFixture[str]) -> None:
    setup = _Setup()
    importer = KeyImport(lambda _: setup.control, passkeys=None)
    lines = run(importer.from_server([_item(SecretStr(WRONG_KEY))], now=NOW))
    assert [line.outcome.verdict for line in lines] == [ConnectVerdict.BAD_KEY]
    assert lines[0].outcome.key is None
    assert setup.http.sent == []
    refused = [line for line in _lines(capsys) if line["event"] == "connector_import_refused"]
    assert len(refused) == 1
    assert (refused[0]["kind"], refused[0]["status"], refused[0]["code"]) == ("not run", "none", "none")
    assert refused[0]["reason"] == ConnectVerdict.BAD_KEY.value
    assert WRONG_KEY not in str(refused[0])


def test_a_member_may_not_import_keys_and_nothing_is_signed() -> None:
    setup = _Setup()
    importer = KeyImport(lambda _: setup.control, passkeys=setup.hello)
    assert run(importer.signed([_item()], SIGNED, now=NOW, principal=MEMBER)) is ConnectVerdict.NOT_ALLOWED
    assert (setup.hello.purposes, setup.http.sent) == ([], [])
