"""The laptop database: a small Postgres in Docker that keeps its data, until the server exists (ADR-030).

The dev database (``tools.dev_db``) is throwaway: its data lives in memory and
is gone when it stops. The dashboard's registry switches must be remembered,
so they live here instead, on a Docker volume.

Commands:
    up        start it (creates it the first time; re-uses it after that)
    stop      stop it; its data stays on the volume for next time
    status    say whether it is running

Safety, the same as the dev database:
    - It only ever touches the one container named ``agentzaaheen-laptop-db`` that
      carries our label, and its own volume ``agentzaaheen-laptop-data``.
    - It refuses to start when Docker has less than ``dev_db.MIN_FREE_MB`` free,
      and is capped at ``dev_db.MEMORY_LIMIT_MB``.
    - It listens on 127.0.0.1 only, with a random password, a read-only root
      filesystem, no Linux capabilities and a non-root user.

:func:`prepare` (used by ``tools.dashboard --switches``) sets up the
``agentzaaheen`` database (:func:`set_up`): an owner role that applies the migrations, and a login
role for the dashboard that is a member of the least-privilege ``agentzaaheen_app``
role. Their passwords are derived from the container's own password, so
nothing new is stored anywhere. It also makes sure the install's one tenant
(:data:`LAPTOP_TENANT`) and the install's own workspace (:data:`INSTALL_WORKSPACE`)
exist (ADR-039). Their ids are derived from fixed text, so they are the same on
every run. The same set-up serves our server (``tools.server_core``).

**A fresh install starts with no projects (white label, G4, 5 Dec 2026).**
Nothing here adds a project or a repository: the customer adds their own from
the dashboard ("Add a project"). Our own projects were added by earlier
versions of this set-up and stay in our laptop and server databases untouched;
nothing deletes or renames them.

**The tenant id is kept, on purpose.** Every install uses the same derived
:data:`LAPTOP_TENANT`. It is a row key, not a secret: each install has its own
database and its own vault master key, and row-level security walls tenants
apart inside one database, so two installs sharing the id cannot see each
other. It matters only if two installs' rows were ever merged into one database.
Every saved switch, passkey, sealed key and workspace of ours is keyed by it, and
40-odd places read it as a constant, so generating one per install means
threading the id through the whole dashboard; that is its own slice.
"""

from __future__ import annotations

import argparse
import hashlib
import secrets
import sys
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID, uuid5

import asyncpg
from pydantic import SecretStr

from agentzaaheen.core.policy import link_owner
from agentzaaheen.core.store import Database, DatabaseSettings, WorkspaceRow, WorkspaceRows, migrate
from tools import dev_db

NAME = "agentzaaheen-laptop-db"
LABEL_VALUE = "laptop-db"
VOLUME = "agentzaaheen-laptop-data"
PORT = 55433
DATABASE = "agentzaaheen"
OWNER = "agentzaaheen_owner"
APP = "agentzaaheen_dashboard"
EXIT_OK = dev_db.EXIT_OK
EXIT_ERROR = dev_db.EXIT_ERROR
EXIT_LOW_MEMORY = dev_db.EXIT_LOW_MEMORY

_NAMESPACE = UUID("6ba7b811-9dad-11d1-80b4-00c04fd430c8")  # the URL namespace
# The ids are made from fixed text that keeps the old name for good: change it and every id changes,
# and the saved switches, passkey and workspaces would belong to a tenant no one uses.
LAPTOP_TENANT = uuid5(_NAMESPACE, "yaqzan:laptop")
# The address of the install's own workspace; the dashboard mirrors it (apps/dashboard: INSTALL_WORKSPACE).
INSTALL_SLUG = "agentzaaheen"


def workspace_id(slug: str) -> UUID:
    """The fixed id this set-up gives a workspace it makes (the dashboard gives new projects random ids)."""
    return uuid5(_NAMESPACE, f"yaqzan:laptop:workspace:{slug}")


# Agent Zaaheen itself, on every install: it runs all day, and the keys shared by every project (the Claude
# key, the model key, the server token) and the Board's chat live in it. It is the only workspace made here.
INSTALL_WORKSPACE = WorkspaceRow(
    workspace_id=workspace_id(INSTALL_SLUG), slug=INSTALL_SLUG, name="Agent Zaaheen"
)


def _ours(run: dev_db.Runner) -> str:
    return dev_db.state(run, name=NAME, label_value=LABEL_VALUE)


def _run_args(password: str) -> list[str]:
    uid = "999"  # the postgres user inside the official image
    return [
        "run", "--detach", "--name", NAME, "--label", f"{dev_db.LABEL_KEY}={LABEL_VALUE}",
        "--memory", f"{dev_db.MEMORY_LIMIT_MB}m", "--memory-swap", f"{dev_db.MEMORY_LIMIT_MB}m",
        "--cpus", "1",
        "--pids-limit", "200", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--user", f"{uid}:{uid}",
        "--volume", f"{VOLUME}:/var/lib/postgresql/data",
        "--tmpfs", f"/var/run/postgresql:rw,uid={uid},gid={uid},size=8m",
        "--tmpfs", "/tmp:rw,size=64m",  # noqa: S108  # nosec B108  # inside the container, not on this machine
        "--env", f"POSTGRES_PASSWORD={password}",
        "--publish", f"{dev_db.HOST}:{PORT}:5432",
        dev_db.IMAGE,
        "-c", "shared_buffers=64MB", "-c", "max_connections=50",
    ]  # fmt: skip


def up(run: dev_db.Runner = dev_db.run_docker, sleep: dev_db.Sleeper = time.sleep) -> int:
    """Start the laptop database (creating it the first time). Returns an exit code."""
    current = _ours(run)
    if current == "foreign":
        print(f"laptop-db: a container named {NAME} exists but is not ours. Leaving it alone.")
        return EXIT_ERROR
    if current == "running":
        print("laptop-db: already running.")
        return EXIT_OK
    if not dev_db.enough_memory(run):
        return EXIT_LOW_MEMORY
    # A stopped container keeps its password, which the data on the volume was set up with.
    args = ["start", NAME] if current == "stopped" else _run_args(secrets.token_urlsafe(24))
    code, _ = run(args)
    if code != 0 or not dev_db.wait_ready(run, sleep, name=NAME):
        print("laptop-db: failed to start.")
        return EXIT_ERROR
    print(f"laptop-db: running on {dev_db.HOST}:{PORT} (data kept on the Docker volume {VOLUME}).")
    return EXIT_OK


def stop(run: dev_db.Runner = dev_db.run_docker) -> int:
    """Stop the laptop database; its data stays for next time."""
    current = _ours(run)
    if current == "foreign":
        print(f"laptop-db: a container named {NAME} exists but is not ours. Leaving it alone.")
        return EXIT_ERROR
    if current != "running":
        print("laptop-db: not running.")
        return EXIT_OK
    code, _ = run(["stop", NAME])
    return EXIT_OK if code == 0 else EXIT_ERROR


async def add_vectors(admin_in_database: str) -> None:
    """Add pgvector to the database (meaning search, F12 slice 3): only its admin may add an extension.

    In our image already; adding it again does nothing. Migration 0027 refuses to run without it.
    """
    conn = await asyncpg.connect(admin_in_database)
    try:
        await conn.execute("CREATE EXTENSION IF NOT EXISTS vector SCHEMA public")
    finally:
        await conn.close()


def derived_password(admin_password: str, role: str) -> str:
    """A role's password, derived from the container's own (hex, so it is safe inside DDL)."""
    return hashlib.blake2b(role.encode(), key=admin_password.encode()[:64], digest_size=24).hexdigest()


# The product was called Yaqzan until 25 Oct 2026: a laptop database made then has these names.
_OLD_ROLES = {"yaqzan_owner": OWNER, "yaqzan_dashboard": APP, "yaqzan_app": "agentzaaheen_app"}
_OLD_DATABASE = "yaqzan"


async def adopt_old_names(conn: asyncpg.Connection[asyncpg.Record], database: str = DATABASE) -> None:
    """Rename the old roles and database to today's names, once (the schema is renamed by ``migrate``)."""
    for old, new in _OLD_ROLES.items():
        names = await conn.fetch("SELECT rolname FROM pg_roles WHERE rolname = ANY($1::text[])", [old, new])
        if {r["rolname"] for r in names} == {old}:
            await conn.execute(f"ALTER ROLE {old} RENAME TO {new}")  # constants, never user input
    found = await conn.fetch(
        "SELECT datname FROM pg_database WHERE datname = ANY($1::text[])", [_OLD_DATABASE, database]
    )
    if {r["datname"] for r in found} == {_OLD_DATABASE}:
        await conn.execute(f'ALTER DATABASE "{_OLD_DATABASE}" RENAME TO "{database}"')


async def _ensure_role(
    conn: asyncpg.Connection[asyncpg.Record], name: str, options: str, password: str
) -> None:
    exists = await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", name)
    verb = "ALTER" if exists else "CREATE"
    # Role names are constants and the password is hex derived here, never user input.
    await conn.execute(f"{verb} ROLE {name} {options} PASSWORD '{password}'")


def _url(admin: str, user: str, password: str, database: str) -> str:
    parts = urlsplit(admin)
    return f"postgresql://{user}:{password}@{parts.hostname}:{parts.port}/{database}"


def app_url(admin: str, database: str = DATABASE) -> SecretStr:
    """The dashboard's login URL for the database behind ``admin``, worked out only: nothing is connected to.

    The same URL :func:`set_up` returns (the password derived from the admin's), so a read-only tool
    inside the bundle (``tools.knowledge_check --server``) logs in as the dashboard does without setting
    anything up.
    """
    admin_password = urlsplit(admin).password or ""
    return SecretStr(_url(admin, APP, derived_password(admin_password, APP), database))


async def prepare(run: dev_db.Runner = dev_db.run_docker) -> SecretStr | None:
    """The dashboard's connection URL to the laptop database, set up first; ``None`` if it is not running."""
    admin = dev_db.admin_url(run, name=NAME, label_value=LABEL_VALUE, port=PORT)
    return None if admin is None else await set_up(admin)


async def set_up(admin: str, database: str = DATABASE) -> SecretStr:
    """Set up the roles, ``database``, migrations, the tenant and its workspace; return the dashboard's URL.

    Safe to run every time: roles get their (derived) passwords again, and
    migrations, the tenant and the workspace already there are skipped. No project is added.
    The first run after migration 0035 writes the audit entry linking ``user:chairman`` to the
    owner's user id; later runs find it there and write nothing.
    """
    admin_password = urlsplit(admin).password or ""
    owner_password = derived_password(admin_password, OWNER)
    app_password = derived_password(admin_password, APP)
    conn = await asyncpg.connect(admin)
    try:
        await adopt_old_names(conn, database)
        await _ensure_role(conn, OWNER, "LOGIN CREATEROLE NOSUPERUSER", owner_password)
        if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", database):
            await conn.execute(f'CREATE DATABASE "{database}" OWNER {OWNER}')
    finally:
        await conn.close()
    await add_vectors(urlunsplit(urlsplit(admin)._replace(path=f"/{database}")))
    owner = await Database.open(DatabaseSettings(dsn=SecretStr(_url(admin, OWNER, owner_password, database))))
    try:
        await migrate(owner)
    finally:
        await owner.close()
    conn = await asyncpg.connect(admin)
    try:
        await _ensure_role(conn, APP, "LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEROLE NOCREATEDB", app_password)
        await conn.execute(f"GRANT agentzaaheen_app TO {APP}")
    finally:
        await conn.close()
    url = app_url(admin, database)
    app = await Database.open(DatabaseSettings(dsn=url))
    try:
        workspaces = WorkspaceRows(app.scoped(LAPTOP_TENANT))
        await workspaces.add_tenant("Agent Zaaheen")
        await workspaces.add(INSTALL_WORKSPACE)
        # Once: the audit log says the old owner ``user:chairman`` is now a user with an id (ADR-042).
        await link_owner(app, LAPTOP_TENANT, now=datetime.now(UTC))
    finally:
        await app.close()
    return url


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(prog="laptop_db", description="The laptop database (keeps its data).")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("up")
    sub.add_parser("stop")
    sub.add_parser("status")
    args = parser.parse_args(argv)
    if args.command == "up":
        return up()
    if args.command == "stop":
        return stop()
    print(f"laptop-db: {_ours(dev_db.run_docker)}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
