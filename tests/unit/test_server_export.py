"""Our hand-made server as one bundle backup (ADR-047 slice 5c): restore.sh must take it unchanged."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tarfile
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import IO, Any

import pytest

from agentzaaheen.core.vault import Keyring, MasterKey, load_master_key
from tools import bundle_backup, dashboard_search, server_export
from tools.bundle_backup import BackupError
from tools.bundle_retention import NAME
from tools.server_export import Database, Sources, export, main

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
NAME_HERE = "agentzaaheen-backup-2026-01-02-030405.age"
DUMP = b"PGDMP made up here " * 500
PUBLIC = "age1" + "q" * 58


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


class FakeDocker:
    """Stands in for ``docker exec``: psql says the database version, pg_dump writes a dump."""

    def __init__(self, *, schema: bytes | None = None, dump: bytes = DUMP, fail: str = "") -> None:
        self.schema = schema if schema is not None else f"{bundle_backup.schema_version()}\n".encode()
        self.dump = dump
        self.fail = fail
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        self.calls.append(argv)
        program = argv[3]
        if program == self.fail:
            return subprocess.CompletedProcess(argv, 1, b"", b"line one\nconnection refused\n")
        if program == "psql":
            return subprocess.CompletedProcess(argv, 0, self.schema, b"")
        kwargs["stdout"].write(self.dump)
        return subprocess.CompletedProcess(argv, 0, None, b"")


@pytest.fixture
def server(tmp_path: Path) -> dict[str, Path]:
    """A made-up hand-made server: credentials, state, config, documents, logs, the key and a folder."""
    root = tmp_path / "server"
    creds, state, config, docs, logs = (root / n for n in ("creds", "state", "config", "docs-root", "logs"))
    for folder in (creds, state / "keys", state / "search", config / "briefs", docs / "docs", logs):
        folder.mkdir(parents=True)
    (creds / "vault_key").write_bytes(MasterKey.generate("vault-1").to_file_text().encode())
    (creds / "vault_key").chmod(0o600)  # systemd hands a credential over readable by its owner only
    (state / "keys" / "names.key").write_bytes(MasterKey.generate("names-1").to_file_text().encode())
    (state / "search" / "usage.json").write_text('{"month": "2026-01"}', encoding="utf-8")
    (config / "uptime.yaml").write_text("targets: []\n", encoding="utf-8")
    (config / "briefs" / "a.md").write_text("a made-up brief\n", encoding="utf-8")
    (docs / "docs" / "one.md").write_text("a made-up document\n", encoding="utf-8")
    (logs / "2026-01-01.log").write_text("a log line\n", encoding="utf-8")
    recipient = tmp_path / "backup.pub"
    recipient.write_text(f"# the public half\n{PUBLIC}\n", encoding="utf-8")
    dest, work = tmp_path / "dest", tmp_path / "work"
    dest.mkdir()
    work.mkdir()
    return {
        "creds": creds,
        "state": state,
        "config": config,
        "docs": docs,
        "logs": logs,
        "recipient": recipient,
        "dest": dest,
        "work": work,
    }


def sources(s: dict[str, Path]) -> Sources:
    return Sources(state=s["state"], config=s["config"], docs_root=s["docs"], logs=s["logs"])


def made(s: dict[str, Path], **kwargs: Any) -> Path:
    world: dict[str, Any] = {
        "credentials": s["creds"],
        "sources": sources(s),
        "work": s["work"],
        "run": FakeAge,
        "command": FakeDocker(),
        "now": NOW,
        "app": "1.2.3",
    }
    world.update(kwargs)
    return export(s["dest"], s["recipient"], **world)


def entries(sealed: Path) -> dict[str, tarfile.TarInfo]:
    with tarfile.open(sealed) as tar:
        return {info.name: info for info in tar.getmembers()}


def test_the_export_is_restored_by_the_bundles_own_restore_steps(
    server: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = made(server)
    assert target == server["dest"] / NAME_HERE
    assert NAME.match(target.name)  # the name retention and restore accept
    assert sorted(p.name for p in server["dest"].iterdir()) == [NAME_HERE]  # no .part left
    assert list(server["work"].iterdir()) == []  # the plain dump's private folder is gone
    # The bundle's restore: take the file in, open it (same version: no note), put the data back.
    bwork, bdata = tmp_path / "bundle-work", tmp_path / "bundle-data"
    bwork.mkdir()
    bdata.mkdir()
    shutil.copy(target, bwork / bundle_backup.INCOMING)
    capsys.readouterr()
    opened = bundle_backup.unpack(bwork, run=FakeAge, app="1.2.3", schema=bundle_backup.schema_version())
    assert "note" not in capsys.readouterr().err
    assert (opened / "db.dump").read_bytes() == DUMP
    manifest = json.loads((opened / "manifest.json").read_text(encoding="utf-8"))
    assert manifest == {
        "format": bundle_backup.FORMAT,
        "made_at": NOW.isoformat(),
        "app_version": "1.2.3",
        "schema_version": bundle_backup.schema_version(),
        "parts": ["db.dump", "data"],
    }
    bundle_backup.put_data(bdata, bwork)
    # The vault opens with the very key the server used: same id, same bytes.
    original = load_master_key(server["creds"] / "vault_key")
    moved = load_master_key(bdata / "keys" / "vault.key")
    assert (moved.key_id, moved.material()) == (original.key_id, original.material())
    assert Keyring([moved], current_id=moved.key_id).current.key_id == "vault-1"
    names = (server["state"] / "keys" / "names.key").read_bytes()
    assert (bdata / "keys" / "names.key").read_bytes() == names
    assert (bdata / "config" / "uptime.yaml").is_file()
    assert (bdata / "config" / "briefs" / "a.md").is_file()
    assert (bdata / "docs-root" / "docs" / "one.md").is_file()
    assert (bdata / "logs" / "2026-01-01.log").is_file()
    usage = bdata / "home" / "AgentZaaheen" / "search" / "usage.json"
    assert json.loads(usage.read_text(encoding="utf-8")) == {"month": "2026-01"}
    assert (bdata / "standby").is_file()  # a restored copy starts in standby


def test_every_entry_belongs_to_the_bundles_app_and_only_it_can_read_it(server: dict[str, Path]) -> None:
    found = entries(made(server))
    assert list(found)[:2] == ["manifest.json", "db.dump"]
    for name, info in found.items():
        if name == "manifest.json":
            continue
        assert (info.uid, info.gid, info.uname) == (10001, 10001, "agentzaaheen"), name
        assert info.mode == (0o700 if info.isdir() else 0o600), name
    for folder in ("data", "data/keys", "data/home", "data/config", "data/logs"):
        assert found[folder].isdir()


def test_the_vault_key_is_written_exactly_as_the_server_hands_it_to_the_dashboard(
    server: dict[str, Path], tmp_path: Path
) -> None:
    key = MasterKey.generate("vault-7")
    (server["creds"] / "vault_key").write_text("  " + key.to_file_text().strip() + "\r\n\n", encoding="ascii")
    with tarfile.open(made(server)) as tar:
        text = tar.extractfile(server_export.VAULT_PART).read()  # type: ignore[union-attr]
    assert text == key.to_file_text().encode("ascii")  # one line, one line end: server_core.private_copy


def test_a_link_or_odd_file_in_a_folder_is_left_out(server: dict[str, Path], tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("not ours\n", encoding="utf-8")
    try:
        (server["config"] / "link.yaml").symlink_to(outside)
    except OSError:
        pytest.skip("this computer cannot make links")
    assert "data/config/link.yaml" not in entries(made(server))


def test_it_is_sealed_to_the_public_key_and_never_asks_for_a_passphrase(server: dict[str, Path]) -> None:
    calls: list[list[str]] = []

    def run(argv: list[str], **kwargs: Any) -> FakeAge:
        calls.append(argv)
        return FakeAge(argv, **kwargs)

    made(server, run=run)
    part = server["dest"] / f".{NAME_HERE}.part"
    assert calls == [["age", "--recipients-file", str(server["recipient"]), "--output", str(part)]]


def test_the_dump_is_read_inside_the_database_container(server: dict[str, Path]) -> None:
    docker = FakeDocker()
    made(server, command=docker, db=Database(container="db-here", name="agentzaaheen"))
    assert docker.calls[0][:5] == ["docker", "exec", "db-here", "psql", "-U"]
    assert docker.calls[1] == [
        "docker",
        "exec",
        "db-here",
        "pg_dump",
        "-U",
        "postgres",
        "-d",
        "agentzaaheen",
        "-Fc",
    ]


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("AGE-SECRET-KEY-1QQQQ\n", "PRIVATE key"),
        ("not a key\n", "does not hold an age public key"),
        ("", "does not hold an age public key"),
    ],
)
def test_a_wrong_public_key_file_stops_it_before_anything_is_read(
    server: dict[str, Path], text: str, why: str
) -> None:
    server["recipient"].write_text(text, encoding="utf-8")
    docker = FakeDocker()
    with pytest.raises(BackupError, match=why):
        made(server, command=docker)
    assert docker.calls == []
    assert list(server["dest"].iterdir()) == []


def test_a_missing_public_key_file_or_folder_stops_it(server: dict[str, Path], tmp_path: Path) -> None:
    with pytest.raises(BackupError, match="no public key file"):
        export(server["dest"], tmp_path / "none.pub", credentials=server["creds"])
    with pytest.raises(BackupError, match="does not exist"):
        export(tmp_path / "nowhere", server["recipient"], credentials=server["creds"])


def test_the_same_name_twice_is_refused(server: dict[str, Path]) -> None:
    made(server)
    with pytest.raises(BackupError, match="already there"):
        made(server)


def test_without_the_vault_credential_nothing_is_saved(server: dict[str, Path]) -> None:
    with pytest.raises(BackupError, match="credential vault_key was not handed in"):
        made(server, credentials=None)
    (server["creds"] / "vault_key").unlink()
    with pytest.raises(BackupError, match="credential vault_key was not handed in"):
        made(server)
    assert list(server["dest"].iterdir()) == []


def test_a_credential_that_is_not_a_vault_key_is_refused_without_showing_it(server: dict[str, Path]) -> None:
    (server["creds"] / "vault_key").write_text("made-up-not-a-key-text\n", encoding="ascii")
    with pytest.raises(BackupError, match="not a key in the vault's format") as raised:
        made(server)
    assert "made-up-not-a-key-text" not in str(raised.value)
    (server["state"] / "keys" / "names.key").write_text("odd\n", encoding="ascii")
    (server["creds"] / "vault_key").write_text(MasterKey.generate("vault-1").to_file_text(), encoding="ascii")
    with pytest.raises(BackupError, match="customer-name key file"):
        made(server)


def test_parts_the_server_lacks_are_said_and_left_empty(
    server: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("config", "docs", "logs"):
        shutil.rmtree(server[name])
    (server["state"] / "keys" / "names.key").unlink()
    (server["state"] / "search" / "usage.json").unlink()
    found = entries(made(server))
    said = capsys.readouterr().err
    assert "no customer-name key" in said
    assert f"nothing at {server['config']} (the config folder)" in said
    assert f"nothing at {server['logs']} (the log files)" in said
    assert server_export.NAMES_PART not in found
    assert server_export.USAGE_PART not in found
    assert server_export.DOCS_PART not in found
    assert found["data/config"].isdir()
    assert found["data/logs"].isdir()
    assert [n for n in found if n.startswith(("data/config/", "data/logs/"))] == []


def test_a_failed_or_odd_dump_saves_nothing(server: dict[str, Path]) -> None:
    with pytest.raises(BackupError, match=r"database could not be copied \(connection refused"):
        made(server, command=FakeDocker(fail="pg_dump"))
    with pytest.raises(BackupError, match="no custom-format dump"):
        made(server, command=FakeDocker(dump=b""))
    assert list(server["dest"].iterdir()) == []
    assert list(server["work"].iterdir()) == []


def test_the_database_version_must_be_read(server: dict[str, Path]) -> None:
    with pytest.raises(BackupError, match="version could not be read in the container"):
        made(server, command=FakeDocker(fail="psql"))
    with pytest.raises(BackupError, match="version could not be read"):
        made(server, command=FakeDocker(schema=b"\n"))


def test_a_database_behind_the_code_is_said(
    server: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    made(server, command=FakeDocker(schema=b"3\n"))
    said = capsys.readouterr().err
    assert "database is at version 3" in said
    assert "restart agentzaaheen-core" in said


def test_age_refusing_leaves_no_file(server: dict[str, Path]) -> None:
    with pytest.raises(BackupError, match="did not seal"):
        made(server, run=lambda argv, **kw: FakeAge(argv, refuse=True, **kw))
    assert list(server["dest"].iterdir()) == []
    assert list(server["work"].iterdir()) == []


def test_no_key_is_ever_said(server: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    made(server)
    said = capsys.readouterr()
    for path in (server["creds"] / "vault_key", server["state"] / "keys" / "names.key"):
        secret = path.read_text(encoding="ascii").split()[2]
        assert secret not in said.out + said.err
    keys = server_export.Keys(b"x", b"y")
    assert "x" not in repr(keys).replace("Keys", "")
    assert repr(server_export.Keys(b"x", None)) == "Keys(vault=<hidden>, names=None)"


def test_the_usage_file_goes_where_the_bundles_dashboard_reads_it() -> None:
    assert dashboard_search.USAGE_FILE.parts[-3:] == tuple(server_export.USAGE_PART.split("/")[-3:])
    assert server_export.USAGE_PART.startswith("data/home/")  # HOME=/data/home in deploy/Dockerfile


def test_the_name_uses_utc() -> None:
    here = datetime(2026, 1, 2, 7, 4, 5, tzinfo=timezone(timedelta(hours=4)))
    assert server_export.backup_name(here) == NAME_HERE


def argv_for(s: dict[str, Path]) -> list[str]:
    return [
        "--recipient",
        str(s["recipient"]),
        "--dest",
        str(s["dest"]),
        "--state",
        str(s["state"]),
        "--config",
        str(s["config"]),
        "--docs-root",
        str(s["docs"]),
        "--log-dir",
        str(s["logs"]),
        "--work",
        str(s["work"]),
    ]


def test_main_makes_one_export_from_the_credentials_folder(
    server: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    env = {"CREDENTIALS_DIRECTORY": str(server["creds"])}
    assert main(argv_for(server), environ=env, run=FakeAge, command=FakeDocker(), now=NOW) == 0
    assert (server["dest"] / NAME_HERE).is_file()
    assert "export ok" in capsys.readouterr().err


def test_main_says_why_it_stopped(server: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    assert main(argv_for(server), environ={}, run=FakeAge, command=FakeDocker(), now=NOW) == 1
    assert "stopped: the credential vault_key was not handed in" in capsys.readouterr().err

    def no_age(argv: list[str], **_: Any) -> FakeAge:
        raise FileNotFoundError(2, "No such file or directory", "age")

    env = {"CREDENTIALS_DIRECTORY": str(server["creds"])}
    assert main(argv_for(server), environ=env, run=no_age, command=FakeDocker(), now=NOW) == 1
    assert "the program 'age' is not installed" in capsys.readouterr().err

    def broken(argv: list[str], **_: Any) -> FakeAge:
        raise PermissionError(13, "Permission denied")

    assert main(argv_for(server), environ=env, run=broken, command=FakeDocker(), now=NOW) == 1
    assert "stopped: [Errno 13] Permission denied" in capsys.readouterr().err
    assert list(server["dest"].iterdir()) == []


def test_main_reads_the_real_environment_by_default(
    server: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(server["creds"]))
    assert main(argv_for(server), run=FakeAge, command=FakeDocker(), now=NOW) == 0


def test_the_key_files_are_private_on_a_real_server(server: dict[str, Path], tmp_path: Path) -> None:
    if os.name != "posix":
        pytest.skip("file modes are a POSIX matter")
    target = made(server)
    assert target.stat().st_mode & 0o777 == 0o600
