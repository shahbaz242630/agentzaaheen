"""The self-host bundle's backups (ADR-044): one encrypted file with the database and the app data.

Run inside the ``app`` container by ``deploy/backup.sh`` / ``backup.ps1`` and
``deploy/restore.sh`` / ``restore.ps1``, never by hand. Work files live in the
``backup-work`` volume (``/backup-work``), shared only with the ``db``
container, where ``pg_dump`` writes the dump and ``pg_restore`` reads it back
(both run inside ``db``, so no plain copy of the database ever passes through
the host). Every run ends by emptying the folder.

**What a backup holds.** One ``age`` file (https://age-encryption.org) with a
tar inside: ``manifest.json``, ``db.dump`` (``pg_dump -Fc`` of the database)
and ``data/`` (the app data volume: the vault master key, the customer-name
key, the log files). Without the vault master key the keys sealed in the
database cannot be opened, so the two always travel together.

**Why age, with a passphrase typed into it.** ``age -p`` encrypts with a key
made from the passphrase by scrypt, and every 64 KiB is authenticated
(ChaCha20-Poly1305), so a changed or cut-short file is refused, not restored.
age reads the passphrase only from the terminal, never from a file, a
variable or a command line, so the owner types it straight into age and it
is never written anywhere (an empty answer makes age invent a strong one and
show it once). ``openssl enc`` was not chosen: it does not detect a changed
file. The file opens anywhere age runs: ``age -d backup.age | tar x``.

Commands:
    clean        empty the work folder
    pack         seal db.dump (written by pg_dump) and the app data into backup.age (age asks)
    take-backup  save the backup file read from standard input as restore.age
    unpack       open restore.age into the work folder (age asks for the passphrase)
    put-data     replace the app data with the opened copy (the app must be stopped), in standby

**A restored copy starts in standby (ADR-047).** ``put-data`` always leaves the
standby file (``/data/standby``, ``tools.standby_file``) in the app data it puts
back, so the copy shows its page and checks but reads no mailbox, sends nothing
and runs no timed job until the owner presses Go live with their passkey. The
file is written here, the one step every restore runs, before the app starts
again: a restored copy can never start live by surprise next to the old one.
"""

from __future__ import annotations

import argparse
import io
import json
import shutil
import subprocess
import sys
import tarfile
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Protocol

from tools.standby_file import FILE_NAME as STANDBY_FILE
from tools.standby_file import put_standby_file

DATA = Path("/data")
WORK = Path("/backup-work")
DUMP = "db.dump"
SEALED = "backup.age"
INCOMING = "restore.age"
OPENED = "restore"
MANIFEST = "manifest.json"
FORMAT = 1
CHUNK = 1 << 20
WRONG_PASSPHRASE = "age could not open the backup: the passphrase is wrong, or the file was changed"  # noqa: S105  # nosec B105


class Process(Protocol):
    """What is used of a started ``age``: its pipes and its exit code."""

    @property
    def stdin(self) -> IO[bytes] | None:
        """What is written to age (the backup's tar, when sealing)."""

    @property
    def stdout(self) -> IO[bytes] | None:
        """What age writes (the backup's tar, when opening)."""

    def wait(self) -> int:
        """Age's exit code once it ends: 0 when it worked."""


Run = Callable[..., Process]


class BackupError(Exception):
    """A backup or restore step failed; the message says what, in plain words."""


def tell(text: str) -> None:
    """One plain line for the owner, on standard error (standard input may carry the backup file)."""
    print(f"backup: {text}", file=sys.stderr)


def clean(work: Path = WORK) -> None:
    """Remove every work file (dump, sealed file, opened copy)."""
    for child in work.iterdir() if work.is_dir() else ():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()


def take_backup(source: IO[bytes], work: Path = WORK) -> int:
    """Save the backup file read from ``source`` as ``restore.age``; its size in bytes."""
    target = work / INCOMING
    target.unlink(missing_ok=True)
    target.touch(mode=0o600)
    size = 0
    with target.open("wb") as out:
        while block := source.read(CHUNK):
            out.write(block)
            size += len(block)
    if size == 0:
        raise BackupError("the backup file was empty")
    return size


def write_tar(out: IO[bytes], data: Path, work: Path, now: datetime) -> None:
    """The backup's tar, streamed to ``out``: the manifest, the dump, then the app data."""
    manifest = json.dumps({"format": FORMAT, "made_at": now.isoformat(), "parts": [DUMP, "data"]}).encode()
    with tarfile.open(fileobj=out, mode="w|") as tar:
        info = tarfile.TarInfo(MANIFEST)
        info.size, info.mode, info.mtime = len(manifest), 0o600, int(now.timestamp())
        tar.addfile(info, io.BytesIO(manifest))
        tar.add(work / DUMP, arcname=DUMP)
        tar.add(data, arcname="data")


def pack(
    data: Path = DATA, work: Path = WORK, *, run: Run = subprocess.Popen, now: datetime | None = None
) -> Path:
    """Seal the dump and the app data into ``backup.age``; age asks the owner for the passphrase."""
    dump = work / DUMP
    if not dump.is_file() or dump.stat().st_size == 0:
        raise BackupError("there is no database dump to seal; run the backup script again")
    target = work / SEALED
    age = run(["age", "--passphrase", "--output", str(target)], stdin=subprocess.PIPE)
    if age.stdin is None:  # pragma: no cover  # stdin=PIPE always gives one
        raise BackupError("age did not start")
    try:
        write_tar(age.stdin, data, work, now or datetime.now(UTC))
    except BrokenPipeError:
        pass  # age stopped early; its exit code says why
    finally:
        age.stdin.close()
    if age.wait() != 0 or not target.is_file():
        raise BackupError("age did not seal the backup (was the passphrase typed the same twice?)")
    (work / DUMP).unlink()
    return target


def unpack(work: Path = WORK, *, run: Run = subprocess.Popen) -> Path:
    """Open ``restore.age`` into the work folder (age asks for the passphrase); the opened folder."""
    sealed = work / INCOMING
    if not sealed.is_file():
        raise BackupError("there is no backup file to open; run the restore script again")
    opened = work / OPENED
    if opened.exists():
        shutil.rmtree(opened)
    opened.mkdir(mode=0o700)
    age = run(["age", "--decrypt", str(sealed)], stdout=subprocess.PIPE)
    if age.stdout is None:  # pragma: no cover  # stdout=PIPE always gives one
        raise BackupError("age did not start")
    damaged: tarfile.TarError | None = None
    try:
        with tarfile.open(fileobj=age.stdout, mode="r|") as tar:
            tar.extractall(opened, filter="data")  # refuses absolute paths, "..", links outside, devices
    except tarfile.TarError as exc:
        damaged = exc
    finally:
        age.stdout.close()  # before waiting, so age is never left blocked on a full pipe
    if age.wait() != 0:  # age refused (wrong passphrase, or a changed file): nothing it gave is used
        raise BackupError(WRONG_PASSPHRASE) from damaged
    if damaged is not None:
        raise BackupError("the backup file is damaged or not an Agent Zaaheen backup") from damaged
    check_opened(opened)
    sealed.unlink()
    return opened


def check_opened(opened: Path) -> None:
    """Refuse an opened backup that is not ours or not complete."""
    try:
        manifest = json.loads((opened / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackupError("the backup has no readable manifest: not an Agent Zaaheen backup") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise BackupError("the backup was made by a version this one cannot read")
    if not (opened / DUMP).is_file() or not (opened / "data").is_dir():
        raise BackupError("the backup is missing its database dump or its app data")


def put_data(data: Path = DATA, work: Path = WORK) -> int:
    """Replace everything in the app data with the opened copy, in standby; how many entries were put back.

    The count is of the backup's own top-level entries (the standby file left after is not counted).
    """
    restored = work / OPENED / "data"
    if not restored.is_dir():
        raise BackupError("there is no opened app data; run the restore script again")
    for child in list(data.iterdir()):
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    moved = 0
    for child in sorted(restored.iterdir()):
        shutil.move(str(child), str(data / child.name))
        moved += 1
    keys = data / "keys"
    if keys.is_dir():
        keys.chmod(0o700)
        for key in keys.glob("*.key"):
            key.chmod(0o600)  # the vault refuses a key file anyone else can read
    put_standby_file(data / STANDBY_FILE)  # a restored copy starts in standby (ADR-047)
    return moved


def _size(size: int) -> str:
    return f"{size / (1 << 20):.1f} MB"


def main(argv: Sequence[str] | None = None, *, data: Path = DATA, work: Path = WORK) -> int:
    """Run one step; 0 when it worked, 1 (after saying why) when it did not."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("step", choices=["clean", "pack", "take-backup", "unpack", "put-data"])
    step = parser.parse_args(argv).step
    try:
        if step == "clean":
            clean(work)
        elif step == "take-backup":
            tell(f"received the backup file ({_size(take_backup(sys.stdin.buffer, work))}).")
        elif step == "pack":
            tell("sealing the database and the app data. age now asks for the backup passphrase.")
            sealed = pack(data, work)
            tell(f"sealed the backup ({_size(sealed.stat().st_size)}).")
        elif step == "unpack":
            tell("opening the backup. age now asks for the backup passphrase.")
            unpack(work)
            tell("opened the backup and checked it is complete.")
        else:
            tell(f"put back the app data ({put_data(data, work)} items), with its vault master key.")
            tell(
                "the restored copy starts in standby: it reads no mailbox and sends nothing until the owner"
                " presses Go live on the dashboard, with their passkey."
            )
    except (BackupError, OSError) as exc:
        tell(f"stopped: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
