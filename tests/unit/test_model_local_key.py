"""Giving the model servers on this machine our model's key, decided without a database (ADR-046).

Which hosts get the key (only the importer's model servers at ``http://127.0.0.1``), what their copies
look like, when the key is sealed again, what the one audit entry says (never the key), and that a second
run writes nothing. The store is faked here; the real one is ``tests/integration/test_model_local_key.py``.
Every key here is made up.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from agentzaaheen.core.policy import JobAddress, first_hosts
from agentzaaheen.core.policy import model_local_key as module
from agentzaaheen.core.policy.audit import AuditDraft
from agentzaaheen.core.policy.model_hosts import IMPORTER, KEY_REF
from agentzaaheen.core.policy.model_key import CONNECTOR, NAME
from agentzaaheen.core.policy.model_local_key import (
    KEYED,
    SERVER_IMPORTER,
    LocalKeyResult,
    LocalKeyVerdict,
    holds,
    key_local_hosts,
    keyed,
    needs_key,
)
from agentzaaheen.core.sdk import SourceError, SourceErrorCode
from agentzaaheen.core.store import ModelHostRow, SlotKey
from tests.unit.test_log_door_lines import lines

NOW = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)
TENANT = UUID("00000000-0000-4000-8000-0000000000a1")
WORKSPACE = UUID("00000000-0000-4000-8000-0000000000a2")
KEY = SecretStr("a1" * 32)  # built here, never the real one
OTHER_KEY = SecretStr("b2" * 32)
CHAT = "http://127.0.0.1:8766"
MEANING = "http://127.0.0.1:8767"
SEARXNG = "http://127.0.0.1:8768"


def run[T](awaited: Awaitable[T]) -> T:
    async def body() -> T:
        return await awaited

    return asyncio.run(body())


def _server_rows() -> list[ModelHostRow]:
    """What our server's first start wrote before the key: three hosts on loopback, none naming a key."""
    hosts = first_hosts(
        CHAT,
        private=True,
        search=False,
        now=NOW - timedelta(days=1),
        embed=JobAddress(MEANING, private=True),
        searcher=JobAddress(SEARXNG, private=True),
    )
    return [row for row, _ in hosts]


class Slot:
    """Our model's key slot: holds ``saved`` (or nothing, which opens as an auth error)."""

    ready = True

    def __init__(self, saved: SecretStr | None) -> None:
        self.saved = saved

    async def open(self) -> SecretStr:
        if self.saved is None:
            raise SourceError(SourceErrorCode.AUTH, "no key saved")
        return self.saved

    async def save(self, secret: SecretStr) -> None:  # pragma: no cover  # never saved from here
        raise AssertionError("the store seals it with the hosts")


class Sealer:
    def __init__(self) -> None:
        self.sealed: list[tuple[SlotKey, str, str]] = []

    def seal(self, slot: SlotKey, secret: SecretStr, *, expires_at: datetime | None, access: str) -> Any:
        assert expires_at is None
        self.sealed.append((slot, secret.get_secret_value(), access))
        return "sealed-row"


class Store:
    """The tenant's hosts, and what one ``key_in_place`` was asked to write."""

    def __init__(self, rows: Sequence[ModelHostRow], *, live: bool = True) -> None:
        self.rows = list(rows)
        self.live = live
        self.written: list[tuple[list[tuple[UUID, ModelHostRow]], object, AuditDraft]] = []
        self.scopes: list[tuple[UUID, UUID | None]] = []


class FakeDb:
    def scoped(self, tenant_id: UUID, workspace_id: UUID | None = None) -> tuple[UUID, UUID | None]:
        return tenant_id, workspace_id


def _decide(
    store: Store, key: SecretStr = KEY, saved: SecretStr | None = None
) -> tuple[LocalKeyResult, Sealer]:
    sealer = Sealer()

    class Rows:
        def __init__(self, scope: tuple[UUID, UUID | None]) -> None:
            store.scopes.append(scope)

        async def hosts(self) -> list[ModelHostRow]:
            return store.rows

        async def key_in_place(self, replacements: Any, sealed: object, audit: AuditDraft) -> bool:
            if not store.live:
                return False
            store.written.append((list(replacements), sealed, audit))
            return True

    class FakeLedger:
        def __init__(self, _db: object, tenant_id: UUID) -> None:
            assert tenant_id == TENANT

        def chained(self, draft: AuditDraft) -> AuditDraft:
            return draft

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(module, "ModelHostRows", Rows)
        patch.setattr(module, "Ledger", FakeLedger)
        result = run(
            key_local_hosts(
                FakeDb(),  # type: ignore[arg-type]  # a stand-in
                TENANT,
                WORKSPACE,
                key,
                slot=Slot(saved),
                sealer=sealer,
                now=NOW,
            )
        )
    return result, sealer


# ---------------------------------------------------------------- which hosts, and their copies


def test_only_the_importers_model_servers_on_this_machine_need_the_key() -> None:
    chat, meaning, search = _server_rows()
    assert needs_key(chat)
    assert needs_key(meaning)
    assert not needs_key(search)  # SearXNG takes no key
    assert not needs_key(replace(chat, auth="bearer", key_ref=KEY_REF))  # already names it
    assert not needs_key(replace(chat, removed_at=NOW))
    assert not needs_key(replace(chat, changed_by="user:owner", step_up_at=NOW))  # the owner's own host
    assert not needs_key(replace(chat, step_up_at=NOW))
    assert not needs_key(replace(chat, base_url="http://localhost:8766"))  # never a name, only 127.0.0.1
    assert not needs_key(replace(chat, base_url="https://models.example.com"))


def test_a_keyed_copy_is_the_importers_still_with_a_new_id_and_no_old_test() -> None:
    chat = replace(
        _server_rows()[0],
        verdict="model_host.refused_auth",
        tested_at=NOW,
        embed_dims=768,
        context_tokens=8192,
    )
    copy = keyed(chat, NOW)
    assert copy.host_id != chat.host_id
    assert (copy.auth, copy.key_ref, copy.access_ref) == ("bearer", KEY_REF, None)
    assert (copy.label, copy.kind, copy.base_url, copy.trust, copy.uses) == (
        chat.label,
        chat.kind,
        chat.base_url,
        chat.trust,
        chat.uses,
    )
    assert (copy.changed_by, copy.step_up_at, copy.changed_at, copy.created_at) == (IMPORTER, None, NOW, NOW)
    assert (copy.verdict, copy.tested_at, copy.embed_dims, copy.context_tokens, copy.answered_model) == (
        (None,) * 5
    )


def test_the_slot_holds_only_this_very_key() -> None:
    assert run(holds(Slot(KEY), KEY))
    assert not run(holds(Slot(OTHER_KEY), KEY))
    assert not run(holds(Slot(None), KEY))  # empty, or the vault cannot open it


# ---------------------------------------------------------------- the decision


def test_the_key_is_sealed_and_the_two_model_servers_named_with_one_audit_entry(
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = Store(_server_rows())
    result, sealer = _decide(store)
    said = lines(capsys, "model_local_key_decided")
    assert result == LocalKeyResult(LocalKeyVerdict.DONE, sealed=True, hosts=("local-gemma", "local-meaning"))
    assert sealer.sealed == [
        (SlotKey(TENANT, WORKSPACE, CONNECTOR, NAME, "production"), KEY.get_secret_value(), "read_write")
    ]
    ((replacements, sealed, draft),) = store.written
    assert sealed == "sealed-row"
    assert [old for old, _ in replacements] == [row.host_id for row in store.rows[:2]]
    assert all(new.key_ref == KEY_REF for _, new in replacements)
    assert (draft.actor, draft.action, draft.project_id) == (SERVER_IMPORTER, KEYED, WORKSPACE)
    assert draft.target_ref == f"credential:{CONNECTOR}:{NAME}"
    assert draft.details == {"sealed": True, "hosts": "local-gemma,local-meaning"}
    assert KEY.get_secret_value() not in str(draft) + str(said)
    assert store.scopes == [(TENANT, WORKSPACE)]
    assert [line["verdict"] for line in said] == [LocalKeyVerdict.DONE.value]


def test_with_this_very_key_sealed_only_the_hosts_change() -> None:
    store = Store(_server_rows())
    result, sealer = _decide(store, saved=KEY)
    assert result == LocalKeyResult(
        LocalKeyVerdict.DONE, sealed=False, hosts=("local-gemma", "local-meaning")
    )
    assert sealer.sealed == []
    ((_, sealed, draft),) = store.written
    assert sealed is None
    assert draft.details["sealed"] is False


def test_a_new_key_is_sealed_again_though_every_host_names_it_already() -> None:
    store = Store([keyed(row, NOW) if needs_key(row) else row for row in _server_rows()])
    result, sealer = _decide(store, saved=OTHER_KEY)
    assert result == LocalKeyResult(LocalKeyVerdict.DONE, sealed=True, hosts=())
    assert len(sealer.sealed) == 1
    ((replacements, _, _),) = store.written
    assert replacements == []


def test_a_second_run_writes_nothing_and_says_so() -> None:
    store = Store([keyed(row, NOW) if needs_key(row) else row for row in _server_rows()])
    result, sealer = _decide(store, saved=KEY)
    assert result == LocalKeyResult(LocalKeyVerdict.NOTHING_TO_DO)
    assert (store.written, sealer.sealed) == ([], [])


@pytest.mark.parametrize("bad", ["", "short", "a b" * 20, "sk-ant-api03-" + "k" * 40])
def test_a_credential_that_is_not_a_key_changes_nothing(bad: str) -> None:
    store = Store(_server_rows())
    result, sealer = _decide(store, key=SecretStr(bad))
    assert result.verdict is LocalKeyVerdict.BAD_KEY
    assert result.why
    assert (store.written, sealer.sealed, store.scopes) == ([], [], [])


def test_a_host_that_changed_meanwhile_stops_it_all() -> None:
    store = Store(_server_rows(), live=False)
    result, _ = _decide(store)
    assert result == LocalKeyResult(LocalKeyVerdict.CHANGED_MEANWHILE)
    assert store.written == []


def test_the_owners_own_host_on_this_machine_is_left_alone() -> None:
    owned = replace(
        _server_rows()[0], host_id=uuid4(), label="office-llama", changed_by="user:owner", step_up_at=NOW
    )
    store = Store([owned])
    result, _ = _decide(store, saved=KEY)
    assert result.verdict is LocalKeyVerdict.NOTHING_TO_DO
