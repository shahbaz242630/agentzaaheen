"""The self-host bundle's backups (ADR-044): dump + app data into one age file, and back, safely."""

from __future__ import annotations

import io
import json
import os
import tarfile
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import IO, Any

import pytest

from agentzaaheen.core.store.migrations import MIGRATIONS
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
    assert manifest == {
        "format": 1,
        "made_at": NOW.isoformat(),
        "app_version": bundle_backup.app_version(),
        "schema_version": bundle_backup.schema_version(),  # a running app has applied all its migrations
        "parts": ["db.dump", "data"],
    }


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


# ---------------------------------------------------------------- ADR-047 slice 2: config and versions


def test_the_config_folder_survives_a_backup_and_a_restore(world: tuple[Path, Path], tmp_path: Path) -> None:
    data, work = world
    config = data / "config"
    (config / "briefs").mkdir(parents=True)
    (config / "uptime.yaml").write_text("made-up: {}\n", encoding="utf-8")
    (config / "model-hosts.yaml").write_text("chat: http://model:8080\n", encoding="utf-8")
    (config / "briefs" / "a-project.md").write_text("a made-up brief\n", encoding="utf-8")
    made_backup(data, work).rename(work / "restore.age")
    unpack(work, run=FakeAge)
    fresh = tmp_path / "fresh"
    (fresh / "config").mkdir(parents=True)  # a new install's empty config folder
    put_data(fresh, work)
    assert (fresh / "config" / "uptime.yaml").read_text(encoding="utf-8") == "made-up: {}\n"
    assert (fresh / "config" / "model-hosts.yaml").read_text(encoding="utf-8") == "chat: http://model:8080\n"
    assert (fresh / "config" / "briefs" / "a-project.md").read_text(encoding="utf-8") == "a made-up brief\n"


def test_the_backup_records_the_database_version_it_was_given(world: tuple[Path, Path]) -> None:
    data, work = world
    dumped(work)
    sealed = pack(data, work, run=FakeAge, now=NOW, schema=42, app="1.2.3")
    with tarfile.open(sealed) as tar:
        manifest = json.loads(tar.extractfile("manifest.json").read())  # type: ignore[union-attr]
    assert (manifest["app_version"], manifest["schema_version"]) == ("1.2.3", 42)


def test_the_app_version_is_the_release_number_else_the_package(monkeypatch: pytest.MonkeyPatch) -> None:
    assert bundle_backup.app_version({"AGENTZAAHEEN_VERSION": " 1.4.0 "}) == "1.4.0"
    assert bundle_backup.app_version({}) == version("agentzaaheen")
    monkeypatch.setenv("AGENTZAAHEEN_VERSION", "2.0.0")
    assert bundle_backup.app_version() == "2.0.0"

    def not_installed(_name: str) -> str:
        raise PackageNotFoundError

    monkeypatch.setattr(bundle_backup, "version", not_installed)
    assert bundle_backup.app_version({}) == "unknown"


def test_the_installed_database_version_is_the_latest_migration() -> None:
    assert bundle_backup.schema_version() == max(m.version for m in MIGRATIONS)


@pytest.mark.parametrize("text", ["", "  ", "ERROR: no table", "-1", "4.5"])
def test_a_database_version_that_is_not_a_number_stops_the_backup(text: str) -> None:
    with pytest.raises(BackupError, match="database's version could not be read"):
        bundle_backup.read_schema(text)


def test_the_database_version_is_read_with_its_line_end() -> None:
    assert bundle_backup.read_schema("55\n") == 55


@pytest.mark.parametrize(
    ("made_by", "schema"),
    [
        ("1.2.3", 56),  # a migration this app lacks
        ("1.3.0", 55),  # a later release, same database
        ("unknown", 56),  # no release number: the database version still decides
    ],
)
def test_a_backup_from_a_newer_app_is_refused_and_names_the_version(made_by: str, schema: int) -> None:
    manifest = {"format": 1, "app_version": made_by, "schema_version": schema}
    with pytest.raises(BackupError, match="newer Agent Zaaheen") as raised:
        bundle_backup.compare_versions(manifest, "1.2.3", 55)
    named = f"version {made_by} or newer" if made_by != "unknown" else "the newest version"
    assert f"Install {named} first" in str(raised.value)
    assert "Nothing was changed" in str(raised.value)


@pytest.mark.parametrize(
    ("made_by", "schema"),
    [
        ("1.2.3", 54),  # an older database: the migrations bring it up
        ("1.1.0", 55),  # an older release, same database
        ("0.0.1", 50),
    ],
)
def test_a_backup_from_an_older_app_is_restored_with_a_note(made_by: str, schema: int) -> None:
    manifest = {"format": 1, "app_version": made_by, "schema_version": schema}
    note = bundle_backup.compare_versions(manifest, "1.2.3", 55)
    assert note is not None
    assert "older Agent Zaaheen" in note
    assert "brought up to date" in note


def test_a_backup_from_the_same_app_needs_no_note() -> None:
    manifest = {"format": 1, "app_version": "1.2.3", "schema_version": 55}
    assert bundle_backup.compare_versions(manifest, "1.2.3", 55) is None
    assert bundle_backup.compare_versions({**manifest, "app_version": "a-dev-build"}, "1.2.3", 55) is None


@pytest.mark.parametrize("schema", [None, "55", True])
def test_a_backup_from_before_versions_were_recorded_counts_as_older(schema: object) -> None:
    manifest = {"format": 1} if schema is None else {"format": 1, "schema_version": schema}
    note = bundle_backup.compare_versions(manifest, "1.2.3", 55)
    assert note is not None
    assert "before backups recorded their version" in note


def test_restoring_a_newer_backup_stops_before_anything_is_replaced(world: tuple[Path, Path]) -> None:
    data, work = world
    dumped(work)
    pack(data, work, run=FakeAge, now=NOW, schema=99, app="9.0.0").rename(work / "restore.age")
    with pytest.raises(BackupError, match="newer Agent Zaaheen"):
        unpack(work, run=FakeAge, app="1.0.0", schema=55)
    assert (data / "keys" / "vault.key").read_text(encoding="ascii") == "vault-1:made-up-here\n"


def test_restoring_an_older_backup_says_so_and_goes_on(
    world: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    data, work = world
    dumped(work)
    pack(data, work, run=FakeAge, now=NOW, schema=50, app="1.0.0").rename(work / "restore.age")
    opened = unpack(work, run=FakeAge, app="1.0.0", schema=55)
    assert (opened / "db.dump").is_file()
    err = capsys.readouterr().err
    assert "backup: note: this backup was made by an older Agent Zaaheen" in err
    assert "database version 50" in err


def test_the_command_line_hands_the_database_version_to_pack(
    world: tuple[Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    data, work = world
    seen: dict[str, Any] = {}

    def fake_pack(_data: Path, _work: Path, **kwargs: Any) -> Path:
        seen.update(kwargs)
        sealed = work / "backup.age"
        sealed.write_bytes(b"x")
        return sealed

    monkeypatch.setattr(bundle_backup, "pack", fake_pack)
    assert bundle_backup.main(["pack", "--schema", "55\n"], data=data, work=work) == 0
    assert seen == {"schema": 55}
    assert bundle_backup.main(["pack"], data=data, work=work) == 0
    assert seen == {"schema": None}
    capsys.readouterr()
    assert bundle_backup.main(["pack", "--schema", ""], data=data, work=work) == 1
    assert "stopped: the database's version could not be read" in capsys.readouterr().err


# ---- nightly backups without a person (ADR-047 slice 4) --------------------------------------------

PUBLIC = "age1" + "q" * 58  # made up here: the shape of an age public key
PRIVATE = "AGE-SECRET-KEY-1" + "Q" * 58  # made up here: the shape of an age private key
# Split so no secret scanner mistakes these test lines for a real key.
SSH_BEGIN = "-----BEGIN OPENSSH " + "PRIVATE KEY-----"
SSH_END = "-----END OPENSSH " + "PRIVATE KEY-----"


def with_recipient(data: Path, text: str) -> Path:
    (data / "config").mkdir(exist_ok=True)
    path = data / "config" / "backup-recipient.txt"
    path.write_text(text, encoding="utf-8")
    return path


def test_with_a_public_key_age_seals_to_it_and_asks_for_no_passphrase(world: tuple[Path, Path]) -> None:
    data, work = world
    recipient = with_recipient(data, f"# the owner's backup key\n{PUBLIC}\n")
    calls: list[list[str]] = []

    def run(argv: list[str], **kwargs: Any) -> FakeAge:
        calls.append(argv)
        return FakeAge(argv, **kwargs)

    dumped(work)
    pack(data, work, run=run, now=NOW)
    assert calls == [["age", "--recipients-file", str(recipient), "--output", str(work / "backup.age")]]
    with tarfile.open(work / "backup.age") as tar:  # the key file travels with the backup (a move keeps it)
        assert "data/config/backup-recipient.txt" in tar.getnames()


def test_a_public_key_that_age_refuses_names_the_key(world: tuple[Path, Path]) -> None:
    data, work = world
    with_recipient(data, PUBLIC)
    dumped(work)
    with pytest.raises(BackupError, match="is the public key right"):
        pack(data, work, run=lambda argv, **kw: FakeAge(argv, refuse=True, **kw), now=NOW)


@pytest.mark.parametrize("text", [f"{PUBLIC}\n{PRIVATE}\n", f"# {PRIVATE}\n", SSH_BEGIN + "\n"])
def test_a_private_key_on_the_box_is_refused_and_nothing_is_sealed(
    world: tuple[Path, Path], text: str
) -> None:
    data, work = world
    with_recipient(data, text)
    dumped(work)
    with pytest.raises(BackupError, match="PRIVATE key"):
        pack(data, work, run=FakeAge, now=NOW)
    assert not (work / "backup.age").exists()


@pytest.mark.parametrize("text", ["", "# only a note\n", "not-a-key\n", f"{PUBLIC}\nsomething else\n"])
def test_a_recipient_file_without_a_public_key_is_refused(world: tuple[Path, Path], text: str) -> None:
    data, _ = world
    with_recipient(data, text)
    with pytest.raises(BackupError, match="does not hold an age public key"):
        bundle_backup.recipients(data)


def test_an_ssh_public_key_is_a_recipient_too(world: tuple[Path, Path]) -> None:
    data, _ = world
    path = with_recipient(data, "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAImadeuphere owner@laptop\n")
    assert bundle_backup.recipients(data) == path


def test_the_mode_says_key_or_passphrase(
    world: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    data, work = world
    assert bundle_backup.main(["mode"], data=data, work=work) == 0
    assert capsys.readouterr().out == "passphrase\n"
    with_recipient(data, PUBLIC)
    assert bundle_backup.main(["mode"], data=data, work=work) == 0
    assert capsys.readouterr().out == "key\n"
    with_recipient(data, PRIVATE)
    assert bundle_backup.main(["mode"], data=data, work=work) == 1
    said = capsys.readouterr()
    assert said.out == ""
    assert "PRIVATE key" in said.err
    assert PRIVATE not in said.err  # the key itself is never repeated


def test_the_pack_step_says_which_lock_it_uses(
    world: tuple[Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    data, work = world

    def fake_pack(_data: Path, _work: Path, **_: Any) -> Path:
        sealed = work / "backup.age"
        sealed.write_bytes(b"x")
        return sealed

    monkeypatch.setattr(bundle_backup, "pack", fake_pack)
    with_recipient(data, PUBLIC)
    assert bundle_backup.main(["pack", "--schema", "55"], data=data, work=work) == 0
    assert "to the public key in config/backup-recipient.txt" in capsys.readouterr().err


def test_a_backup_sealed_to_a_key_opens_with_the_private_key_through_a_pipe(world: tuple[Path, Path]) -> None:
    data, work = world
    made_backup(data, work).rename(work / "restore.age")
    seen: dict[str, Any] = {}

    def run(argv: list[str], **kwargs: Any) -> FakeAge:
        fd = kwargs["pass_fds"][0]
        seen["argv"], seen["key"] = argv, os.read(fd, 4096)
        return FakeAge(argv, **kwargs)

    key = f"# created: made up here\n{PRIVATE}\n".encode()
    opened = unpack(work, run=run, identity=key)
    assert (opened / "db.dump").read_bytes() == DUMP
    assert seen["key"] == key  # age read it from the pipe ...
    assert seen["argv"][:3] == ["age", "--decrypt", "--identity"]
    assert seen["argv"][3].startswith("/dev/fd/")
    every_file = [p for p in work.rglob("*") if p.is_file()]
    assert all(PRIVATE.encode() not in p.read_bytes() for p in every_file)  # ... and it is in no file


def test_the_wrong_private_key_restores_nothing_and_says_so(world: tuple[Path, Path]) -> None:
    data, work = world
    made_backup(data, work).rename(work / "restore.age")
    with pytest.raises(BackupError, match="not sealed to that private key"):
        unpack(work, run=lambda argv, **kw: FakeAge(argv, refuse=True, **kw), identity=PRIVATE.encode())
    assert (work / "restore.age").exists()  # kept: the restore stops here and the script cleans up


@pytest.mark.parametrize(
    ("text", "why"),
    [
        (b"", "the key file was empty"),
        (b"  \n", "the key file was empty"),
        (b"x" * (16 * 1024 + 1), "far too big"),
        (b"age-encryption.org/v1\n-> scrypt made up\n", "locked with its own passphrase"),
    ],
)
def test_a_key_file_that_cannot_be_used_is_refused(text: bytes, why: str) -> None:
    with pytest.raises(BackupError, match=why):
        bundle_backup.read_identity(text)


def test_an_ssh_private_key_is_a_key_file_too() -> None:
    key = f"{SSH_BEGIN}\nmadeuphere\n{SSH_END}\n".encode()
    assert bundle_backup.read_identity(key) == key


def test_the_unpack_step_reads_the_private_key_from_standard_input(
    world: tuple[Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, work = world
    calls: list[dict[str, Any]] = []

    def fake_unpack(_work: Path, **kwargs: Any) -> Path:
        calls.append(kwargs)
        return work

    monkeypatch.setattr(bundle_backup, "unpack", fake_unpack)
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(PRIVATE.encode())))
    assert bundle_backup.main(["unpack", "--identity-stdin"], work=work) == 0
    assert "with the private key given" in capsys.readouterr().err
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b"")))
    assert bundle_backup.main(["unpack", "--identity-stdin"], work=work) == 1
    assert "no private key was given" in capsys.readouterr().err
    assert bundle_backup.main(["unpack"], work=work) == 0
    assert "asks for the backup passphrase" in capsys.readouterr().err
    assert calls == [{"identity": PRIVATE.encode()}, {}]


def test_the_prune_plan_names_only_the_backups_the_rule_lets_go(
    world: tuple[Path, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    data, work = world
    names = [f"agentzaaheen-backup-2026-01-{day:02d}-030000.age" for day in range(1, 11)]
    monkeypatch.setattr(
        "sys.stdin", io.StringIO("\n".join([*names, "agentzaaheen-backup.log", "notes.txt", ""]))
    )
    assert bundle_backup.main(["prune-plan"], data=data, work=work) == 0
    # The 7 newest days stay (4-10); day 4 is also week 1's newest, day 10 January's: 1-3 go.
    assert capsys.readouterr().out.splitlines() == names[:3]


def test_seal_waits_for_age_whatever_happens_while_writing(tmp_path: Path) -> None:
    target = tmp_path / "sealed.age"
    started: list[FakeAge] = []
    waited: list[bool] = []

    class Waiting(FakeAge):
        def wait(self) -> int:
            waited.append(True)
            return super().wait()

    def run(argv: list[str], **kwargs: Any) -> FakeAge:
        started.append(Waiting(argv, refuse=True, **kwargs))
        return started[-1]

    def stops_early(out: IO[bytes]) -> None:
        raise BrokenPipeError  # age ended before the tar was written

    with pytest.raises(BackupError, match="is the public key right"):
        bundle_backup.seal(target, tmp_path / "key.pub", stops_early, run=run)

    def fails(out: IO[bytes]) -> None:
        raise OSError("a file could not be read")

    with pytest.raises(OSError, match="could not be read"):
        bundle_backup.seal(target, None, fails, run=run)
    assert waited == [True, True]  # age is never left behind
