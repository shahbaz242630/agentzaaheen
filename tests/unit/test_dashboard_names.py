"""The laptop's side of the customer-name check (G24): the key file, connected sources, the daily fill.

The key file is made once and never overwritten; each project's connected Paddle and Stripe are read
for names only, with their vault key opened for that read; a key that will not open says so as a code;
the daily fill runs after a first wait and never stops on a failed round.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from agentzaaheen.core.sdk import SourceError
from agentzaaheen.core.store import ConnectionRow, Scoped
from agentzaaheen.core.vault import NamePrinter, VaultError, VaultErrorCode
from tests.unit.test_dashboard_model_hosts import run
from tests.unit.test_log_door_lines import lines
from tools import dashboard_names
from tools.dashboard_connections import Connectables
from tools.dashboard_names import KEY_UNOPENED, KeyFileOnDisk, NameRefresh, connected_feeds

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
TENANT = uuid4()
SHOP = uuid4()
FAKE_KEY = "fake-key-" + "d4" * 10  # built here, never a real key


def made_up(n: int) -> str:
    return "Zq" + "v" * n + "ra Plimbett"  # made-up names, built at run time


# --- the key file ---------------------------------------------------------------------------------


def test_the_key_file_is_made_once_and_never_overwritten(tmp_path: Path) -> None:
    path = tmp_path / "keys" / "names.key"
    file = KeyFileOnDisk(path)
    assert file.load() is None  # nothing there yet
    assert file.make() is True
    first = path.read_text(encoding="ascii")
    assert file.make() is False
    assert path.read_text(encoding="ascii") == first
    assert isinstance(file.load(), NamePrinter)


def test_a_key_file_that_cannot_be_used_or_made_is_none_not_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "names.key"
    path.write_text("not a key", encoding="ascii")
    assert KeyFileOnDisk(path).load() is None

    def refused(_path: Path) -> bool:
        raise PermissionError("read-only folder")

    monkeypatch.setattr(dashboard_names, "make_key", refused)
    assert KeyFileOnDisk(tmp_path / "other.key").make() is False


# --- connected sources ----------------------------------------------------------------------------


def row(connector: str, status: str = "live") -> ConnectionRow:
    return ConnectionRow(
        id=uuid4(),
        tenant_id=TENANT,
        project_id=SHOP,
        connector=connector,
        status=status,  # type: ignore[arg-type]
        settings={},
        connected_by="user:owner",
        connected_at=NOW,
        rotated_at=None,
        status_by="user:owner",
        status_at=NOW,
        last_probe_at=NOW,
        last_probe_codes=(),
        last_read_at=None,
        last_read_code=None,
        created_at=NOW,
        updated_at=NOW,
    )


class Reader:
    """A one-host read-only client: Paddle's and Stripe's customer pages, and what was asked."""

    def __init__(self, connector: str, asked: list[tuple[str, str]]) -> None:
        self.connector = connector
        self.asked = asked

    async def get_json(self, path: str, params: Mapping[str, str] | None = None) -> dict[str, Any]:
        self.asked.append((self.connector, path))
        if self.connector == "paddle":
            data = [{"id": "ctm_1", "name": made_up(1)}, {"id": "ctm_2", "name": None}]
            return {"data": data, "meta": {"pagination": {"has_more": False}}}
        return {
            "data": [{"id": "cus_1", "name": made_up(2)}, {"id": "cus_2", "name": " "}],
            "has_more": False,
        }


class FakeDb:
    def scoped(self, tenant_id: UUID, workspace_id: UUID | None = None) -> Scoped:
        return Scoped(self, tenant_id, workspace_id)  # type: ignore[arg-type]  # never connects


def wired(
    monkeypatch: pytest.MonkeyPatch, rows: list[ConnectionRow], *, opens: bool = True
) -> tuple[Any, list[tuple[str, str]], list[str]]:
    asked: list[tuple[str, str]] = []
    keys: list[str] = []

    class Rows:
        def __init__(self, scope: Scoped) -> None:
            assert scope.workspace_id == SHOP

        async def list_for_workspace(self) -> list[ConnectionRow]:
            return rows

    def client_for(found: Connectables, transport: object) -> Any:
        @contextlib.asynccontextmanager
        async def opened(connector: str, key: SecretStr) -> AsyncIterator[Reader]:
            keys.append(key.get_secret_value())
            yield Reader(connector, asked)

        return opened

    async def database() -> FakeDb:
        return FakeDb()

    async def open_key(connection: ConnectionRow) -> SecretStr:
        if not opens:
            raise VaultError(VaultErrorCode.TAMPERED, "the master key changed")
        return SecretStr(FAKE_KEY)

    monkeypatch.setattr(dashboard_names, "Connections", Rows)
    monkeypatch.setattr(dashboard_names, "reader_client", client_for)
    found = Connectables(plans={"paddle": object(), "stripe": object(), "github": object()})  # type: ignore[dict-item]
    feeds = connected_feeds(database, TENANT, found, open_key)  # type: ignore[arg-type]
    return feeds, asked, keys


def test_each_connected_paddle_and_stripe_is_read_for_names_only(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [row("paddle"), row("stripe", "failing"), row("github"), row("paddle", "disconnected")]
    feeds, asked, keys = wired(monkeypatch, rows)
    found = run(feeds(SHOP))
    assert [feed.source for feed in found] == ["paddle", "stripe"]
    assert [run(feed.customer_names()) for feed in found] == [[made_up(1)], [made_up(2)]]
    assert asked == [("paddle", "/customers"), ("stripe", "/v1/customers")]
    assert keys == [FAKE_KEY, FAKE_KEY]


def test_a_key_that_will_not_open_is_a_code_not_a_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    feeds, asked, _ = wired(monkeypatch, [row("stripe")], opens=False)
    (feed,) = run(feeds(SHOP))
    with pytest.raises(SourceError) as caught:
        run(feed.customer_names())
    assert caught.value.reason_code == KEY_UNOPENED
    assert asked == []


# --- the daily fill -------------------------------------------------------------------------------


def test_the_daily_fill_waits_then_runs_and_a_failed_round_is_only_said(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rounds: list[int] = []

    async def refresh() -> int:
        rounds.append(1)
        if len(rounds) == 1:
            raise RuntimeError("database away")
        return 2

    async def body() -> None:
        job = NameRefresh(refresh, first_after_s=0, every_s=0)
        await job.start()
        while len(rounds) < 3:
            await asyncio.sleep(0)
        await job.close()
        await NameRefresh(refresh).close()  # never started: nothing to stop

    run(body())
    assert len(rounds) >= 3
    (said, *_) = lines(capsys, "name_check_daily_failed")
    assert said["kind"] == "RuntimeError"
