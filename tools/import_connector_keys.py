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
  allows no write probe, and neither does Stripe (a restricted key's writes
  cannot be tried safely), so each is imported only with ``--attest paddle`` /
  ``--attest stripe``: the owner's word that the key was made with only the
  read permissions listed (without it the import says
  ``connections.needs_attestation`` and stores nothing);
- a key that passes is sealed with the server's own vault master key, with its
  connection and its audit entry, in one transaction. Every item is audited as
  ``system:server-import``: there is no Windows Hello on the server, and this
  one-time import is the exception the CEO accepted (5 Dec 2026, F21 log);
- a service already connected to its project is left alone, so running it twice
  is safe. Nothing is printed but names, services and plain verdicts: never a key.

Run it once, by hand, as the service's user with its credentials (systemd-run
with the same ``LoadCredentialEncrypted=`` lines), then restart the service:
each imported key's flag then says "already in the vault, ignored".

``--model-key`` does the model's key instead of the connector keys
(:mod:`agentzaaheen.core.policy.model_local_key`): our server's llama-servers
are started with ``--api-key-file`` and answer only calls that carry the key,
even from the server itself. It reads the credential ``llm_api_key`` (the same
file the llama-servers read), seals it in our model's key slot and gives the
imported model hosts at ``http://127.0.0.1`` that slot, with one audit entry,
as ``system:server-import``. The key goes over plain http only to this machine.
Running it again changes nothing and says so.

``--service-keys`` does the keys our server holds **only** as systemd
credentials instead (ADR-047 slice 5b-1,
:mod:`agentzaaheen.core.policy.service_key_import`), so a move to the
self-host bundle, which has no credentials, keeps them: the Exa and Tavily
search keys, the Healthchecks read key and the Grafana write token (the
service keys), and the ntfy topic, the briefing ping and the checker's D1 read
key with its id from ``checker-db.txt`` in ``--config`` (the alert keys). Each
one present is checked by the page's own rule and sealed into exactly the slot
the page uses (Customize, Settings, Service keys / Alerts), in one
transaction, with one audit entry per key; one already in the vault is left as
it is ("already in the vault, ignored"), so running it twice changes nothing
and a value saved on the page is never replaced. No value is ever printed.
This is the **third and last** use of ``system:server-import``, accepted by the
CEO in ADR-SEC-018 §5 (10 Dec 2026): these values are already trusted on this
box as root-provided credentials. Afterwards the credentials still win at
start (nothing changes on the server); they can be removed from the unit once
the page shows each key saved.

Usage:
    python -m tools.import_connector_keys --from-credentials [--attest paddle] [--attest stripe]
        [--config DIR]
    python -m tools.import_connector_keys --from-credentials --model-key
    python -m tools.import_connector_keys --from-credentials --service-keys [--config DIR]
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
from typing import cast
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
from agentzaaheen.core.policy.alert_keys import AlertSetting, AlertValue
from agentzaaheen.core.policy.model_local_key import LocalKeyResult, LocalKeyVerdict, key_local_hosts
from agentzaaheen.core.policy.service_key_import import (
    ImportedKey,
    ImportVerdict,
    WantedKey,
    alert_wanted,
    import_server_keys,
    service_wanted,
)
from agentzaaheen.core.policy.service_keys import ServiceSetting
from agentzaaheen.core.registry import load_registry
from agentzaaheen.core.store import Database, DatabaseSettings, StoreError, WorkspaceRow, WorkspaceRows
from agentzaaheen.core.vault import Keyring
from tools import config_folder, laptop_db, server_core, vault_key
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
# Our model's own key: the systemd credential the server's llama-servers read with --api-key-file.
MODEL_KEY = "llm_api_key"

Clock = Callable[[], datetime]
# The credential-only keys that become page settings (--service-keys): the credential, and its setting.
SERVICE_CREDENTIALS = (
    (config_folder.EXA_KEY, ServiceSetting.EXA),
    (config_folder.TAVILY_KEY, ServiceSetting.TAVILY),
    (config_folder.HEALTHCHECKS_KEY, ServiceSetting.HEALTHCHECKS),
    (config_folder.OTEL_TOKEN, ServiceSetting.TRACES),
)
ALERT_CREDENTIALS = (
    (config_folder.NTFY_TOPIC, AlertSetting.NTFY),
    (config_folder.BRIEFING_PING, AlertSetting.HEALTHCHECKS),
)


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


async def import_model_key(
    db: Database, keyring: Keyring, creds: Mapping[str, str], *, tenant: UUID, clock: Clock
) -> LocalKeyResult:
    """Seal the ``llm_api_key`` credential as our model's key and name it on the local model hosts."""
    return await key_local_hosts(
        db,
        tenant,
        vault_key.CLAUDE_WORKSPACE,
        SecretStr(creds.get(MODEL_KEY, "").strip()),
        slot=vault_key.model_key_slot(db, keyring),
        sealer=KeySealer(keyring),
        now=clock(),
    )


def said_model_key(result: LocalKeyResult) -> int:
    """Print what the model key step did, in plain words (never the key); 1 if it did not do it."""
    if result.verdict is LocalKeyVerdict.BAD_KEY:
        print(
            f"model key: NOT imported: the credential {MODEL_KEY} is not a key our model could have"
            f" ({result.why}). Nothing was changed; check the file the llama-servers read."
        )
        return 1
    if result.verdict is LocalKeyVerdict.CHANGED_MEANWHILE:
        print(
            "model key: NOT imported: a model host changed while this ran (perhaps on the Models page)."
            " Nothing was changed; run it again."
        )
        return 1
    if result.verdict is LocalKeyVerdict.NOTHING_TO_DO:
        print(
            "model key: nothing to do: the same key is already in the vault and every local model host"
            " already names it. Nothing was changed."
        )
        return 0
    if result.sealed:
        print("model key: sealed the model's key in the vault (our server model's key slot).")
    else:
        print("model key: the vault already held this very key; it was left as it is.")
    if result.hosts:
        print(
            f"model key: {', '.join(result.hosts)} now send the key with every call (to 127.0.0.1 only;"
            " it never leaves this machine). Each was replaced by a copy with its jobs, and is tested again"
            " soon after the next start."
        )
    else:
        print("model key: no local model host needed it (each already names the key, or none is imported).")
    print("model key: one audit entry says so (system:server-import). Restart the service to use it.")
    return 0


def service_keys_wanted(creds: Mapping[str, str], config: Path) -> tuple[list[WantedKey], list[str]]:
    """The credential-only keys present in ``creds`` (the checker's with ``checker-db.txt``), and notes.

    The notes say, in plain words, each key that is not there and why it is not tried. Never a value.
    """
    wanted: list[WantedKey] = []
    notes: list[str] = []
    for name, alert in ALERT_CREDENTIALS:
        if raw := creds.get(name, "").strip():
            wanted.append(alert_wanted(alert, AlertValue(SecretStr(raw)), name))
        else:
            notes.append(f"{name} is not among the credentials")
    checker_key = creds.get(config_folder.CHECKER_KEY, "").strip()
    checker_file = config / config_folder.CHECKER_DB
    if not checker_key:
        notes.append(f"{config_folder.CHECKER_KEY} is not among the credentials")
    elif not checker_file.is_file():
        notes.append(
            f"{config_folder.CHECKER_KEY} is there but {checker_file} is not, so the checker's id is unknown"
        )
    else:
        checker_db = checker_file.read_text(encoding="utf-8").strip()
        source = f"{config_folder.CHECKER_KEY} + {config_folder.CHECKER_DB}"
        checker = AlertValue(SecretStr(checker_key), checker_db)
        wanted.append(alert_wanted(AlertSetting.CHECKER, checker, source))
    for name, service in SERVICE_CREDENTIALS:
        if raw := creds.get(name, "").strip():
            wanted.append(service_wanted(service, SecretStr(raw), name))
        else:
            notes.append(f"{name} is not among the credentials")
    return wanted, notes


async def import_service_keys(  # noqa: PLR0913  # the database, the vault, the keys, where, whose, when
    db: Database,
    keyring: Keyring,
    creds: Mapping[str, str],
    *,
    config: Path,
    tenant: UUID,
    clock: Clock,
) -> tuple[list[ImportedKey], list[str]]:
    """Seal every credential-only key present into the page's own slot in the install's workspace."""
    wanted, notes = service_keys_wanted(creds, config)
    if not wanted:
        return [], notes
    done = await import_server_keys(
        db, tenant, vault_key.CLAUDE_WORKSPACE, wanted, sealer=KeySealer(keyring), now=clock()
    )
    return done, notes


def said_service_keys(done: Sequence[ImportedKey], notes: Sequence[str]) -> int:
    """Print what the service keys step did, in plain words (never a value); 1 if a key was refused."""
    for key in done:
        where = f"{key.label} (from {key.source})"
        if key.verdict is ImportVerdict.IMPORTED:
            print(f"service keys: sealed {where} into the page's own slot.")
        elif key.verdict is ImportVerdict.ALREADY:
            print(f"service keys: {where} is already in the vault, ignored (the saved value is kept).")
        else:
            print(
                f"service keys: NOT imported {where} ({key.problem}): the page's rule refuses it."
                " Nothing was sealed for it; check the credential."
            )
    for note in notes:
        print(f"service keys: skipped: {note}.")
    imported = sum(1 for key in done if key.verdict is ImportVerdict.IMPORTED)
    refused = sum(1 for key in done if key.verdict is ImportVerdict.BAD_VALUE)
    print(
        f"service keys: {imported} sealed, {len(done) - imported - refused} already in the vault,"
        f" {refused} refused, {len(notes)} skipped."
    )
    if imported:
        print(
            "service keys: one audit entry per sealed key (system:server-import). The credentials still"
            " win at start, so nothing changes on this server; the page now shows each key saved."
        )
    return 1 if refused else 0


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
        choices=["paddle", "stripe"],
        help="your word that this service's key has only the read permissions listed (no write probe exists"
        " for Paddle or Stripe)",
    )
    parser.add_argument(
        "--model-key",
        action="store_true",
        help=f"instead of the connector keys: seal our model's key (the credential {MODEL_KEY}) and give the"
        " model hosts at http://127.0.0.1 that key (our llama-servers answer only calls with it)",
    )
    parser.add_argument(
        "--service-keys",
        action="store_true",
        help="instead of the connector keys: seal the keys held only as credentials (Exa, Tavily,"
        " Healthchecks read, Grafana write, ntfy topic, briefing ping, the checker's D1 key with"
        " checker-db.txt) into the page's own slots, once",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=server_core.CONFIG,
        help="the folder with supabase.yaml (and checker-db.txt for --service-keys)",
    )
    return parser


def _asked(ns: argparse.Namespace) -> int | None:
    """2 (after saying why) when the options ask for nothing this can do; else ``None``."""
    if not ns.from_credentials:
        print("import: say where the keys are: --from-credentials (the systemd credentials).")
        return 2
    if ns.model_key and ns.service_keys:
        print("import: one at a time: --model-key or --service-keys, not both.")
        return 2
    return None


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
    if (asked := _asked(ns)) is not None:
        return asked
    outer = os.environ if environ is None else environ
    try:
        if not outer.get(server_core.CREDENTIALS):
            raise server_core.NotReadyError(
                "no credentials from systemd; run this with the service's credentials"
            )
        creds = server_core.credentials(Path(outer[server_core.CREDENTIALS]))
        needs = (server_core.DB_PASSWORD, server_core.VAULT_KEY, *([MODEL_KEY] if ns.model_key else []))
        for needed in needs:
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

        async def run() -> (
            tuple[list[ImportLine], list[Skipped]] | LocalKeyResult | tuple[list[ImportedKey], list[str]]
        ):
            url = await prepare(server_core.admin_url(creds[server_core.DB_PASSWORD]))
            db = await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=2))
            try:
                if ns.model_key:
                    return await import_model_key(
                        db, keyring, creds, tenant=laptop_db.LAPTOP_TENANT, clock=clock
                    )
                if ns.service_keys:
                    return await import_service_keys(
                        db, keyring, creds, config=ns.config, tenant=laptop_db.LAPTOP_TENANT, clock=clock
                    )
                return await import_keys(
                    db, keyring, creds, config=ns.config, attest=frozenset(ns.attest), found=found,
                    tenant=laptop_db.LAPTOP_TENANT, transport=transport, clock=clock,
                )  # fmt: skip
            finally:
                await db.close()

        try:
            done = asyncio.run(run())
        except StoreError as exc:
            print(
                f"import: the server's database could not be used ({exc.code.value}); nothing was imported."
            )
            return 1
    return _said_all(done, service_keys=ns.service_keys, found=found)


def _said_all(
    done: tuple[list[ImportLine], list[Skipped]] | LocalKeyResult | tuple[list[ImportedKey], list[str]],
    *,
    service_keys: bool,
    found: Connectables,
) -> int:
    """Print what the step that ran did (the model key, the service keys or the connector keys)."""
    if isinstance(done, LocalKeyResult):
        return said_model_key(done)
    if service_keys:
        keys, notes = cast("tuple[list[ImportedKey], list[str]]", done)
        return said_service_keys(keys, notes)
    lines, skipped = cast("tuple[list[ImportLine], list[Skipped]]", done)
    return said(lines, skipped, found)


if __name__ == "__main__":
    sys.exit(main())
