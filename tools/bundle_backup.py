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
key, the log files, and ``config/``, the server lists of ADR-047). Without the
vault master key the keys sealed in the database cannot be opened, so the two
always travel together.

**Versions (ADR-047).** The manifest records the app version that made the
backup (``app_version``) and the database version: the latest migration
applied (``schema_version``, read from the database by the backup script and
handed to ``pack --schema``). A restore compares them with the version
installed: a backup from a **newer** app (a later migration, or a later
release number) is refused before anything is replaced, saying which version
to install first; one from an **older** app is restored with a warning (the
migrations bring its database up to date when Agent Zaaheen starts). Backups
made before versions were recorded count as older.

**Two ways to lock it: a public key (for backups without a person) or a passphrase.**
When ``/data/config/backup-recipient.txt`` holds an age public key (a line
``age1...``; ADR-047 slice 4), the backup is sealed to that key: no passphrase
is asked, so a timer can make it at night. Only the matching private key
(``AGE-SECRET-KEY-1...``), kept off the box in the owner's password manager,
opens it: the box itself can make backups but never read one. A private key
found in that file is refused (it must never live on the box). The file sits
in the app data, so a backup and a move carry it. Without the file, the
passphrase mode below is used, as before. A restore takes either: the
passphrase typed into age, or the private key file read from standard input
(``unpack --identity-stdin``) and handed to age through a pipe, never written
to a disk.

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
    mode         say how a backup is locked: "key" (to the public key, no person needed) or "passphrase"
    pack         seal db.dump (written by pg_dump) and the app data into backup.age (to the public key,
                 or age asks for a passphrase); --schema N is the database's latest applied migration
    take-backup  save the backup file read from standard input as restore.age
    unpack       open restore.age into the work folder (age asks for the passphrase; with
                 --identity-stdin the private key file is read from standard input instead)
    put-data     replace the app data with the opened copy (the app must be stopped), in standby
    prune-plan   read backup file names (one a line) on standard input; write those the 7 daily /
                 4 weekly / 6 monthly rule lets go (tools.bundle_retention)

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
import os
import re
import shutil
import subprocess
import sys
import tarfile
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import IO, Any, Protocol

from agentzaaheen.core.store.migrations import MIGRATIONS
from tools.bundle_retention import to_remove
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
WRONG_KEY = "age could not open the backup: it was not sealed to that private key, or the file was changed"
VERSION_ENV = "AGENTZAAHEEN_VERSION"  # set in a release image from its tag (deploy/Dockerfile)
RELEASE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
UNKNOWN = "unknown"
RECIPIENTS = Path("config") / "backup-recipient.txt"  # in the app data: the age public key(s)
PUBLIC_KEY = re.compile(r"^(age1[0-9a-z]{20,}|ssh-(ed25519|rsa) \S+)")
PRIVATE_MARKS = ("AGE-SECRET-KEY-", "PRIVATE KEY")
IDENTITY_MARKS = ("AGE-SECRET-KEY-1", "-----BEGIN OPENSSH PRIVATE KEY-----")
MAX_IDENTITY = 16 * 1024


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


def app_version(environ: Mapping[str, str] | None = None) -> str:
    """This app's version: the release number a release image carries, else the installed package's."""
    env = os.environ if environ is None else environ
    given = env.get(VERSION_ENV, "").strip()
    if given:
        return given
    try:
        return version("agentzaaheen")
    except PackageNotFoundError:
        return UNKNOWN


def schema_version() -> int:
    """The latest migration this app has: the newest database version it can run."""
    return max(migration.version for migration in MIGRATIONS)


def read_schema(text: str) -> int:
    """The database version the backup script read from the database (its latest applied migration)."""
    cleaned = text.strip()
    if not cleaned.isdigit():
        raise BackupError(
            f"the database's version could not be read (got {cleaned[:40]!r}); is the database set up?"
        )
    return int(cleaned)


def recipients(data: Path = DATA) -> Path | None:
    """The public-key file backups are sealed to; ``None`` when there is none (passphrase mode).

    Refused, with the reason, when it holds a private key (that must never be on the box) or no
    public key at all.
    """
    path = data / RECIPIENTS
    if not path.is_file():
        return None
    return check_recipients(path, RECIPIENTS.as_posix(), " or remove it to use a passphrase")


def check_recipients(path: Path, shown: str, other_fix: str = "") -> Path:
    """``path`` when it holds only age public keys; refused, with the reason, otherwise.

    ``shown`` is how the file is named to the owner; ``other_fix`` adds another way out to the advice.
    Shared with ``tools.server_export``, which seals to a public key given on its command line.
    """
    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()]
    wanted = [line for line in lines if line and not line.startswith("#")]
    if any(mark in line for line in lines for mark in PRIVATE_MARKS):
        raise BackupError(
            f"{shown} holds a PRIVATE key. Only the public key (age1...) may be on this"
            " box: delete the file now, keep the private key in your password manager, and put only the"
            " public key back. Nothing was saved"
        )
    if not wanted or not all(PUBLIC_KEY.match(line) for line in wanted):
        raise BackupError(
            f"{shown} does not hold an age public key (a line starting with age1). Fix the"
            f" file (age-keygen -y on the private key prints the public one){other_fix}. Nothing was saved"
        )
    return path


def read_identity(text: bytes) -> bytes:
    """Check a private key file handed in for a restore; its bytes (refused with the reason if unusable)."""
    if not text.strip():
        raise BackupError("no private key was given (the key file was empty)")
    if len(text) > MAX_IDENTITY:
        raise BackupError("that is not an age private key file (it is far too big)")
    decoded = text.decode("utf-8", errors="replace")
    if not any(mark in decoded for mark in IDENTITY_MARKS):
        raise BackupError(
            "that is not an age private key file (no line starting AGE-SECRET-KEY-1). A key file locked"
            " with its own passphrase cannot be used here: open it first on your own computer"
            " (age -d key.age > key.txt)"
        )
    return text


def _release(text: object) -> tuple[int, ...] | None:
    """``1.2.3`` as numbers to compare; ``None`` for anything else (it is then not compared)."""
    found = RELEASE.match(text) if isinstance(text, str) else None
    return tuple(int(part) for part in found.groups()) if found else None


def compare_versions(manifest: Mapping[str, Any], installed_app: str, installed_schema: int) -> str | None:
    """Refuse a backup made by a newer app; a warning (to say, then go on) for one made by an older app.

    Newer means a later database version (a migration this app lacks) or a later release number. A
    backup from before versions were recorded counts as older. ``None`` when both are the same.
    """
    schema, made_by = manifest.get("schema_version"), manifest.get("app_version", UNKNOWN)
    if not isinstance(schema, int) or isinstance(schema, bool):
        return (
            "this backup was made before backups recorded their version, so it counts as made by an older"
            f" Agent Zaaheen; it is restored, and its database is brought up to version {installed_schema}"
            " when Agent Zaaheen starts"
        )
    made, here = _release(made_by), _release(installed_app)
    backup_is = f"version {made_by}, database version {schema}"
    this_is = f"version {installed_app}, database version {installed_schema}"
    if schema > installed_schema or (made and here and made > here):
        wanted = f"version {made_by} or newer" if made else "the newest version"
        raise BackupError(
            f"this backup was made by a newer Agent Zaaheen ({backup_is}) than the one installed here"
            f" ({this_is}). Install {wanted} first (AGENTZAAHEEN_IMAGE in .env, then the update script),"
            " then restore again. Nothing was changed"
        )
    if schema < installed_schema or (made and here and made < here):
        return (
            f"this backup was made by an older Agent Zaaheen ({backup_is}) than the one installed here"
            f" ({this_is}); it is restored, and its database is brought up to date when Agent Zaaheen starts"
        )
    return None


def add_manifest(tar: tarfile.TarFile, now: datetime, versions: Mapping[str, object] | None = None) -> None:
    """The backup's first entry: ``manifest.json`` with the format, the time and the versions.

    Shared with ``tools.server_export``, so a backup it makes is read by a restore exactly as this one is.
    """
    manifest = json.dumps(
        {"format": FORMAT, "made_at": now.isoformat(), **(versions or {}), "parts": [DUMP, "data"]}
    ).encode()
    info = tarfile.TarInfo(MANIFEST)
    info.size, info.mode, info.mtime = len(manifest), 0o600, int(now.timestamp())
    tar.addfile(info, io.BytesIO(manifest))


def write_tar(
    out: IO[bytes], data: Path, work: Path, now: datetime, versions: Mapping[str, object] | None = None
) -> None:
    """The backup's tar, streamed to ``out``: the manifest (with the versions), the dump, the app data."""
    with tarfile.open(fileobj=out, mode="w|") as tar:
        add_manifest(tar, now, versions)
        tar.add(work / DUMP, arcname=DUMP)
        tar.add(data, arcname="data")


def seal(target: Path, public: Path | None, write: Callable[[IO[bytes]], None], *, run: Run) -> None:
    """Run ``age`` into ``target`` with the tar ``write`` streams in: to ``public``, else a passphrase.

    The plain tar only ever passes through the pipe to age. Raises when age did not seal it (and waits
    for age to end in every case, so none is left behind).
    Shared with ``tools.server_export``.
    """
    lock = ["--recipients-file", str(public)] if public else ["--passphrase"]
    age = run(["age", *lock, "--output", str(target)], stdin=subprocess.PIPE)
    if age.stdin is None:  # pragma: no cover  # stdin=PIPE always gives one
        raise BackupError("age did not start")
    try:
        write(age.stdin)
    except BrokenPipeError:
        pass  # age stopped early; its exit code says why
    finally:
        age.stdin.close()
        code = age.wait()
    if code != 0 or not target.is_file():
        why = "is the public key right?" if public else "was the passphrase typed the same twice?"
        raise BackupError(f"age did not seal the backup ({why})")


def pack(  # noqa: PLR0913  # the folders, age, the time and the two versions are injectable for tests
    data: Path = DATA,
    work: Path = WORK,
    *,
    run: Run = subprocess.Popen,
    now: datetime | None = None,
    schema: int | None = None,
    app: str | None = None,
) -> Path:
    """Seal the dump and the app data into ``backup.age``: to the public key, else age asks for a passphrase.

    ``schema`` is the database's latest applied migration (by default this app's latest, which a
    running app has always applied); ``app`` this app's version (by default :func:`app_version`).
    """
    dump = work / DUMP
    if not dump.is_file() or dump.stat().st_size == 0:
        raise BackupError("there is no database dump to seal; run the backup script again")
    target = work / SEALED
    public = recipients(data)
    versions = {
        "app_version": app or app_version(),
        "schema_version": schema_version() if schema is None else schema,
    }
    when = now or datetime.now(UTC)
    seal(target, public, lambda out: write_tar(out, data, work, when, versions), run=run)
    (work / DUMP).unlink()
    return target


def _start_age(sealed: Path, run: Run, identity: bytes | None) -> Process:
    """Start ``age --decrypt``: with the passphrase (age asks), or with the private key through a pipe.

    The key goes to age as ``/dev/fd/N``, a pipe this process wrote it into, so it never touches a disk.
    """
    if identity is None:
        return run(["age", "--decrypt", str(sealed)], stdout=subprocess.PIPE)
    read_end, write_end = os.pipe()
    try:
        try:
            view = memoryview(identity)
            while view:  # a key file is far smaller than a pipe's buffer, so this never waits
                view = view[os.write(write_end, view) :]
        finally:
            os.close(write_end)
        argv = ["age", "--decrypt", "--identity", f"/dev/fd/{read_end}", str(sealed)]
        return run(argv, stdout=subprocess.PIPE, pass_fds=(read_end,))
    finally:
        os.close(read_end)  # age holds its own copy once started


def unpack(
    work: Path = WORK,
    *,
    run: Run = subprocess.Popen,
    app: str | None = None,
    schema: int | None = None,
    identity: bytes | None = None,
) -> Path:
    """Open ``restore.age`` into the work folder (the passphrase, or the private key ``identity``).

    A backup made by a newer app than this one (``app``, ``schema``: by default this app's) is refused
    here, before anything is replaced; one made by an older app is said, then used.
    """
    sealed = work / INCOMING
    if not sealed.is_file():
        raise BackupError("there is no backup file to open; run the restore script again")
    opened = work / OPENED
    if opened.exists():
        shutil.rmtree(opened)
    opened.mkdir(mode=0o700)
    age = _start_age(sealed, run, identity)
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
    if age.wait() != 0:  # age refused (wrong passphrase or key, or a changed file): nothing it gave is used
        raise BackupError(WRONG_PASSPHRASE if identity is None else WRONG_KEY) from damaged
    if damaged is not None:
        raise BackupError("the backup file is damaged or not an Agent Zaaheen backup") from damaged
    manifest = check_opened(opened)
    warning = compare_versions(manifest, app or app_version(), schema_version() if schema is None else schema)
    if warning:
        tell(f"note: {warning}.")
    sealed.unlink()
    return opened


def check_opened(opened: Path) -> dict[str, Any]:
    """Refuse an opened backup that is not ours or not complete; its manifest."""
    try:
        manifest = json.loads((opened / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackupError("the backup has no readable manifest: not an Agent Zaaheen backup") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise BackupError("the backup was made by a version this one cannot read")
    if not (opened / DUMP).is_file() or not (opened / "data").is_dir():
        raise BackupError("the backup is missing its database dump or its app data")
    return manifest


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


def _pack_step(schema_text: str | None, data: Path, work: Path) -> None:
    schema = None if schema_text is None else read_schema(schema_text)
    if recipients(data):
        tell(f"sealing the database and the app data to the public key in {RECIPIENTS.as_posix()}.")
    else:
        tell("sealing the database and the app data. age now asks for the backup passphrase.")
    sealed = pack(data, work, schema=schema)
    tell(f"sealed the backup ({_size(sealed.stat().st_size)}).")


def _unpack_step(identity_on_stdin: bool, work: Path) -> None:
    if identity_on_stdin:
        identity = read_identity(sys.stdin.buffer.read(MAX_IDENTITY + 1))
        tell("opening the backup with the private key given.")
        unpack(work, identity=identity)
    else:
        tell("opening the backup. age now asks for the backup passphrase.")
        unpack(work)
    tell("opened the backup and checked it is complete.")


def main(argv: Sequence[str] | None = None, *, data: Path = DATA, work: Path = WORK) -> int:
    """Run one step; 0 when it worked, 1 (after saying why) when it did not."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "step", choices=["clean", "mode", "pack", "take-backup", "unpack", "put-data", "prune-plan"]
    )
    parser.add_argument(
        "--identity-stdin",
        action="store_true",
        help="with unpack: read the private key file from standard input instead of asking for a passphrase",
    )
    parser.add_argument(
        "--schema",
        metavar="N",
        help="with pack: the database's latest applied migration, as the backup script read it",
    )
    ns = parser.parse_args(argv)
    step = ns.step
    try:
        if step == "clean":
            clean(work)
        elif step == "mode":
            print("key" if recipients(data) else "passphrase")
        elif step == "prune-plan":
            for name in to_remove(line.strip() for line in sys.stdin):
                print(name)
        elif step == "take-backup":
            tell(f"received the backup file ({_size(take_backup(sys.stdin.buffer, work))}).")
        elif step == "pack":
            _pack_step(ns.schema, data, work)
        elif step == "unpack":
            _unpack_step(ns.identity_stdin, work)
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
