"""Take names that were never customers' off the customer-name list, from the server's terminal (14 Dec 2026).

Until 14 Dec the mailbox reader fingerprinted every email sender's name, so the list had learned
companies ("GitHub", "Google", a billing service's notices) and our own people as if they were
customers: every cloud chat that named our own tech stack was refused as customer data. The reader
no longer learns those (``core.sdk.email_triage.from_a_person``); this removes what it already saved.
Two ways, either for every project (archived ones too), each with ``--dry-run`` to count first:

- ``--automated-senders``: from the emails still kept (their 30 days), the names given on mail no
  person outside our team wrote (automated or list mail, our own address or domain), unless a person
  outside our team gave the same name on another email; and our own people's display names.
- ``--names-from-stdin``: the names you paste, one per line, then Ctrl-D. Never echoed.

Only whole-name fingerprints go (``core.policy.name_check.whole_prints``). It prints counts and project
addresses only, never a name. Each real removal is audited as ``name_check.removed`` (counts only) by
``system:ops-terminal``: whoever can run this already holds the database and the name key.

Usage (on the server, inside the bundle's app container):
    docker compose exec -T app python -m tools.name_prints_clean --bundle --automated-senders --dry-run
    docker compose exec -T app python -m tools.name_prints_clean --bundle --automated-senders
    docker compose exec -T app python -m tools.name_prints_clean --bundle --names-from-stdin < names.txt
On the laptop (its database must be running: tools.laptop_db up), the same without ``--bundle``.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO
from uuid import UUID

from pydantic import SecretStr

from agentzaaheen.core.llm_gateway import NameKey
from agentzaaheen.core.policy.name_check import NameCheck, NameCheckVerdict, RemovedCount
from agentzaaheen.core.store import Database, DatabaseSettings, StoreError, WorkspaceRow, WorkspaceRows
from tools import bundle_start, laptop_db
from tools.dashboard_names import KeyFileOnDisk
from tools.name_prints import KEY_FILE

Clock = Callable[[], datetime]
Prepare = Callable[[], Awaitable[SecretStr | None]]
BUNDLE_KEY = bundle_start.DATA / "keys" / "names.key"
SAY = "name-prints-clean"


def utc_now() -> datetime:
    """The time now, in UTC."""
    return datetime.now(UTC)


async def clean(
    url: SecretStr,
    check_for: Callable[[Database], NameCheck],
    *,
    names: Sequence[str] | None,
    dry_run: bool,
    tenant: UUID,
) -> list[str]:
    """The lines to print: each project's counts, then the total. ``names`` ``None``: the automated way."""
    db = await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=1))
    try:
        rows = WorkspaceRows(db.scoped(tenant))
        projects: list[WorkspaceRow] = [*await rows.workspaces(), *await rows.archived()]
        check = check_for(db)
        lines: list[str] = []
        total = 0
        for project in projects:
            if names is None:
                verdict, counted = await check.remove_not_customers(project.workspace_id, dry_run=dry_run)
            else:
                verdict, counted = await check.remove(project.workspace_id, names, dry_run=dry_run)
            total += counted.removed
            lines.append(_line(project.slug, verdict, counted, dry_run))
        done = "would be removed (dry run: nothing changed)" if dry_run else "removed"
        lines.append(f"{SAY}: {total} fingerprint(s) {done} across {len(projects)} project(s).")
        return lines
    finally:
        await db.close()


def _line(slug: str, verdict: NameCheckVerdict, counted: RemovedCount, dry_run: bool) -> str:
    if verdict is NameCheckVerdict.NO_NAMES:
        return f"{SAY}: {slug}: no name to remove."
    if verdict is not NameCheckVerdict.DONE:
        return f"{SAY}: {slug}: not removed ({verdict.value}, {counted.names} names)."
    gone = "would go" if dry_run else "removed"
    return (
        f"{SAY}: {slug}: {counted.names} name(s), {counted.prints} fingerprint(s) to look for, "
        f"{counted.removed} {gone}."
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument(
        "--automated-senders",
        action="store_true",
        help="names given on automated, list or own-domain mail (and our own people's names)",
    )
    which.add_argument("--names-from-stdin", action="store_true", help="names one per line on standard input")
    parser.add_argument("--dry-run", action="store_true", help="only count: nothing is removed")
    parser.add_argument(
        "--bundle", action="store_true", help="inside the bundle's app container (the server)"
    )
    parser.add_argument("--names-key", type=Path, help="the name key file (default: this install's)")
    return parser


def main(  # noqa: PLR0913  # the real world (env, database, input, clock) is injectable for tests
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    stdin: TextIO | None = None,
    prepare: Prepare = laptop_db.prepare,
    set_up: Callable[[str], Awaitable[SecretStr]] = laptop_db.set_up,
    secret_file: Path = bundle_start.SECRET_FILE,
    clock: Clock = utc_now,
    tenant: UUID = laptop_db.LAPTOP_TENANT,
) -> int:
    """Remove (or count, with ``--dry-run``); 1 (after saying why) if it could not run."""
    ns = _parser().parse_args(argv)
    env = os.environ if environ is None else environ
    key_path: Path = ns.names_key or (BUNDLE_KEY if ns.bundle else KEY_FILE)
    key_file = KeyFileOnDisk(key_path)
    printer = key_file.load()
    if printer is None:
        print(f"{SAY}: no usable name key at {key_path}; the check is off, so there is nothing to remove.")
        return 1
    names: list[str] | None = None
    if ns.names_from_stdin:
        names = (sys.stdin if stdin is None else stdin).read().splitlines()

    def check_for(db: Database) -> NameCheck:
        async def database() -> Database:
            return db

        return NameCheck(database, tenant, key=NameKey(printer), key_file=key_file, clock=clock)

    async def run() -> list[str] | None:
        if ns.bundle:
            admin = bundle_start.admin_url(env, bundle_start.read_secret(secret_file))
            url: SecretStr | None = await set_up(admin)
        else:
            url = await prepare()
        if url is None:
            return None
        return await clean(url, check_for, names=names, dry_run=ns.dry_run, tenant=tenant)

    try:
        lines = asyncio.run(run())
    except bundle_start.NotReadyError as exc:
        print(f"{SAY}: not started: {exc}.")
        return 1
    except StoreError as exc:
        print(f"{SAY}: the database could not be used ({exc.code.value}); nothing was removed.")
        return 1
    if lines is None:
        print(f"{SAY}: the laptop database is not running. Start it: python -m tools.laptop_db up")
        return 1
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
