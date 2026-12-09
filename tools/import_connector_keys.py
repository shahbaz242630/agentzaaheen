"""Move our server's connector keys from its systemd credentials into its vault, once (F21 slice 7).

Before F21 the server's dashboard read Paddle, GitHub and Supabase with keys
systemd hands it as credentials (``tools.server_core``). This moves each such
key into the server's vault as a connection, exactly as the Connect page would:

- the same keys the server reads today: ``PADDLE_LIVE_API_KEY_ZAAHEEN`` for
  Zaaheen's Revenue card, ``STRIPE_READ_KEY_ZAAHEEN_COACHING`` for its Stripe card,
  ``GITHUB_READ_TOKEN_AGENTZAAHEEN`` for each project's
  Code card, and each token the Supabase list (``supabase.yaml``) names;
- each key runs the **full proof**: its shape, its settings, the read probe and
  the write probe (a key that is not proven read-only is not stored). Paddle
  allows no write probe, so it is imported only with ``--attest paddle``: the
  owner's word that the key was made with only the read permissions listed;
- a key that passes is sealed with the server's own vault master key, with its
  connection and its audit entry, in one transaction. Every item is audited as
  ``system:server-import``: there is no Windows Hello on the server, and this
  one-time import is the exception the CEO accepted (5 Dec 2026, F21 log);
- a service already connected to its project is left alone, so running it twice
  is safe. Nothing is printed but names, services and plain verdicts: never a key.

Run it once, by hand, as the service's user with its credentials (systemd-run
with the same ``LoadCredentialEncrypted=`` lines), then restart the service:
each imported key's flag then says "already in the vault, ignored".

Usage:
    python -m tools.import_connector_keys --from-credentials [--attest paddle] [--config DIR]
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import tempfile
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import httpx
from pydantic import SecretStr

from agentzaaheen.core.broker import KeySealer
from agentzaaheen.core.policy import (
    AttemptLimiter,
    ConnectorControl,
    ImportItem,
    ImportLine,
    KeyImport,
    WorkspaceControl,
)
from agentzaaheen.core.registry import load_registry
from agentzaaheen.core.store import Database, DatabaseSettings, StoreError, WorkspaceRow, WorkspaceRows
from agentzaaheen.core.vault import Keyring
from tools import laptop_db, server_core, vault_key
from tools.dashboard_connections import (
    Connectables,
    FlagKey,
    Held,
    connect_plans,
    flag_keys,
    held_keys,
    probe_opener,
    usable_key,
)
from tools.dashboard_supabase import supabase_list

PLUGINS_ROOT = Path(__file__).resolve().parent.parent / "src" / "agentzaaheen" / "plugins"
SUPABASE_LIST = "supabase.yaml"
# The laptop's restricted read-only Stripe key, handed to the server as a credential of the same name.
STRIPE_KEY = "STRIPE_READ_KEY_ZAAHEEN_COACHING"

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    """The time now, in UTC."""
    return datetime.now(UTC)


@dataclass(frozen=True)
class Skipped:
    """A key that was not tried, and why in plain words."""

    key: FlagKey
    why: str


def server_keys(
    creds: Mapping[str, str], config: Path, projects: Sequence[str], repos: Mapping[str, str]
) -> list[FlagKey]:
    """The keys the server's dashboard reads today, from its credentials, its Supabase list and ``repos``.

    ``repos`` is the repository each project reads, as saved with the project in the database.
    """
    supabase = config / SUPABASE_LIST
    backends = supabase_list(supabase if supabase.is_file() else None, projects)
    return flag_keys(
        paddle_env=server_core.PADDLE_KEY if creds.get(server_core.PADDLE_KEY) else None,
        github_env=server_core.GITHUB_TOKEN if creds.get(server_core.GITHUB_TOKEN) else None,
        stripe_env=STRIPE_KEY if creds.get(STRIPE_KEY) else None,
        repos={project: repo for project, repo in repos.items() if project in projects},
        backends=backends,
    )


def plan_items(  # noqa: PLR0913  # the keys, where they are, what can be connected, and the owner's word
    keys: Sequence[FlagKey],
    creds: Mapping[str, str],
    *,
    workspaces: Sequence[WorkspaceRow],
    held: Held,
    found: Connectables,
    attest: frozenset[str],
) -> tuple[list[ImportItem], list[Skipped]]:
    """What to import, and what not to try (and why). The credentials are read here, never printed."""
    by_slug = {workspace.slug: workspace for workspace in workspaces}
    items: list[ImportItem] = []
    skipped: list[Skipped] = []
    for key in keys:
        plan = found.plans.get(key.connector)
        workspace = by_slug.get(key.project)
        raw = creds.get(key.env, "").strip()
        why = None
        if plan is None:
            why = "this service cannot be connected here"
        elif workspace is None:
            why = "the project is not on this server"
        elif (key.project, key.connector) in held:
            why = "already in the vault"
        elif not raw:
            why = f"the credential {key.env} is empty"
        elif not usable_key(raw) or not plan.spec.key_matches(raw):
            why = f"the credential {key.env} is not a {plan.spec.key_label}"
        if why is not None or plan is None or workspace is None:
            skipped.append(Skipped(key, why or "not usable"))
            continue
        unproven = plan.spec.needs_attestation  # no write probe, or probes plus the owner's word
        items.append(
            ImportItem(
                workspace=workspace,
                connector=key.connector,
                settings=dict(key.settings),
                source=key.env,
                key=SecretStr(raw),
                attested=unproven and key.connector in attest,
            )
        )
    return items, skipped


async def import_keys(  # noqa: PLR0913  # the database, the vault, the keys, and the outside world
    db: Database,
    keyring: Keyring,
    creds: Mapping[str, str],
    *,
    config: Path,
    attest: frozenset[str],
    found: Connectables,
    tenant: UUID,
    transport: httpx.AsyncBaseTransport | None,
    clock: Clock,
) -> tuple[list[ImportLine], list[Skipped]]:
    """Import every key the server reads today that is not in the vault yet."""
    workspaces = await WorkspaceRows(db.scoped(tenant)).workspaces()
    repos = await WorkspaceControl(db, tenant, clock).repos()  # as saved with each project
    keys = server_keys(creds, config, [workspace.slug for workspace in workspaces], repos)
    items, skipped = plan_items(
        keys, creds, workspaces=workspaces, held=await held_keys(db, tenant), found=found, attest=attest
    )
    if not items:
        return [], skipped
    opener = probe_opener(found, transport)
    sealer = KeySealer(keyring)
    limiter = AttemptLimiter()  # unused by an import: it is bounded by the list

    def control_for(workspace: WorkspaceRow) -> ConnectorControl:
        return ConnectorControl(
            db,
            tenant,
            workspace.workspace_id,
            project=workspace.slug,
            plans=found.plans.get,
            opener=opener,
            limiter=limiter,
            sealer=sealer,
            passkeys=None,
        )

    lines = await KeyImport(control_for, passkeys=None).from_server(items, now=clock())
    return lines, skipped


def said(lines: Sequence[ImportLine], skipped: Sequence[Skipped], found: Connectables) -> int:
    """Print each key's result in plain words; 1 if any key tried was refused."""

    def named(connector: str) -> str:
        plan = found.plans.get(connector)
        return connector if plan is None else plan.spec.display_name

    for line in lines:
        where = f"{named(line.connector)} for {line.project} (from {line.source})"
        if line.imported:
            print(f"import: imported {where}: {line.outcome.says}")
        else:
            print(f"import: NOT imported {where} ({line.outcome.verdict.value}): {line.outcome.says}")
    for skip in skipped:
        print(f"import: skipped {named(skip.key.connector)} for {skip.key.project}: {skip.why}.")
    done = sum(1 for line in lines if line.imported)
    print(f"import: {done} imported, {len(lines) - done} refused, {len(skipped)} skipped.")
    if done:
        print("import: restart the service; each imported key's flag is then ignored.")
    return 1 if len(lines) > done else 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--from-credentials",
        action="store_true",
        help="read the keys from the systemd credentials (the only source; run once, by hand)",
    )
    parser.add_argument(
        "--attest",
        action="append",
        default=[],
        choices=["paddle"],
        help="your word that this service's key has only the read permissions listed (no write probe exists)",
    )
    parser.add_argument(
        "--config", type=Path, default=server_core.CONFIG, help="the folder with supabase.yaml"
    )
    return parser


def main(  # noqa: PLR0913  # the real world (env, network, clock, database) is injectable for tests
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    clock: Clock = utc_now,
    prepare: Callable[[str], Awaitable[SecretStr]] = laptop_db.set_up,
    plugins_root: Path = PLUGINS_ROOT,
) -> int:
    """Import the server's keys into its vault; 1 (after saying why) if it could not, or a key was refused."""
    ns = _parser().parse_args(argv)
    if not ns.from_credentials:
        print("import: say where the keys are: --from-credentials (the systemd credentials).")
        return 2
    outer = os.environ if environ is None else environ
    try:
        if not outer.get(server_core.CREDENTIALS):
            raise server_core.NotReadyError(
                "no credentials from systemd; run this with the service's credentials"
            )
        creds = server_core.credentials(Path(outer[server_core.CREDENTIALS]))
        for needed in (server_core.DB_PASSWORD, server_core.VAULT_KEY):
            if not creds.get(needed):
                raise server_core.NotReadyError(f"the credential {needed} is missing")
    except server_core.NotReadyError as exc:
        print(f"import: not started: {exc}.")
        return 1
    registry = load_registry(plugins_root)
    found = connect_plans(registry, plugins_root)
    with tempfile.TemporaryDirectory(prefix="agentzaaheen-import-") as private:  # 0700, removed on exit
        key_file = server_core.private_copy(creds[server_core.VAULT_KEY], Path(private))
        keyring = vault_key.load_keyring(key_file)
        if keyring is None:
            return 1

        async def run() -> tuple[list[ImportLine], list[Skipped]]:
            url = await prepare(server_core.admin_url(creds[server_core.DB_PASSWORD]))
            db = await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=2))
            try:
                return await import_keys(
                    db, keyring, creds, config=ns.config, attest=frozenset(ns.attest), found=found,
                    tenant=laptop_db.LAPTOP_TENANT, transport=transport, clock=clock,
                )  # fmt: skip
            finally:
                await db.close()

        try:
            lines, skipped = asyncio.run(run())
        except StoreError as exc:
            print(
                f"import: the server's database could not be used ({exc.code.value}); nothing was imported."
            )
            return 1
    return said(lines, skipped, found)


if __name__ == "__main__":
    sys.exit(main())
