"""The model host Test on a real database (ADR-046 slice 3, migration 0043).

- A test's findings land on the host's row (the only columns the app may change), all together; a
  removed host is never changed; another tenant's host is never reached.
- ``answered_model`` keeps the database's own shape rules.
- The daily re-test tests each live host that is due, keeps its result, and leaves a fresh one alone;
  once a host has a verdict, ``data_allowed`` follows the 7-day rule instead of the import exception.
- ``tools.model_check --label`` tests a saved host and keeps its result.

The probe is faked (no network); the database is real.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest
from pydantic import SecretStr

from agentzaaheen.core.policy import ModelHost, data_allowed
from agentzaaheen.core.policy.model_routes import PASSED, host_from_row, read_routes
from agentzaaheen.core.policy.model_test import (
    REFUSED_SMALL_CONTEXT,
    HostTestReport,
    ModelHostTest,
    record_test,
    retest_hosts,
)
from agentzaaheen.core.store import HostFindings, ModelHostRows
from agentzaaheen.core.store.errors import StoreError
from tests.integration.conftest import ScratchDb, add_workspaces, run
from tests.integration.test_model_hosts import (
    LAPTOP,
    NOW,
    OTHER,
    TENANT,
    WORKSPACE,
    _add,
    _import,
    _raw,
    within,
)
from tools import model_check


@pytest.fixture(autouse=True)
def _tenants(test_db: ScratchDb) -> None:
    run(add_workspaces(test_db.app_url, TENANT, WORKSPACE))
    run(add_workspaces(test_db.app_url, OTHER))


def _hosts(test_db: ScratchDb, tenant: UUID = TENANT) -> list[Any]:
    return within(test_db, lambda db: ModelHostRows(db.scoped(tenant)).hosts())


def _record(test_db: ScratchDb, host_id: UUID, found: HostFindings, tenant: UUID = TENANT) -> bool:
    return within(test_db, lambda db: ModelHostRows(db.scoped(tenant)).record_test(host_id, found))


def test_a_tests_findings_land_on_the_row_together(test_db: ScratchDb) -> None:
    assert _import(test_db)
    (row,) = _hosts(test_db)
    found = HostFindings(PASSED, NOW, context_tokens=16384, embed_dims=768, answered_model="gemma-4")
    assert _record(test_db, row.host_id, found)
    (after,) = _hosts(test_db)
    assert (after.verdict, after.tested_at, after.context_tokens, after.embed_dims, after.answered_model) == (
        PASSED,
        NOW,
        16384,
        768,
        "gemma-4",
    )
    later = HostFindings(REFUSED_SMALL_CONTEXT, NOW + timedelta(days=1), context_tokens=4096)
    assert _record(test_db, row.host_id, later)
    (again,) = _hosts(test_db)
    assert (again.verdict, again.context_tokens, again.embed_dims, again.answered_model) == (
        REFUSED_SMALL_CONTEXT,
        4096,
        None,
        None,
    )


def test_a_removed_host_and_another_tenants_host_are_never_changed(test_db: ScratchDb) -> None:
    host_id = _add(test_db)
    _raw(test_db, "UPDATE agentzaaheen.model_hosts SET removed_at = $2 WHERE host_id = $1", host_id, NOW)
    assert not _record(test_db, host_id, HostFindings(PASSED, NOW))
    theirs = _add(test_db, tenant=OTHER)
    assert not _record(test_db, theirs, HostFindings(PASSED, NOW))  # behind the tenant wall
    (row,) = _hosts(test_db, OTHER)
    assert row.verdict is None


@pytest.mark.parametrize("bad", ["", "x" * 201, "a\nb"])
def test_the_answered_model_keeps_its_shape(test_db: ScratchDb, bad: str) -> None:
    host_id = _add(test_db)
    with pytest.raises(StoreError, match=r"store.rejected"):  # the database's CHECK, as the store reports it
        _record(test_db, host_id, HostFindings(PASSED, NOW, answered_model=bad))


def test_a_meaning_size_over_the_column_s_limit_is_refused_by_the_database(test_db: ScratchDb) -> None:
    host_id = _add(test_db)
    with pytest.raises(StoreError, match=r"store.rejected"):
        _record(test_db, host_id, HostFindings(PASSED, NOW, embed_dims=3072))


# ---------------------------------------------------------------- the daily re-test


@dataclass
class Probe:
    context: int = 16384
    asked: list[str] = field(default_factory=list)

    async def models(self) -> Any:
        self.asked.append("models")
        return _Listing()

    async def props_context(self) -> int | None:
        return self.context

    async def ollama_context(self, model: str) -> int | None:
        return None

    async def complete(self, model: str) -> str | None:
        self.asked.append("complete")
        return "gemma-4"

    async def embed_size(self, model: str) -> int:
        return 768

    async def search(self) -> int:
        return 2

    async def aclose(self) -> None:
        pass


@dataclass
class _Listing:
    names: tuple[str, ...] = ("local",)

    def context_for(self, model: str) -> int | None:
        return None


def _tester(probe: Probe, clock_at: Any = NOW) -> ModelHostTest:
    async def opener(host: ModelHost) -> Probe:
        return probe

    return ModelHostTest(opener, clock=lambda: clock_at)


def test_the_daily_retest_keeps_our_imported_host_allowed_and_then_the_7_day_rule_applies(
    test_db: ScratchDb,
) -> None:
    assert _import(test_db)
    routes = within(test_db, lambda db: read_routes(db, TENANT))
    assert routes is not None
    assert routes.chat is not None
    assert data_allowed(routes.chat, "customer_data", now=NOW)  # untested import: today's trust
    probe = Probe()
    assert within(test_db, lambda db: retest_hosts(db, TENANT, _tester(probe), now=NOW)) == 1
    (row,) = _hosts(test_db)
    assert (row.verdict, row.tested_at, row.answered_model, row.embed_dims) == (PASSED, NOW, "gemma-4", 768)
    tested = host_from_row(row)
    assert data_allowed(tested, "customer_data", now=NOW + timedelta(days=6))
    assert not data_allowed(tested, "customer_data", now=NOW + timedelta(days=8))  # stale: fails closed
    # Within the day, the next round leaves it alone.
    assert (
        within(test_db, lambda db: retest_hosts(db, TENANT, _tester(probe), now=NOW + timedelta(hours=1)))
        == 0
    )


def test_a_refused_retest_turns_the_import_exception_off(test_db: ScratchDb) -> None:
    assert _import(test_db)
    within(test_db, lambda db: retest_hosts(db, TENANT, _tester(Probe(context=4096)), now=NOW))
    (row,) = _hosts(test_db)
    assert row.verdict == REFUSED_SMALL_CONTEXT
    assert not data_allowed(host_from_row(row), "customer_data", now=NOW)


def test_record_test_keeps_a_report_through_the_policy(test_db: ScratchDb) -> None:
    host_id = _add(test_db)
    (row,) = _hosts(test_db)
    host = host_from_row(row)
    report = HostTestReport(host.label, host.host, PASSED, "done", context_tokens=32768, tested_at=NOW)
    assert within(test_db, lambda db: record_test(db, TENANT, host, report))
    (after,) = _hosts(test_db)
    assert (after.host_id, after.verdict, after.context_tokens) == (host_id, PASSED, 32768)


# ---------------------------------------------------------------- the command line, by label


async def _loopback(host: str) -> Sequence[str]:
    return ["127.0.0.1"]


def _laptop_model(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/props":
        return httpx.Response(200, json={"default_generation_settings": {"n_ctx": 16384}})
    if path == "/v1/chat/completions":
        return httpx.Response(200, json={"model": "gemma", "choices": [{"message": {"content": "ready"}}]})
    if path == "/v1/embeddings":
        return httpx.Response(200, json={"data": [{"embedding": [0.0] * 768}]})
    return httpx.Response(404)


def _check_label(test_db: ScratchDb, label: str) -> tuple[HostTestReport, bool] | None:
    return run(
        model_check.check_label(
            SecretStr(test_db.app_url),
            None,  # the laptop's own model names no slot, so no vault is needed
            label,
            clock=lambda: NOW,
            transport=httpx.MockTransport(_laptop_model),
            resolver=_loopback,
            tenant_id=TENANT,
        )
    )


def test_model_check_tests_a_saved_host_by_label_and_keeps_its_result(test_db: ScratchDb) -> None:
    assert _import(test_db, LAPTOP, private=True, search=False)
    found = _check_label(test_db, "local-gemma")
    assert found is not None
    report, kept = found
    assert (report.verdict, kept, report.context_tokens) == (PASSED, True, 16384)
    (row,) = _hosts(test_db)
    assert (row.verdict, row.answered_model) == (PASSED, "gemma")


def test_model_check_says_when_no_host_has_the_label(test_db: ScratchDb) -> None:
    assert _import(test_db, LAPTOP, private=True, search=False)
    assert _check_label(test_db, "nobody") is None
