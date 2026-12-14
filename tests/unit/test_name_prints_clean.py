"""The server's clean-up of the customer-name list, without a database: how it starts and how it stops.

The removal itself runs against the real database in ``tests/integration/test_name_prints_clean.py``.
Here: no name key, no laptop database, the bundle's secret missing, a database that fails, and the
bundle's own address and key file (inside the app container) are each said in plain words.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from pydantic import SecretStr

from agentzaaheen.core.store import StoreError, StoreErrorCode
from tools import name_prints_clean as cli
from tools.name_prints import make_key


async def _not_running() -> SecretStr | None:
    return None


def _key(tmp_path: Path) -> list[str]:
    assert make_key(tmp_path / "names.key")
    return ["--names-key", str(tmp_path / "names.key")]


def test_without_a_name_key_nothing_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    missing = ["--automated-senders", "--names-key", str(tmp_path / "none.key")]
    assert cli.main(missing, prepare=_not_running) == 1
    assert "no usable name key" in capsys.readouterr().out


def test_without_the_laptop_database_nothing_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--automated-senders", *_key(tmp_path)], prepare=_not_running) == 1
    assert "laptop database is not running" in capsys.readouterr().out


def test_a_database_that_fails_is_said_and_nothing_is_removed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    async def failing() -> SecretStr | None:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    assert cli.main(["--automated-senders", *_key(tmp_path)], prepare=failing) == 1
    assert "could not be used (store.unavailable); nothing was removed" in capsys.readouterr().out


def test_in_the_bundle_the_secret_file_gives_the_database(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key = _key(tmp_path)
    argv = ["--bundle", "--names-from-stdin", *key]
    missing = tmp_path / "no-secret"
    assert cli.main(argv, environ={}, secret_file=missing, stdin=io.StringIO("Octohub\n")) == 1
    assert "not started" in capsys.readouterr().out

    secret = tmp_path / "db_password"
    secret.write_text("s3cret\n", encoding="utf-8")
    asked: list[str] = []

    async def set_up(admin: str) -> SecretStr:
        asked.append(admin)
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")

    assert cli.main(argv, environ={}, secret_file=secret, set_up=set_up, stdin=io.StringIO("Octohub\n")) == 1
    assert asked == ["postgresql://postgres:s3cret@db:5432/postgres"]
    assert "Octohub" not in capsys.readouterr().out


def test_in_the_bundle_the_key_is_the_app_datas_own(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.BUNDLE_KEY.as_posix() == "/data/keys/names.key"
    assert cli.main(["--bundle", "--automated-senders"], prepare=_not_running) == 1
    assert "/data/keys/names.key" in capsys.readouterr().out.replace("\\", "/")
