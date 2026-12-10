r"""Our hand-made server as one bundle backup (ADR-047 slice 5c) that ``deploy/restore.sh`` restores.

Our own server still runs the hand-made set-up (the systemd unit
``agentzaaheen-core``, Postgres in the docker container ``compose-db-1``, the
files in ``/opt/agentzaaheen``, ``/var/lib/agentzaaheen`` and
``/var/log/agentzaaheen``). To move it onto the self-host bundle, this makes
**exactly the backup the bundle makes** (``deploy/backup.sh`` with
``tools.bundle_backup``): one ``age`` file named
``agentzaaheen-backup-YYYY-MM-DD-HHMMSS.age`` (UTC) holding a tar with
``manifest.json``, ``db.dump`` and ``data/``. The manifest, the sealing and the
recipient check are ``tools.bundle_backup``'s own functions, so a restore reads
it as one of its own; the name is the one ``tools.bundle_retention`` keeps.

**What goes where** (the hand-made server → the bundle's app data ``/data``):

- the database: ``pg_dump -Fc`` of ``agentzaaheen`` inside ``compose-db-1``
  (``docker exec``, as ``backup.sh`` runs it inside the bundle's ``db``) →
  ``db.dump``; its latest applied migration → the manifest's ``schema_version``;
- the vault master key: the systemd credential ``vault_key`` → ``keys/vault.key``.
  Both hold the same one-line text (``agentzaaheen-master-v1 <id> <key>``):
  ``tools.server_core`` copies the credential's text, stripped, with one line
  end, into the file the dashboard opens, and the bundle opens
  ``/data/keys/vault.key`` with the same ``load_master_key``. So the text is
  checked (it must be a master key) and written exactly that way: the same key
  id, so every key sealed in the database opens;
- the customer-name key ``/var/lib/agentzaaheen/keys/names.key`` → ``keys/names.key``;
- the config folder ``/opt/agentzaaheen/config`` → ``config/`` (the same files
  are read the same way: ``tools.config_folder``);
- our documents ``/opt/agentzaaheen/docs-root`` → ``docs-root/`` (where the
  bundle reads ``company-knowledge.yaml``'s documents);
- the month's search counts ``/var/lib/agentzaaheen/search/usage.json`` →
  ``home/AgentZaaheen/search/usage.json`` (the dashboard's default place under
  the bundle's ``HOME=/data/home``);
- the logs ``/var/log/agentzaaheen`` → ``logs/``.

Every entry is owned in the tar by the bundle app's user (10001) and only it
can read it (folders 0700, files 0600). A missing optional part is said and
left out. The manifest's ``app_version`` is ``tools.bundle_backup.app_version``
run here, on the server's own code, so a restore into the same version is
accepted as the same.

**Locked only to a public key, never a passphrase**: ``--recipient FILE``
holds the age public key (``age1...``; a private key there is refused), so this
runs with no one at a terminal; only the private key, kept off the box, opens
the file. The keys pass from memory straight into the pipe to ``age``; the
database dump waits in a private folder (0700, ``--work``) that is always
removed, and age writes to a hidden ``.part`` file (0600) renamed only when
sealing worked. No key is ever printed.

Run it as root (docker and every file above are root's to read) with the
service's vault key credential, from the app folder::

    VAULT=$(systemctl cat agentzaaheen-core | grep -E '^LoadCredential(Encrypted)?=vault_key(:|$)')
    systemd-run --wait --pipe --collect -p PrivateTmp=yes -p "$VAULT" \
        -p WorkingDirectory=/opt/agentzaaheen/app \
        /opt/agentzaaheen/app/.venv/bin/python -m tools.server_export \
        --recipient /root/agentzaaheen-backup.pub --dest /root/agentzaaheen-moves

Then copy the file to the bundle and restore it there: ``./restore.sh FILE
--identity PRIVATE-KEY-FILE``. The restored copy starts in standby.
"""

from __future__ import annotations

import argparse
import io
import os
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

from agentzaaheen.core.vault import VaultError
from agentzaaheen.core.vault.keys import parse_key_text
from tools import bundle_backup
from tools.bundle_backup import DUMP, BackupError, Run
from tools.bundle_retention import STAMP

CREDENTIALS = "CREDENTIALS_DIRECTORY"
VAULT_CREDENTIAL = "vault_key"  # the credential's name (tools.server_core), not its content
STATE_DIR = Path("/var/lib/agentzaaheen")
CONFIG = Path("/opt/agentzaaheen/config")
DOCS_ROOT = Path("/opt/agentzaaheen/docs-root")
LOG_DIR = Path("/var/log/agentzaaheen")
DB_CONTAINER = "compose-db-1"
DATABASE = "agentzaaheen"  # tools.laptop_db.DATABASE: the same name on the server and in the bundle
BUNDLE_USER = (10001, "agentzaaheen")  # the bundle app's user (deploy/Dockerfile)
# Where each part goes in the backup (the bundle's /data, as tools.bundle_start reads it).
VAULT_PART = "data/keys/vault.key"
NAMES_PART = "data/keys/names.key"
CONFIG_PART = "data/config"
DOCS_PART = "data/docs-root"
LOGS_PART = "data/logs"
USAGE_PART = "data/home/AgentZaaheen/search/usage.json"  # tools.dashboard_search.USAGE_FILE under HOME
DUMP_MAGIC = b"PGDMP"  # how every pg_dump custom-format file starts
SCHEMA_QUERY = "SELECT max(version) FROM agentzaaheen.schema_migrations;"

Command = Callable[..., "subprocess.CompletedProcess[bytes]"]


@dataclass(frozen=True)
class Sources:
    """Where the hand-made server keeps each part (the defaults are our server's)."""

    state: Path = STATE_DIR
    config: Path = CONFIG
    docs_root: Path = DOCS_ROOT
    logs: Path = LOG_DIR


@dataclass(frozen=True)
class Database:
    """Which docker container and database the dump is read from."""

    container: str = DB_CONTAINER
    name: str = DATABASE


@dataclass(frozen=True)
class Keys:
    """The two key files' texts, held in memory only (never printed; ``repr`` hides them)."""

    vault: bytes
    names: bytes | None

    def __repr__(self) -> str:
        return f"Keys(vault=<hidden>, names={'<hidden>' if self.names else None})"


def tell(text: str) -> None:
    """One plain line for whoever runs this (standard error, like the bundle's backup)."""
    print(f"export: {text}", file=sys.stderr)


def _key_text(raw: str, what: str) -> bytes:
    """``raw`` as a key file's bytes (one line, one line end), after checking it is a master key."""
    text = raw.strip()
    try:
        parse_key_text(text)
    except VaultError:
        raise BackupError(
            f"{what} is not a key in the vault's format, so it was not used. Nothing was saved"
        ) from None
    return (text + "\n").encode("ascii")


def read_vault_key(credentials: Path | None) -> bytes:
    """The vault master key file's bytes, from the service's ``vault_key`` credential (systemd)."""
    if credentials is None or not (credentials / VAULT_CREDENTIAL).is_file():
        raise BackupError(
            f"the credential {VAULT_CREDENTIAL} was not handed in, so the vault master key cannot travel"
            " with the backup. Run this with systemd-run and the service's LoadCredentialEncrypted= line"
            " for vault_key (see the module's notes). Nothing was saved"
        )
    return _key_text(
        (credentials / VAULT_CREDENTIAL).read_text(encoding="ascii"), f"the credential {VAULT_CREDENTIAL}"
    )


def read_names_key(state: Path) -> bytes | None:
    """The customer-name key file's bytes; ``None`` (after saying so) when the server has none yet."""
    path = state / "keys" / "names.key"
    if not path.is_file():
        tell(
            f"no customer-name key at {path}, so none goes in the backup. Name checks stay off in the copy"
            " until the key is made on the Customize page. Next: nothing, unless the server had one."
        )
        return None
    return _key_text(path.read_text(encoding="ascii"), f"the customer-name key file {path}")


def _last_line(raw: bytes) -> str:
    lines = raw.decode("utf-8", errors="replace").strip().splitlines()
    return lines[-1][:200] if lines else "no message"


def read_schema(db: Database, command: Command) -> int:
    """The database's latest applied migration, read inside its container (as ``backup.sh`` does)."""
    argv = [
        "docker",
        "exec",
        db.container,
        "psql",
        "-U",
        "postgres",
        "-d",
        db.name,
        "-tAq",
        "-c",
        SCHEMA_QUERY,
    ]
    done = command(argv, stdin=subprocess.DEVNULL, capture_output=True, check=False)
    if done.returncode != 0:
        raise BackupError(
            f"the database's version could not be read in the container {db.container}"
            f" ({_last_line(done.stderr)}). Is the database running? Nothing was saved"
        )
    return bundle_backup.read_schema(done.stdout.decode("utf-8", errors="replace"))


def dump_database(target: Path, db: Database, command: Command) -> int:
    """``pg_dump -Fc`` of the database into ``target`` (made 0600); its size in bytes."""
    argv = ["docker", "exec", db.container, "pg_dump", "-U", "postgres", "-d", db.name, "-Fc"]
    target.touch(mode=0o600)
    with target.open("wb") as out:
        done = command(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.PIPE, check=False)
    if done.returncode != 0:
        raise BackupError(f"the database could not be copied ({_last_line(done.stderr)}). Nothing was saved")
    with target.open("rb") as dumped:
        start = dumped.read(len(DUMP_MAGIC))
    if start != DUMP_MAGIC:
        raise BackupError("pg_dump wrote no custom-format dump (the file is empty or odd). Nothing was saved")
    return target.stat().st_size


def _own(info: tarfile.TarInfo) -> tarfile.TarInfo:
    """An entry as the bundle's app owns it: its user, and only it can read (folders 0700, files 0600)."""
    info.uid = info.gid = BUNDLE_USER[0]
    info.uname = info.gname = BUNDLE_USER[1]
    info.mode = 0o700 if info.isdir() else 0o600
    return info


def _owned(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
    """``tar.add``'s filter: :func:`_own`, with links and devices left out (a restore refuses them)."""
    return _own(info) if info.isdir() or info.isfile() else None


def _folder(tar: tarfile.TarFile, name: str, now: datetime) -> None:
    info = tarfile.TarInfo(name)
    info.type, info.mtime = tarfile.DIRTYPE, int(now.timestamp())
    tar.addfile(_own(info))


def _file(tar: tarfile.TarFile, name: str, content: bytes, now: datetime) -> None:
    info = tarfile.TarInfo(name)
    info.size, info.mtime = len(content), int(now.timestamp())
    tar.addfile(_own(info), io.BytesIO(content))


def _count(path: Path) -> int:
    return sum(1 for child in path.rglob("*") if child.is_file() and not child.is_symlink())


def _tree(tar: tarfile.TarFile, source: Path, name: str, now: datetime, what: str) -> None:
    """A whole folder under ``name``; an empty one (after saying so) when the server has none."""
    if source.is_dir():
        tar.add(source, arcname=name, filter=_owned)
        tell(f"added {what} from {source} ({_count(source)} files).")
    else:
        _folder(tar, name, now)
        tell(
            f"nothing at {source} ({what}), so that part of the backup is empty."
            " Next: nothing, unless there should be."
        )


def write_tar(  # noqa: PLR0913  # the stream, the dump, the keys, the folders, the time and the versions
    out: IO[bytes],
    dump: Path,
    keys: Keys,
    sources: Sources,
    *,
    now: datetime,
    versions: Mapping[str, object],
) -> None:
    """The backup's tar, streamed to ``out``: the bundle's manifest, the dump, then the app data tree."""
    with tarfile.open(fileobj=out, mode="w|") as tar:
        bundle_backup.add_manifest(tar, now, versions)
        tar.add(dump, arcname=DUMP, filter=_owned)
        for folder in ("data", "data/keys", "data/home"):
            _folder(tar, folder, now)
        _file(tar, VAULT_PART, keys.vault, now)
        if keys.names is not None:
            _file(tar, NAMES_PART, keys.names, now)
        _tree(tar, sources.config, CONFIG_PART, now, "the config folder")
        if sources.docs_root.is_dir():
            _tree(tar, sources.docs_root, DOCS_PART, now, "our documents")
        usage = sources.state / "search" / "usage.json"
        if usage.is_file():
            for folder in ("data/home/AgentZaaheen", "data/home/AgentZaaheen/search"):
                _folder(tar, folder, now)
            tar.add(usage, arcname=USAGE_PART, filter=_owned)
        _tree(tar, sources.logs, LOGS_PART, now, "the log files")


def backup_name(now: datetime) -> str:
    """The bundle's own backup file name for ``now`` (UTC), which retention and restore accept."""
    return f"agentzaaheen-backup-{now.astimezone(UTC).strftime(STAMP)}.age"


def _schema_note(schema: int) -> None:
    here = bundle_backup.schema_version()
    if schema != here:
        tell(
            f"note: the database is at version {schema} but this code's latest is {here}. Usually the"
            " service was not restarted after an update. The backup is still usable (a restore brings the"
            " database up to date). Next: restart agentzaaheen-core before the final export."
        )


def export(  # noqa: PLR0913  # the outside world (files, docker, age, the time) is injectable for tests
    dest: Path,
    recipient: Path,
    *,
    credentials: Path | None,
    sources: Sources | None = None,
    db: Database | None = None,
    work: Path | None = None,
    run: Run = subprocess.Popen,
    command: Command = subprocess.run,
    now: datetime | None = None,
    app: str | None = None,
) -> Path:
    """Make the bundle backup of this server in ``dest``, sealed to the public key in ``recipient``."""
    sources, db = sources or Sources(), db or Database()
    if not recipient.is_file():
        raise BackupError(f"there is no public key file at {recipient}. Nothing was saved")
    bundle_backup.check_recipients(recipient, str(recipient))
    if not dest.is_dir():
        raise BackupError(f"the folder {dest} does not exist; make it first. Nothing was saved")
    when = now or datetime.now(UTC)
    target = dest / backup_name(when)
    if target.exists():
        raise BackupError(f"{target} is already there; wait a second and run this again")
    keys = Keys(read_vault_key(credentials), read_names_key(sources.state))
    schema = read_schema(db, command)
    _schema_note(schema)
    versions = {"app_version": app or bundle_backup.app_version(), "schema_version": schema}
    part = dest / f".{target.name}.part"
    # The plain dump waits only in a private folder (0700) that is always removed.
    with tempfile.TemporaryDirectory(prefix="agentzaaheen-export-", dir=work) as private:
        dump = Path(private) / DUMP
        tell(f"copying the database {db.name} (pg_dump inside the container {db.container})...")
        size = dump_database(dump, db, command)
        tell(
            f"copied the database ({size} bytes, version {schema}); sealing it with the app data to the"
            " public key."
        )
        try:
            part.unlink(missing_ok=True)
            part.touch(mode=0o600)
            bundle_backup.seal(
                part,
                recipient,
                lambda out: write_tar(out, dump, keys, sources, now=when, versions=versions),
                run=run,
            )
            part.replace(target)
        finally:
            part.unlink(missing_ok=True)
    tell(
        f"export ok: saved {target} ({target.stat().st_size} bytes), app version {versions['app_version']},"
        f" database version {schema}, locked to the public key in {recipient}. Next: copy it to the bundle"
        " and run ./restore.sh FILE --identity PRIVATE-KEY-FILE there; it starts in standby."
    )
    return target


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    run: Run = subprocess.Popen,
    command: Command = subprocess.run,
    now: datetime | None = None,
) -> int:
    """Make one export; 0 when it worked, 1 (after saying why) when it did not."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--recipient", type=Path, required=True, help="the age public key file (age1...)")
    parser.add_argument("--dest", type=Path, required=True, help="the folder the backup file is saved in")
    parser.add_argument(
        "--state", type=Path, default=STATE_DIR, help=f"the state folder (default {STATE_DIR})"
    )
    parser.add_argument("--config", type=Path, default=CONFIG, help=f"the config folder (default {CONFIG})")
    parser.add_argument(
        "--docs-root", type=Path, default=DOCS_ROOT, help=f"our documents (default {DOCS_ROOT})"
    )
    parser.add_argument("--log-dir", type=Path, default=LOG_DIR, help=f"the log folder (default {LOG_DIR})")
    parser.add_argument(
        "--db-container", default=DB_CONTAINER, help=f"the database container (default {DB_CONTAINER})"
    )
    parser.add_argument("--database", default=DATABASE, help=f"the database (default {DATABASE})")
    parser.add_argument(
        "--work", type=Path, help="where the database dump waits while it is sealed (default: /tmp)"
    )
    ns = parser.parse_args(argv)
    env = os.environ if environ is None else environ
    folder = env.get(CREDENTIALS, "").strip()
    try:
        export(
            ns.dest,
            ns.recipient,
            credentials=Path(folder) if folder else None,
            sources=Sources(state=ns.state, config=ns.config, docs_root=ns.docs_root, logs=ns.log_dir),
            db=Database(container=ns.db_container, name=ns.database),
            work=ns.work,
            run=run,
            command=command,
            now=now,
        )
    except FileNotFoundError as exc:
        tell(f"stopped: the program {exc.filename!r} is not installed or a file is missing ({exc.strerror}).")
        return 1
    except (BackupError, OSError) as exc:
        tell(f"stopped: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
