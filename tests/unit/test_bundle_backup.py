"""The self-host bundle's backups (ADR-044): dump + app data into one age file, and back, safely."""

from __future__ import annotations

import io
import json
import os
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

import pytest

from tools import bundle_backup
from tools.bundle_backup import BackupError, check_opened, clean, pack, put_data, take_backup, unpack

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
DUMP = b"PGDMP made up here " * 1000


class FakeAge:
    """Stands in for ``age``: 'seals' by copying, 'opens' by reading the file back; may refuse."""

    def __init__(self, argv: list[str], *, refuse: bool = False, **_: Any) -> None:
        self.argv = argv
        self.refuse = refuse
        self.stdin: IO[bytes] | None = None
        self.stdout: IO[bytes] | None = None
        if "--output" in argv:
            self.stdin = Path(argv[argv.index("--output") + 1]).open("wb")  # noqa: SIM115
        else:
            self.stdout = Path(argv[-1]).open("rb")  # noqa: SIM115

    def wait(self) -> int:
        return 1 if self.refuse else 0


@pytest.fixture
def world(tmp_path: Path) -> tuple[Path, Path]:
    data, work = tmp_path / "data", tmp_path / "work"
    (data / "keys").mkdir(parents=True)
    (data / "logs").mkdir()
    (data / "keys" / "vault.key").write_text("vault-1:made-up-here\n", encoding="ascii")
    (data / "logs" / "2026-01-01.log").write_text("a log line\n", encoding="utf-8")
    work.mkdir()
    return data, work


def dumped(work: Path) -> None:
    """What pg_dump, run inside the db container, leaves in the shared work folder."""
    (work / "db.dump").write_bytes(DUMP)


def made_backup(data: Path, work: Path) -> Path:
    dumped(work)
    return pack(data, work, run=FakeAge, now=NOW)


def test_a_backup_holds_the_manifest_the_dump_and_the_app_data(world: tuple[Path, Path]) -> None:
    data, work = world
    sealed = made_backup(data, work)
    assert sealed == work / "backup.age"
    assert not (work / "db.dump").exists()  # the plain dump is gone once sealed
    with tarfile.open(sealed) as tar:
        names = tar.getnames()
        manifest = json.loads(tar.extractfile("manifest.json").read())  # type: ignore[union-attr]
    assert names[:2] == ["manifest.json", "db.dump"]
    assert "data/keys/vault.key" in names
    assert "data/logs/2026-01-01.log" in names
    assert manifest == {"format": 1, "made_at": NOW.isoformat(), "parts": ["db.dump", "data"]}


def test_age_is_asked_for_a_passphrase_and_never_given_one(world: tuple[Path, Path]) -> None:
    data, work = world
    calls: list[list[str]] = []

    def run(argv: list[str], **kwargs: Any) -> FakeAge:
        calls.append(argv)
        return FakeAge(argv, **kwargs)

    dumped(work)
    pack(data, work, run=run, now=NOW)
    assert calls == [["age", "--passphrase", "--output", str(work / "backup.age")]]


def test_the_backup_file_is_received_privately_and_an_empty_one_is_refused(world: tuple[Path, Path]) -> None:
    _, work = world
    assert take_backup(io.BytesIO(DUMP), work) == len(DUMP)
    assert (work / "restore.age").read_bytes() == DUMP
    if os.name == "posix":
        assert (work / "restore.age").stat().st_mode & 0o777 == 0o600
    with pytest.raises(BackupError, match="empty"):
        take_backup(io.BytesIO(b""), work)


def test_no_dump_or_an_empty_one_means_nothing_is_sealed(world: tuple[Path, Path]) -> None:
    data, work = world
    with pytest.raises(BackupError, match="no database dump"):
        pack(data, work, run=FakeAge)
    (work / "db.dump").write_bytes(b"")  # pg_dump stopped before writing anything
    with pytest.raises(BackupError, match="no database dump"):
        pack(data, work, run=FakeAge)
    assert not (work / "backup.age").exists()


def test_a_refused_passphrase_stops_the_backup(world: tuple[Path, Path]) -> None:
    data, work = world
    dumped(work)
    with pytest.raises(BackupError, match="did not seal"):
        pack(data, work, run=lambda argv, **kw: FakeAge(argv, refuse=True, **kw), now=NOW)


def test_a_backup_restores_the_dump_and_the_app_data(world: tuple[Path, Path], tmp_path: Path) -> None:
    data, work = world
    sealed = made_backup(data, work)
    sealed.rename(work / "restore.age")
    opened = unpack(work, run=FakeAge)
    assert not (work / "restore.age").exists()
    assert (opened / "db.dump").read_bytes() == DUMP  # where pg_restore, inside db, reads it
    # A fresh install: its own new vault key and nothing else, all replaced by the backup's.
    fresh = tmp_path / "fresh"
    (fresh / "keys").mkdir(parents=True)
    (fresh / "keys" / "vault.key").write_text("vault-1:the-fresh-one\n", encoding="ascii")
    (fresh / "stray.txt").write_text("x", encoding="utf-8")
    assert put_data(fresh, work) == 2
    assert (fresh / "keys" / "vault.key").read_text(encoding="ascii") == "vault-1:made-up-here\n"
    assert (fresh / "logs" / "2026-01-01.log").is_file()
    assert not (fresh / "stray.txt").exists()
    # A restored copy starts in standby (ADR-047): no mail read, nothing sent, until the owner goes live.
    assert "reads no mailbox" in (fresh / "standby").read_text(encoding="utf-8")
    if os.name == "posix":
        assert (fresh / "keys" / "vault.key").stat().st_mode & 0o777 == 0o600
        assert (fresh / "keys").stat().st_mode & 0o777 == 0o700
    assert opened == work / "restore"
    clean(work)
    assert list(work.iterdir()) == []


def test_a_wrong_passphrase_restores_nothing(world: tuple[Path, Path]) -> None:
    data, work = world
    made_backup(data, work).rename(work / "restore.age")
    with pytest.raises(BackupError, match="passphrase is wrong"):
        unpack(work, run=lambda argv, **kw: FakeAge(argv, refuse=True, **kw))


def test_a_wrong_passphrase_is_named_even_when_nothing_came_out(world: tuple[Path, Path]) -> None:
    _, work = world
    (work / "restore.age").write_bytes(b"")  # age refused: it wrote nothing for tar to read
    with pytest.raises(BackupError, match="passphrase is wrong"):
        unpack(work, run=lambda argv, **kw: FakeAge(argv, refuse=True, **kw))


def test_a_file_that_is_not_a_tar_is_refused(world: tuple[Path, Path]) -> None:
    _, work = world
    (work / "restore.age").write_bytes(b"not a backup at all" * 100)
    with pytest.raises(BackupError, match="damaged"):
        unpack(work, run=FakeAge)


def test_a_backup_that_reaches_outside_its_folder_is_refused(world: tuple[Path, Path]) -> None:
    _, work = world
    with tarfile.open(work / "restore.age", "w") as tar:
        info = tarfile.TarInfo("../escaped.txt")
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))
    with pytest.raises(BackupError, match="damaged"):
        unpack(work, run=FakeAge)
    assert not (work / "escaped.txt").exists()


def test_a_tar_that_is_not_ours_is_refused(world: tuple[Path, Path], tmp_path: Path) -> None:
    opened = tmp_path / "opened"
    opened.mkdir()
    with pytest.raises(BackupError, match="manifest"):
        check_opened(opened)
    (opened / "manifest.json").write_text('{"format": 99}', encoding="utf-8")
    with pytest.raises(BackupError, match="cannot read"):
        check_opened(opened)
    (opened / "manifest.json").write_text('{"format": 1}', encoding="utf-8")
    with pytest.raises(BackupError, match="missing"):
        check_opened(opened)


def test_steps_with_nothing_to_work_on_say_so(world: tuple[Path, Path]) -> None:
    data, work = world
    with pytest.raises(BackupError, match="no backup file"):
        unpack(work, run=FakeAge)
    with pytest.raises(BackupError, match="no opened app data"):
        put_data(data, work)
    clean(work / "missing")  # nothing there: nothing to do


def test_the_command_line_says_what_happened(
    world: tuple[Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    data, work = world
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(DUMP)))
    assert bundle_backup.main(["take-backup"], data=data, work=work) == 0
    assert "received the backup file" in capsys.readouterr().err
    assert bundle_backup.main(["put-data"], data=data, work=work) == 1
    assert "stopped: there is no opened app data" in capsys.readouterr().err
    assert bundle_backup.main(["clean"], data=data, work=work) == 0
    assert list(work.iterdir()) == []


def test_putting_the_data_back_says_the_copy_starts_in_standby(
    world: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    data, work = world
    made_backup(data, work).rename(work / "restore.age")
    unpack(work, run=FakeAge)
    assert bundle_backup.main(["put-data"], data=data, work=work) == 0
    said = capsys.readouterr().err
    assert "put back the app data" in said
    assert "starts in standby" in said
    assert (data / "standby").is_file()
