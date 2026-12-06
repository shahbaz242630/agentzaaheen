"""The one-time import of ``--model-url``: its row is exactly today's flags (ADR-046 slice 1, parity).

Today the dashboard decides with ``_our_server`` (folder passages, ``folder.search`` and SearXNG only
for our own server through the tunnel) and ``model_reach`` (the key and Cloudflare's token only over
https). The imported row must say the same: trust, uses, jobs, auth and the address the client calls.
The database is faked here; the real one is in ``tests/integration/test_model_hosts.py``.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from agentzaaheen.core.net import SERVER_MODEL_HOST, check_model_url
from agentzaaheen.core.policy import HostSummary, first_host
from agentzaaheen.core.policy.model_hosts import ACCESS_REF, IMPORT_LABEL, IMPORT_UPSTREAM, IMPORTER, KEY_REF
from agentzaaheen.core.store import Database, StoreError, StoreErrorCode
from tests.unit.test_log_door_lines import lines
from tools import dashboard, dashboard_models
from tools.dashboard_models import LaptopModelHosts, clean_model_url, import_model_url

NOW = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
TENANT = uuid4()
WORKSPACE = uuid4()
PRETEND_DB = SecretStr("postgresql://pretend@127.0.0.1:1/none")
OUR_SERVER = f"https://{SERVER_MODEL_HOST}"
LAPTOP = "http://127.0.0.1:8766"
ELSEWHERE = "https://models.example.com"  # an https host that is not our server


def _today(model_url: str, *, key_saved: bool, access_saved: bool) -> dict[str, Any]:
    """What today's code does with ``model_url``, read from the dashboard's own functions."""
    switches = SimpleNamespace(server_token=object(), model_key=object())
    hosts, access, key = dashboard.model_reach(model_url, switches)  # type: ignore[arg-type]  # only two fields
    ours = dashboard._our_server(model_url)
    carries_key = key is not None and key_saved
    return {
        "private": ours or urlsplit(model_url).hostname == "127.0.0.1",  # the folder gates' rule; loopback
        "search": ours,  # OurSearch is built only for our server
        "key": carries_key,
        "access": access is not None and carries_key and access_saved,
        "called": check_model_url(model_url, hosts) if ours or not hosts else None,
    }


def _imported(model_url: str, *, key_saved: bool, access_saved: bool) -> tuple[Any, tuple[str, ...]]:
    """The row the importer writes for ``model_url``, through the dashboard's own wiring."""
    caught: dict[str, Any] = {}

    async def fake_import(_db: object, tenant: UUID, workspace: UUID, base: str, **flags: Any) -> bool:
        caught.update(tenant=tenant, workspace=workspace, base=base, **flags)
        return True

    async def fake_open(_settings: object) -> SimpleNamespace:
        async def close() -> None:
            return None

        return SimpleNamespace(close=close)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(dashboard_models, "import_model_host", fake_import)
        patch.setattr(Database, "open", fake_open)
        assert import_model_url(
            PRETEND_DB,
            TENANT,
            WORKSPACE,
            model_url,
            our_server=dashboard._our_server(model_url),
            clock=lambda: NOW,
        )
    assert (caught["tenant"], caught["workspace"], caught["now"]) == (TENANT, WORKSPACE, NOW)
    return first_host(
        caught["base"],
        private=caught["private"],
        search=caught["search"],
        key_saved=key_saved,
        access_saved=access_saved,
        now=NOW,
    )


@pytest.mark.parametrize("model_url", [OUR_SERVER, LAPTOP, ELSEWHERE])
@pytest.mark.parametrize(
    ("key_saved", "access_saved"), [(True, True), (True, False), (False, True), (False, False)]
)
def test_the_imported_row_says_exactly_what_today_s_flags_do(
    model_url: str, key_saved: bool, access_saved: bool
) -> None:
    today = _today(model_url, key_saved=key_saved, access_saved=access_saved)
    row, jobs = _imported(model_url, key_saved=key_saved, access_saved=access_saved)
    assert row.trust == ("private" if today["private"] else "cloud")
    assert ("search" in row.uses) is today["search"]
    assert ("search" in jobs) is today["search"]
    assert row.uses >= {"chat", "embed"}
    assert jobs[:3] == ("level2", "level2b", "embed")
    assert (row.key_ref is not None) is today["key"]
    assert (row.access_ref is not None) is today["access"]
    assert row.auth == ("bearer_access" if today["access"] else "bearer" if today["key"] else "none")
    if today["called"] is not None:
        assert row.base_url == today["called"]  # the very address the model client calls today
    assert (row.label, row.kind, row.upstream_model, row.changed_by) == (
        IMPORT_LABEL,
        "openai_compatible",
        IMPORT_UPSTREAM,
        IMPORTER,
    )
    assert row.step_up_at is None  # nobody signed an import
    assert (row.changed_at, row.created_at) == (NOW, NOW)


def test_our_server_is_private_answers_search_and_names_both_vault_slots() -> None:
    row, jobs = _imported(OUR_SERVER, key_saved=True, access_saved=True)
    assert (row.base_url, row.trust, row.auth) == (OUR_SERVER, "private", "bearer_access")
    assert row.uses == {"chat", "embed", "search"}
    assert jobs == ("level2", "level2b", "embed", "search")
    assert (row.key_ref, row.access_ref) == (KEY_REF, ACCESS_REF)
    assert (KEY_REF, ACCESS_REF) == ("server_model/api_key", "cloudflare_access/service_token")


def test_the_laptop_s_own_model_is_private_carries_no_key_and_does_not_search() -> None:
    row, jobs = _imported(LAPTOP, key_saved=True, access_saved=True)
    assert (row.base_url, row.trust, row.auth, row.key_ref, row.access_ref) == (
        LAPTOP,
        "private",
        "none",
        None,
        None,
    )
    assert row.uses == {"chat", "embed"}
    assert jobs == ("level2", "level2b", "embed")


def test_any_other_https_host_is_cloud() -> None:
    row, _ = _imported(ELSEWHERE, key_saved=False, access_saved=False)
    assert (row.base_url, row.trust, row.auth) == (ELSEWHERE, "cloud", "none")
    assert "search" not in row.uses


def test_a_given_host_id_is_kept() -> None:
    wanted = uuid4()
    row, _ = first_host(
        LAPTOP, private=True, search=False, key_saved=False, access_saved=False, now=NOW, host_id=wanted
    )
    assert row.host_id == wanted


# --- the address --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "cleaned"),
    [
        (f"{OUR_SERVER}/", OUR_SERVER),
        (f"https://{SERVER_MODEL_HOST.upper()}", OUR_SERVER),
        ("http://127.0.0.1:8766/", LAPTOP),
        (ELSEWHERE, ELSEWHERE),
    ],
)
def test_the_address_is_cleaned_as_the_model_client_cleans_it(given: str, cleaned: str) -> None:
    assert clean_model_url(given) == cleaned


@pytest.mark.parametrize(
    "refused",
    [
        "https://user:secret@models.example.com",  # credentials never go in an address
        "https://models.example.com/v1",  # a path
        "https://models.example.com:8443",  # not the default https port
        "http://models.example.com:8080",  # plain http that is not the laptop
        "http://localhost:8766",
        "ftp://models.example.com",
        "https://203.0.113.7",  # an ip literal
        "https://models.example.com:notaport",
        "",
    ],
)
def test_an_address_the_model_client_refuses_is_not_imported(refused: str) -> None:
    assert clean_model_url(refused) is None


# --- the wiring ---------------------------------------------------------------------------------


def test_nothing_is_imported_without_a_database_or_an_address(capsys: pytest.CaptureFixture[str]) -> None:
    for url, model_url in ((None, OUR_SERVER), (PRETEND_DB, None), (PRETEND_DB, "")):
        assert not import_model_url(url, TENANT, WORKSPACE, model_url, our_server=False, clock=lambda: NOW)
    assert lines(capsys, "model_host_import_skipped") == []


def test_a_refused_address_is_said_and_skipped(capsys: pytest.CaptureFixture[str]) -> None:
    assert not import_model_url(
        PRETEND_DB, TENANT, WORKSPACE, "https://models.example.com/v1", our_server=False, clock=lambda: NOW
    )
    (line,) = lines(capsys, "model_host_import_skipped")
    assert line["reason"] == "the model client does not accept that address"
    assert "/v1" not in str(line)


def test_a_database_that_cannot_be_used_is_said_and_the_start_goes_on(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def refused(_settings: object) -> None:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    monkeypatch.setattr(Database, "open", refused)
    assert not import_model_url(PRETEND_DB, TENANT, WORKSPACE, LAPTOP, our_server=False, clock=lambda: NOW)
    (line,) = lines(capsys, "model_host_import_skipped")
    assert line["reason"] == "the laptop database could not be used (store.unavailable)"
    assert "pretend" not in str(line)


def test_the_route_s_view_reads_through_the_switches() -> None:
    summary = HostSummary(
        "local-gemma", "openai_compatible", "h", "private", ("chat",), (), None, None, None, None
    )

    class Switches:
        async def model_hosts(self) -> list[HostSummary]:
            return [summary]

    assert asyncio.run(LaptopModelHosts(Switches()).read()) == [summary]  # type: ignore[arg-type]  # a stand-in
