"""The importer's own model hosts follow the start-up settings, decided without a database (ADR-047 5d).

Our server's core moves into the bundle, where the model servers on the same machine are
``host.docker.internal``, not ``127.0.0.1``. The hosts the first start wrote (and nobody changed on the
Models page) follow the new addresses at the next start: a copy with a new id, the same label, kind,
trust, key and jobs, its last test cleared; one audit entry each (``system:model-import``). A change of
trust or key is refused and said; a host or job the owner touched is never moved; the same settings
again write and log nothing. The store is faked here; the real one is
``tests/integration/test_model_host_repoint.py``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import SecretStr

from agentzaaheen.core.policy import JobAddress, first_host, first_hosts
from agentzaaheen.core.policy import model_hosts as module
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.model_hosts import (
    IMPORTER,
    KEY_REF,
    REPOINTED,
    SIGN_IN_CHANGES,
    TRUST_CHANGES,
    HostSet,
    Repoint,
    RepointRefused,
    is_importers,
    is_this_machine_http,
    repoint_model_hosts,
    repointed,
    repoints,
)
from agentzaaheen.core.store import Database, ModelHostRow, ModelJob
from tests.unit.test_log_door_lines import lines
from tools import dashboard_models
from tools.dashboard_models import OwnAddresses, clean_model_url, import_model_url

NOW = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
BEFORE = NOW - timedelta(days=30)
TENANT = UUID("00000000-0000-4000-8000-0000000000b1")
PRETEND_DB = SecretStr("postgresql://pretend@127.0.0.1:1/none")
CHAT = "http://127.0.0.1:8766"
MEANING = "http://127.0.0.1:8767"
SEARXNG = "http://127.0.0.1:8768"
DOCKER_CHAT = "http://host.docker.internal:8766"
DOCKER_MEANING = "http://host.docker.internal:8767"
DOCKER_SEARXNG = "http://host.docker.internal:8768"
ELSEWHERE = "https://models.example.com"


def run[T](awaited: Awaitable[T]) -> T:
    async def body() -> T:
        return await awaited

    return asyncio.run(body())


def _set(
    chat: str = CHAT, meaning: str | None = MEANING, search: str | None = SEARXNG, *, at: datetime = BEFORE
) -> HostSet:
    """What our server's first start writes (or would write) for these addresses, with the local key."""
    return first_hosts(
        chat,
        private=True,
        search=False,
        now=at,
        embed=JobAddress(meaning, private=True) if meaning else None,
        searcher=JobAddress(search, private=True) if search else None,
        local_key=True,
    )


def _live(hosts: HostSet) -> tuple[list[ModelHostRow], dict[ModelJob, UUID]]:
    """The rows and jobs a tenant has after the first start wrote ``hosts``."""
    return [row for row, _ in hosts], {job: row.host_id for row, jobs in hosts for job in jobs}


# ---------------------------------------------------------------- this machine


@pytest.mark.parametrize(
    ("address", "local"),
    [
        (CHAT, True),
        (DOCKER_CHAT, True),  # this machine, seen from inside the bundle
        ("https://host.docker.internal", False),  # not plain http
        ("http://localhost:8766", False),  # never a name the client refuses
        ("http://models.example.com:8766", False),
        (ELSEWHERE, False),
    ],
)
def test_this_machine_over_plain_http_is_loopback_or_the_bundle_s_host(address: str, local: bool) -> None:
    assert is_this_machine_http(address) is local


def test_the_first_start_rule_names_the_local_key_on_the_bundle_s_host_too() -> None:
    row, _ = first_host(DOCKER_CHAT, private=True, search=False, now=NOW, local_key=True)
    assert (row.auth, row.key_ref, row.access_ref) == ("bearer", KEY_REF, None)
    row, _ = first_host(DOCKER_CHAT, private=True, search=False, now=NOW)
    assert (row.auth, row.key_ref) == ("none", None)  # without the install's key: none, as on loopback


def test_the_bundle_s_host_is_accepted_only_where_the_gateway_is_known() -> None:
    assert clean_model_url(f"{DOCKER_CHAT}/", gateway=lambda: "172.18.0.1") == DOCKER_CHAT
    assert clean_model_url(DOCKER_CHAT, gateway=lambda: None) is None  # outside a container
    assert clean_model_url(CHAT, gateway=lambda: None) == CHAT  # the gateway is read for that name only


def test_inside_the_bundle_its_host_is_this_machine_so_private() -> None:
    def in_the_bundle(url: str) -> str | None:
        return clean_model_url(url, gateway=lambda: "172.18.0.1")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(dashboard_models, "clean_model_url", in_the_bundle)
        assert OwnAddresses(embed_url=DOCKER_MEANING).embed() == JobAddress(DOCKER_MEANING, private=True)


# ---------------------------------------------------------------- which hosts move


def test_the_importer_s_hosts_follow_the_bundle_s_addresses_with_the_same_trust_and_key() -> None:
    first = _set()
    rows, jobs = _live(first)
    moves, refused = repoints(rows, jobs, _set(DOCKER_CHAT, DOCKER_MEANING, DOCKER_SEARXNG, at=NOW), NOW)
    assert refused == []
    assert [(m.old.label, m.new.base_url) for m in moves] == [
        ("local-gemma", DOCKER_CHAT),
        ("local-meaning", DOCKER_MEANING),
        ("local-search", DOCKER_SEARXNG),
    ]
    for move in moves:
        old, new = move.old, move.new
        assert new.host_id != old.host_id
        kept = ("label", "kind", "upstream_model", "uses", "trust", "auth", "key_ref", "access_ref")
        assert all(getattr(new, name) == getattr(old, name) for name in kept)
        assert (new.changed_by, new.step_up_at, new.changed_at, new.created_at) == (IMPORTER, None, NOW, NOW)
    assert (moves[0].new.auth, moves[0].new.key_ref) == ("bearer", KEY_REF)  # the model servers keep the key
    assert moves[2].new.auth == "none"  # SearXNG takes none


def test_the_same_settings_again_move_nothing() -> None:
    first = _set()
    rows, jobs = _live(first)
    assert repoints(rows, jobs, _set(at=NOW), NOW) == ([], [])


def test_only_the_job_whose_address_changed_moves() -> None:
    rows, jobs = _live(_set())
    moves, _ = repoints(rows, jobs, _set(CHAT, MEANING, DOCKER_SEARXNG, at=NOW), NOW)
    assert [m.old.label for m in moves] == ["local-search"]


def test_a_copy_drops_the_last_test() -> None:
    row = replace(
        _set()[0][0],
        verdict="model_host.passed",
        tested_at=NOW,
        context_tokens=8192,
        embed_dims=768,
        answered_model="gemma",
    )
    copy = repointed(row, DOCKER_CHAT, NOW)
    assert (copy.verdict, copy.tested_at, copy.context_tokens, copy.embed_dims, copy.answered_model) == (
        (None,) * 5
    )
    assert copy.base_url == DOCKER_CHAT


def test_a_host_the_owner_changed_on_the_page_is_never_moved() -> None:
    first = _set()
    rows, jobs = _live(first)
    rows[0] = replace(rows[0], changed_by="user:owner", step_up_at=BEFORE)  # the owner's copy
    moves, refused = repoints(rows, jobs, _set(DOCKER_CHAT, MEANING, SEARXNG, at=NOW), NOW)
    assert (moves, refused) == ([], [])
    assert not is_importers(replace(rows[1], step_up_at=BEFORE))  # signed by somebody: not the importer's
    assert not is_importers(replace(rows[1], removed_at=BEFORE))


def test_a_job_the_owner_moved_to_their_own_host_stays_there() -> None:
    first = _set()
    rows, jobs = _live(first)
    owned = replace(
        rows[0], host_id=uuid4(), label="office-llama", changed_by="user:owner", step_up_at=BEFORE
    )
    jobs = {**jobs, "level2": owned.host_id}
    moves, refused = repoints([*rows, owned], jobs, _set(DOCKER_CHAT, MEANING, SEARXNG, at=NOW), NOW)
    assert (moves, refused) == ([], [])


def test_a_job_whose_imported_host_the_owner_removed_is_left_alone() -> None:
    first = _set()
    rows, jobs = _live(first)
    rows[2] = replace(rows[2], removed_at=BEFORE)
    del jobs["search"]  # a host is removed only once no job uses it
    moves, refused = repoints(rows, jobs, _set(CHAT, MEANING, DOCKER_SEARXNG, at=NOW), NOW)
    assert (moves, refused) == ([], [])


def test_a_job_that_rode_with_the_chat_is_not_given_the_chat_s_host() -> None:
    rows, jobs = _live(_set(CHAT, None, None))  # meaning stayed on local-gemma at the first start
    moves, refused = repoints(rows, jobs, _set(CHAT, DOCKER_MEANING, None, at=NOW), NOW)
    assert (moves, refused) == ([], [])  # a new shape is the owner's to make on the page


def test_a_change_of_trust_is_refused_and_said() -> None:
    rows, jobs = _live(_set())
    wanted = first_hosts(ELSEWHERE, private=False, search=False, now=NOW)
    moves, refused = repoints(rows, jobs, wanted, NOW)
    assert moves == []
    assert refused == [RepointRefused("local-gemma", "models.example.com", TRUST_CHANGES)]


def test_a_change_of_key_is_refused_and_said() -> None:
    rows, jobs = _live(_set())
    wanted = first_hosts(DOCKER_CHAT, private=True, search=False, now=NOW)  # the settings lost key: true
    assert repoints(rows, jobs, wanted, NOW) == (
        [],
        [RepointRefused("local-gemma", "host.docker.internal", SIGN_IN_CHANGES)],
    )


def test_a_key_never_moves_to_https_without_the_access_token() -> None:
    rows, jobs = _live(_set())
    wanted = first_hosts(ELSEWHERE, private=True, search=False, now=NOW)  # bearer_access over https
    (_, (no,)) = repoints(rows, jobs, wanted, NOW)
    assert no.reason == SIGN_IN_CHANGES


@settings(max_examples=60, deadline=None)
@given(
    chat=st.sampled_from([CHAT, DOCKER_CHAT, ELSEWHERE, "http://127.0.0.1:9000"]),
    private=st.booleans(),
    key=st.booleans(),
    owner=st.booleans(),
)
def test_a_move_never_changes_trust_or_key_and_never_touches_the_owner_s_host(
    chat: str, private: bool, key: bool, owner: bool
) -> None:
    rows, jobs = _live(_set())
    if owner:
        rows[0] = replace(rows[0], changed_by="user:owner", step_up_at=BEFORE)
    wanted = first_hosts(chat, private=private, search=False, now=NOW, local_key=key)
    moves, refused = repoints(rows, jobs, wanted, NOW)
    for move in moves:
        assert is_importers(move.old)
        assert (move.new.trust, move.new.auth, move.new.key_ref, move.new.access_ref) == (
            move.old.trust,
            move.old.auth,
            move.old.key_ref,
            move.old.access_ref,
        )
        assert move.new.base_url != move.old.base_url
    assert len(moves) + len(refused) <= 1  # only the chat's host was named
    if owner:
        assert (moves, refused) == ([], [])


# ---------------------------------------------------------------- the writes, audit and log


class FakeDb:
    def scoped(self, tenant_id: UUID, workspace_id: UUID | None = None) -> tuple[UUID, UUID | None]:
        assert workspace_id is None  # tenant-wide rows: never a workspace handle
        return tenant_id, workspace_id


class Store:
    """The tenant's hosts and jobs, and each ``replace`` it was asked to write."""

    def __init__(self, hosts: HostSet, *, live: bool = True) -> None:
        self.rows, self.jobs = _live(hosts)
        self.live = live
        self.written: list[tuple[UUID, ModelHostRow, AuditDraft]] = []


def _repoint(store: Store, **flags: Any) -> tuple[str, ...]:
    class Rows:
        def __init__(self, scope: tuple[UUID, UUID | None]) -> None:
            assert scope == (TENANT, None)

        async def hosts(self) -> list[ModelHostRow]:
            return store.rows

        async def assignments(self) -> dict[ModelJob, UUID]:
            return store.jobs

        async def replace(self, old: UUID, new: ModelHostRow, audit: AuditDraft) -> bool:
            if not store.live:
                return False
            store.written.append((old, new, audit))
            return True

    class FakeLedger:
        def __init__(self, _db: object, tenant_id: UUID) -> None:
            assert tenant_id == TENANT

        def chained(self, draft: AuditDraft) -> AuditDraft:
            return draft

    given_flags: dict[str, Any] = {
        "private": True,
        "search": False,
        "embed": JobAddress(DOCKER_MEANING, private=True),
        "searcher": JobAddress(DOCKER_SEARXNG, private=True),
        "local_key": True,
        **flags,
    }
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(module, "ModelHostRows", Rows)
        patch.setattr(module, "Ledger", FakeLedger)
        return run(
            repoint_model_hosts(
                FakeDb(),  # type: ignore[arg-type]  # a stand-in
                TENANT,
                given_flags.pop("base_url", DOCKER_CHAT),
                now=NOW,
                **given_flags,
            )
        )


def test_each_move_is_one_audited_replace_by_the_importer_with_host_names_only(
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = Store(_set())
    olds = {row.label: row.host_id for row in store.rows}
    assert _repoint(store) == ("local-gemma", "local-meaning", "local-search")
    assert [(old, new.label) for old, new, _ in store.written] == [
        (olds["local-gemma"], "local-gemma"),
        (olds["local-meaning"], "local-meaning"),
        (olds["local-search"], "local-search"),
    ]
    for _, new, draft in store.written:
        assert (draft.actor, draft.action, draft.outcome) == (IMPORTER, REPOINTED, AuditOutcome.INFO)
        assert draft.target_ref == f"model_host:{new.host_id}"
        assert draft.details == {
            "label": new.label,
            "old_host": "127.0.0.1",
            "new_host": "host.docker.internal",
        }
        assert draft.at == NOW
    said = lines(capsys, "model_host_repointed")
    assert [(line["model"], line["host"], line["old_host"]) for line in said] == [
        (label, "host.docker.internal", "127.0.0.1")
        for label in ("local-gemma", "local-meaning", "local-search")
    ]
    assert all("8766" not in line["what"] and KEY_REF not in str(line) for line in said)  # no address, no key
    assert said[0]["level"] == "info"


def test_the_same_settings_again_write_and_say_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    store = Store(_set(DOCKER_CHAT, DOCKER_MEANING, DOCKER_SEARXNG))
    assert _repoint(store) == ()
    assert store.written == []
    assert capsys.readouterr().err == ""


def test_a_refused_move_is_a_warning_and_writes_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    store = Store(_set())
    assert _repoint(store, local_key=False) == ("local-search",)  # SearXNG had no key to lose
    assert [new.label for _, new, _ in store.written] == ["local-search"]
    said = lines(capsys, "model_host_repoint_refused")
    assert [(line["model"], line["host"], line["reason"], line["level"]) for line in said] == [
        ("local-gemma", "host.docker.internal", SIGN_IN_CHANGES, "warning"),
        ("local-meaning", "host.docker.internal", SIGN_IN_CHANGES, "warning"),
    ]


def test_a_host_changed_meanwhile_is_said_and_skipped(capsys: pytest.CaptureFixture[str]) -> None:
    store = Store(_set(), live=False)
    assert _repoint(store) == ()
    said = lines(capsys, "model_host_repoint_refused")
    assert [line["reason"] for line in said] == ["it changed while this ran"] * 3


def test_a_repoint_record_names_both_rows() -> None:
    row = _set()[0][0]
    move = Repoint(row, repointed(row, DOCKER_CHAT, NOW))
    assert (move.old.base_url, move.new.base_url) == (CHAT, DOCKER_CHAT)


# ---------------------------------------------------------------- the start-up wiring


def _start(written: bool) -> list[tuple[str, dict[str, Any]]]:
    calls: list[tuple[str, dict[str, Any]]] = []

    async def fake_import(_db: object, tenant: UUID, base: str, **flags: Any) -> bool:
        calls.append(("import", {"tenant": tenant, "base": base, **flags}))
        return written

    async def fake_repoint(_db: object, tenant: UUID, base: str, **flags: Any) -> tuple[str, ...]:
        calls.append(("repoint", {"tenant": tenant, "base": base, **flags}))
        return ()

    async def fake_open(_settings: object) -> SimpleNamespace:
        async def close() -> None:
            return None

        return SimpleNamespace(close=close)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(dashboard_models, "import_model_host", fake_import)
        patch.setattr(dashboard_models, "repoint_model_hosts", fake_repoint)
        patch.setattr(Database, "open", fake_open)
        own = OwnAddresses(MEANING, SEARXNG, local_key=True)
        assert import_model_url(PRETEND_DB, TENANT, CHAT, clock=lambda: NOW, own=own) is written
    return calls


def test_the_first_start_imports_and_moves_nothing() -> None:
    assert [name for name, _ in _start(written=True)] == ["import"]


def test_every_later_start_hands_the_same_settings_to_the_repoint() -> None:
    (_, imported), (name, moved) = _start(written=False)
    assert name == "repoint"
    assert moved == imported
    assert moved["embed"] == JobAddress(MEANING, private=True)
    assert (moved["base"], moved["private"], moved["local_key"], moved["now"]) == (CHAT, True, True, NOW)
