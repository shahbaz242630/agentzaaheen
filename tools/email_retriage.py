"""Ask the private model to look again at a workspace's emails it never classified (re-triage, 0056), by hand.

The same ask as the Email triage panel's button (``core.policy.email_retriage``), for ops: it only
**marks** up to 100 emails whose model triage failed or that were sorted by rules only, newest first;
the running mailbox reader takes the look after its polls, a few at a time, with the same private
model, and can only raise a class (a fresh severe email alerts the phone; one older than 24 hours is
only shown). Without ``--ask`` it only prints the counts. Prints counts and the workspace's slug only,
never an email.

The ask is audited as ``system:ops-terminal``: whoever can run this with the service's credentials
already holds the database.

Usage:
    python -m tools.email_retriage --workspace SLUG [--ask]                     # the laptop database
    python -m tools.email_retriage --from-credentials --workspace SLUG [--ask]  # on the server (systemd-run)
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from pydantic import SecretStr

from agentzaaheen.core.policy.email_retriage import OPS_ACTOR, RetriageControl
from agentzaaheen.core.store import Database, DatabaseSettings, StoreError, WorkspaceRows
from agentzaaheen.core.store.email_triage import EmailTriageRows
from tools import laptop_db, server_core

Clock = Callable[[], datetime]
NO_PROJECT = "email-retriage: there is no active project"
Prepare = Callable[[], Awaitable[SecretStr | None]]
SetUp = Callable[[str], Awaitable[SecretStr]]


def utc_now() -> datetime:
    """The time now, in UTC."""
    return datetime.now(UTC)


async def retriage(url: SecretStr, slug: str, *, ask: bool, tenant: UUID, clock: Clock) -> list[str]:
    """The lines to print: the workspace's counts, and what the ask marked (with ``ask``)."""
    db = await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=1))
    try:
        found = {w.slug: w.workspace_id for w in await WorkspaceRows(db.scoped(tenant)).workspaces()}
        workspace = found.get(slug)
        if workspace is None:
            return [f"{NO_PROJECT} {slug!r} here; nothing was asked."]
        lines: list[str] = []
        if ask:
            marked = await RetriageControl(db, tenant, clock=clock).ask_as(workspace, OPS_ACTOR)
            lines.append(
                f"email-retriage: {marked} email(s) of {slug} marked for another look by the private model."
                if marked
                else f"email-retriage: no email of {slug} needs another look; nothing was marked."
            )
        counts = await EmailTriageRows(db.scoped(tenant, workspace)).retriage_counts()
        lines.append(
            f"email-retriage: {slug}: {counts.unread} email(s) the model never classified and not asked"
            f" about; {counts.asked} waiting for the mailbox reader's look."
        )
        return lines
    finally:
        await db.close()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--workspace", required=True, help="the project's slug (as in its address)")
    parser.add_argument("--ask", action="store_true", help="mark the emails (without it: only the counts)")
    parser.add_argument(
        "--from-credentials",
        action="store_true",
        help="use the server's database through the systemd credentials (run with the service's credentials)",
    )
    return parser


async def _server_url(environ: Mapping[str, str], set_up: SetUp) -> SecretStr:
    """The server database's app address from the service's credentials (raises NotReadyError)."""
    if not environ.get(server_core.CREDENTIALS):
        raise server_core.NotReadyError(
            "no credentials from systemd; run this with the service's credentials"
        )
    creds = server_core.credentials(Path(environ[server_core.CREDENTIALS]))
    if not creds.get(server_core.DB_PASSWORD):
        raise server_core.NotReadyError(f"the credential {server_core.DB_PASSWORD} is missing")
    return await set_up(server_core.admin_url(creds[server_core.DB_PASSWORD]))


def main(  # noqa: PLR0913  # the real world (env, database, clock) is injectable for tests
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    prepare: Prepare = laptop_db.prepare,
    set_up: SetUp = laptop_db.set_up,
    clock: Clock = utc_now,
    tenant: UUID = laptop_db.LAPTOP_TENANT,
) -> int:
    """Print the counts (and ask, with ``--ask``); 1 (after saying why) if the database could not be used."""
    ns = _parser().parse_args(argv)
    outer = os.environ if environ is None else environ

    async def run() -> list[str] | None:
        url = await (_server_url(outer, set_up) if ns.from_credentials else prepare())
        if url is None:
            return None
        return await retriage(url, ns.workspace, ask=ns.ask, tenant=tenant, clock=clock)

    try:
        lines = asyncio.run(run())
    except server_core.NotReadyError as exc:
        print(f"email-retriage: not started: {exc}.")
        return 1
    except StoreError as exc:
        print(f"email-retriage: the database could not be used ({exc.code.value}); nothing was asked.")
        return 1
    if lines is None:
        print("email-retriage: the laptop database is not running. Start it: python -m tools.laptop_db up")
        return 1
    for line in lines:
        print(line)
    return 1 if lines[0].startswith(NO_PROJECT) else 0


if __name__ == "__main__":
    sys.exit(main())
