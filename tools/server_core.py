"""Agent Zaaheen on our server (F17 slice 7): the dashboard program, run by systemd, on 127.0.0.1 only.

The server is on all day, and it is the only live copy (the laptop's copy is
retired): it does everything the laptop's copy did. This starts the same
program (``tools.dashboard --switches``) with what is in the config folder and
the service's credentials, with these differences:

- **Secrets come from systemd credentials**, never from files we write or
  from the environment: systemd decrypts each one into ``$CREDENTIALS_DIRECTORY``
  for this service only. ``postgres_password`` opens the server's Postgres,
  ``vault_key`` is the server's own vault master key, and each credential
  named in capitals (``PADDLE_LIVE_API_KEY_ZAAHEEN``, ``SUPABASE_READ_TOKEN_*``
  …) is handed to the dashboard under that name, as the laptop's env vars are.
- **The database** is the server's Postgres on 127.0.0.1, set up the same way
  as the laptop's (roles, migrations, the tenant and the install's own workspace;
  our projects are already in it, and a fresh install starts with none).
- **Nothing reaches the phone unless ``--send`` is given.** With ``--send`` the
  ntfy topic and the Healthchecks briefing ping are used: each from its
  credential (``AGENTZAAHEEN_NTFY_TOPIC``, ``AGENTZAAHEEN_BRIEFING_PING_URL``)
  if there is one, else as the owner saved it on the page (Customize, Settings,
  Alerts: sealed in the vault, ADR-047 slice 2). The checker's D1 key and id
  for ``slo.yaml`` work the same way. **A credential always wins**, so a
  server that has them keeps working unchanged; once the same values are saved
  on the page, the credentials can be removed from the unit (the page then
  stops saying "a server credential is used instead"). The dashboard reads the
  saved values at start, so a change on the page is used after a restart.

**What is read, and from where.** Each part is turned on only when what it
needs is there, and left out (said once at start, when that is a surprise)
otherwise; the config folder is ``/opt/agentzaaheen/config`` unless ``--config``.
Which file turns on which option is ``tools.config_folder``, shared with the
self-host bundle (ADR-047), so the bundle reads the same files the same way:

- ``uptime.yaml``, ``supabase.yaml``, ``keys.yaml``, ``domains.yaml``,
  ``fixes.yaml``, ``healthchecks.yaml``, ``knowledge.yaml`` (each project's
  product documents, read from its GitHub repository) and the ``briefs/``
  folder: handed on as the laptop's options of the same names.
- ``slo.yaml`` with ``checker-db.txt`` (``ACCOUNT_ID/DATABASE_ID``) and the
  checker's D1 key (either may instead be saved on the page): the uptime targets.
- ``company-knowledge.yaml`` (our own documents, for the Board's chat): its
  paths are read from the documents folder (``--docs-root``, by default
  ``/opt/agentzaaheen/docs-root``, holding ``docs/…`` as the repository folder
  does on the laptop), handed on as ``--company-root``. The app folder is a
  clean copy of the code and our documents are never in git, so they get their
  own folder rather than a path next to the list.
- ``model-hosts.yaml``: the first start's model hosts (ADR-046)::

      chat: http://127.0.0.1:8766     # required
      embed: http://127.0.0.1:8767    # the meaning model, if it has its own address
      search: http://127.0.0.1:8768   # our own SearXNG, if it has its own address
      key: true                       # the model servers answer only calls with their key

  handed on as ``--model-url``, ``--embed-url`` and ``--search-url`` with
  ``--meaning``; ``key: true`` adds ``--model-key-local``: the chat and meaning
  hosts then name our server model's key slot (the llama-servers are started
  with ``--api-key-file``; seal the key once with
  ``tools.import_connector_keys --model-key``). SearXNG takes none. The
  dashboard writes them as the tenant's hosts **once**, while it has none
  (loopback is private, so customer data, documents and search words may go
  there); from then on Customize → Models decides, so
  moving the model to another machine is a change on that page. The one
  exception: a host written from here that nobody changed on the page follows
  a new address here, at the next start, when its trust and key stay the same
  (ADR-047 slice 5d). Keep the file: it still turns meaning search on.
- ``otel.txt`` (``endpoint=…`` and ``user=…`` lines) with the key
  ``GRAFANA_WRITE_TOKEN_AGENTZAAHEEN``: traces to Grafana.
- The keys ``HEALTHCHECKS_READ_KEY_AGENTZAAHEEN``,
  ``EXA_API_KEY_AGENTZAAHEEN`` and ``TAVILY_API_KEY_AGENTZAAHEEN`` turn on
  the Healthchecks reader and the two outside web searches.
- **The service keys** (those four: ADR-047 slice 5b-1) work like the alert
  keys: each from its credential if there is one (**a credential always
  wins**), else as the owner saved it on the page (Customize, Settings,
  Service keys: sealed in the vault), else that part is off and the log says
  so. ``tools.import_connector_keys --service-keys`` seals the credentials'
  values into the page's slots once, so a move to the bundle keeps them.
- **What the app keeps** (the customer-name key, made on the Customize page,
  and the monthly search counts) goes in the state folder: ``$STATE_DIRECTORY``
  (systemd's ``StateDirectory=agentzaaheen``), else ``--state``, by default
  ``/var/lib/agentzaaheen``. The service's user has no home folder, so the
  laptop's defaults cannot be used here.
- **Never** ``--folders``: folders are the laptop's only (F18, ADR-SEC-012).
- **Standby (ADR-047)**: while the state folder holds the file ``standby``, the
  copy serves its page and checks but reads no mailbox, sends nothing and runs
  no timed job (``tools.dashboard_standby``), so a rehearsal copy can run next
  to the live one. ``--standby`` writes the file before the start; Go live on
  the page (the owner's passkey) removes it, with no restart.

**Keys move into the vault once (F21).** ``tools.import_connector_keys
--from-credentials`` (run by hand, once) reads the same credentials, proves
each key read-only exactly as the Connect page does, and seals the ones that
pass in the server's vault as connections (audited as ``system:server-import``,
the CEO's accepted exception to Windows Hello, 5 Dec 2026). From the next start
each imported key's flag says "already in the vault, ignored" and the
connection serves its card; the credentials stay until a later release.

**Pages only with sign-in.** Without ``--ui`` there is no web page: a one-line
placeholder (written at start, since HTML files are never committed) is served
instead of the built UI, so Node is not needed on the server, and sign-in stays
off (``--no-sign-in``: the copy answers only on 127.0.0.1 and shows nothing).
With ``--ui DIR`` (the built UI, ``apps/dashboard/dist`` copied there) the real
dashboard is served **and sign-in is always on**: a page is never shown without
a passkey (ADR-SEC-010). The owner's first passkey is made at
http://localhost through an SSH tunnel (``ssh -L 8765:127.0.0.1:8765``), and
``--recover-owner [USER_ID]`` / ``--keep-other-passkeys`` are handed on as on
the laptop, so the owner's passkey for the site address (ADR-042 §8) can be
made with the code written to the service's log.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from urllib.parse import quote

from pydantic import SecretStr

from tools import config_folder, dashboard, laptop_db
from tools.standby_file import FILE_NAME as STANDBY_FILE
from tools.standby_file import put_standby_file

CREDENTIALS = "CREDENTIALS_DIRECTORY"
STATE = "STATE_DIRECTORY"  # set by systemd when the unit says StateDirectory=agentzaaheen
DB_PASSWORD = "postgres_password"  # noqa: S105  # nosec B105  # a credential's name, not a secret
VAULT_KEY = "vault_key"
DB_HOST = "127.0.0.1"
DB_PORT = 5432
CONFIG = Path("/opt/agentzaaheen/config")
DOCS_ROOT = Path("/opt/agentzaaheen/docs-root")
STATE_DIR = Path("/var/lib/agentzaaheen")
LOG_DIR = Path("/var/log/agentzaaheen")
PAGE = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Agent Zaaheen server</title></head>'
    "<body><p>Agent Zaaheen is running on the server: it makes the daily summaries and the morning"
    " briefing. There is no dashboard page here; start the service with --ui to serve it.</p></body></html>\n"
)
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")
# Which credential turns on which reader; the Supabase tokens are named inside supabase.yaml.
PADDLE_KEY = "PADDLE_LIVE_API_KEY_ZAAHEEN"
GITHUB_TOKEN = "GITHUB_READ_TOKEN_AGENTZAAHEEN"  # noqa: S105  # nosec B105  # a credential's name, not a secret
# The service keys (Exa, Tavily, Healthchecks read) are always named: ``config_folder.service_key_options``.
READERS = {PADDLE_KEY: "--paddle-key-env", GITHUB_TOKEN: "--github-token-env"}


class NotReadyError(Exception):
    """Something the service needs is missing; the message says what, never a secret."""


def credentials(folder: Path) -> dict[str, str]:
    """Every credential systemd handed us, by name (secrets stay in memory, never printed)."""
    if not folder.is_dir():
        raise NotReadyError(f"no credentials folder at {folder}; run this only as the systemd service")
    return {f.name: f.read_text(encoding="utf-8").strip() for f in sorted(folder.iterdir()) if f.is_file()}


def admin_url(password: str) -> str:
    """The server Postgres's admin address (the password quoted, so any character is safe)."""
    return f"postgresql://postgres:{quote(password, safe='')}@{DB_HOST}:{DB_PORT}/postgres"


def private_copy(text: str, folder: Path) -> Path:
    """``text`` in a new file only this user can read (the vault refuses a key file anyone else can).

    systemd hands credentials over owned by root with read access for this service, which the
    vault rightly refuses; this copy is ours alone and lives in the service's private /tmp.
    """
    path = folder / VAULT_KEY
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as out:
        out.write(text + "\n")
    return path


def _left_out(text: str) -> None:
    """Say once at start that a part is left out, why, and what turns it on."""
    print(f"server: {text}.")


def plan(  # noqa: PLR0913  # the credentials, the vault key, the folders, and two switches
    creds: Mapping[str, str],
    vault_key: Path,
    config: Path,
    *,
    send: bool,
    pages: bool = False,
    state: Path = STATE_DIR,
    docs_root: Path = DOCS_ROOT,
) -> tuple[list[str], dict[str, str]]:
    """The dashboard's options and the environment it reads its keys from.

    ``pages``: the real UI is served, so sign-in is on; otherwise none is (ADR-SEC-010). ``state`` is
    where the app keeps what it makes; ``docs_root`` is where our own documents are read from.
    """
    for needed in (DB_PASSWORD, VAULT_KEY):
        if not creds.get(needed):
            raise NotReadyError(f"the credential {needed} is missing")
    env = {name: value for name, value in creds.items() if ENV_NAME.match(name) and value}
    argv = ["--switches", "--vault-key", str(vault_key), "--log-dir", str(LOG_DIR)]
    if not pages:
        # No sign-in: this copy serves no pages and answers only on 127.0.0.1 (ADR-SEC-010).
        argv.insert(1, "--no-sign-in")
    # The service's user has no home folder: what the app keeps lives in the state folder.
    argv += ["--names-key", str(state / "keys" / "names.key")]
    argv += ["--search-usage", str(state / "search" / "usage.json")]
    argv += ["--standby-file", str(state / STANDBY_FILE)]  # honoured whenever the file is there (ADR-047)
    for name, option in READERS.items():
        if name in env:
            argv += [option, name]
    argv += config_folder.service_key_options()
    argv += _config_options(config, docs_root)
    argv += config_folder.sender_options(send=send)
    return argv, env


def _config_options(config: Path, docs_root: Path) -> list[str]:
    """What the config folder turns on (``tools.config_folder``, shared with the bundle)."""
    try:
        return config_folder.options(config, docs_root, left_out=_left_out)
    except config_folder.ConfigError as exc:
        raise NotReadyError(str(exc)) from None


def _state_ready(state: Path, *, standby: bool) -> None:
    """Say a missing state folder; with ``standby`` leave the standby file there (raises if it cannot)."""
    if not state.is_dir():
        if standby:
            raise NotReadyError(f"--standby keeps its file in the state folder {state}, which is missing")
        _left_out(
            f"the state folder {state} is missing, so the customer-name key cannot be made and email"
            " drafts are held; add StateDirectory=agentzaaheen to the unit (or give --state) and restart"
        )
    elif standby:
        put_standby_file(state / STANDBY_FILE)
        print(
            "server: --standby, so this copy starts in standby: it reads no mailbox, sends nothing and"
            " runs no timed job until the owner presses Go live on the page."
        )


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    start: Callable[..., int] = dashboard.main,
) -> int:
    """Start Agent Zaaheen on the server; 1 (after saying why) if something it needs is missing."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--send", action="store_true", help="send alerts and the briefing to the phone")
    parser.add_argument(
        "--config",
        type=Path,
        default=CONFIG,
        help="the folder with the lists (uptime.yaml, model-hosts.yaml, otel.txt …; see the module's notes)",
    )
    parser.add_argument(
        "--docs-root",
        type=Path,
        default=DOCS_ROOT,
        help="the folder company-knowledge.yaml's paths are read from (it holds docs/...)",
    )
    parser.add_argument(
        "--state",
        type=Path,
        help=f"where the app keeps what it makes (default: $STATE_DIRECTORY, else {STATE_DIR})",
    )
    parser.add_argument(
        "--ui",
        type=Path,
        help="the built dashboard UI (a folder with index.html): serve it, with sign-in always on",
    )
    parser.add_argument(
        "--recover-owner",
        nargs="?",
        const="",
        default=None,
        metavar="USER_ID",
        help="with --ui: a new owner passkey by a one-time code written to the log",
    )
    parser.add_argument(
        "--keep-other-passkeys",
        action="store_true",
        help="with --recover-owner: keep the owner's other passkeys working",
    )
    parser.add_argument(
        "--standby",
        action="store_true",
        help="start in standby (a rehearsal copy): no mailbox read, nothing sent, no timed job, until the"
        " owner presses Go live on the page",
    )
    ns = parser.parse_args(argv)
    if ns.recover_owner is not None and ns.ui is None:
        print("server: not started: --recover-owner needs --ui (with no pages there is no sign-in page).")
        return 1
    if ns.keep_other_passkeys and ns.recover_owner is None:
        print("server: not started: --keep-other-passkeys only goes with --recover-owner.")
        return 1
    if ns.ui is not None and not (ns.ui / "index.html").is_file():
        print(f"server: not started: no built UI at {ns.ui} (copy apps/dashboard/dist there).")
        return 1
    outer = os.environ if environ is None else environ
    try:
        if not outer.get(CREDENTIALS):
            raise NotReadyError("no credentials from systemd; run this only as the systemd service")
        creds = credentials(Path(outer[CREDENTIALS]))
    except NotReadyError as exc:
        print(f"server: not started: {exc}.")
        return 1
    password = creds.get(DB_PASSWORD, "")
    state = ns.state or Path(outer.get(STATE) or STATE_DIR)

    async def prepare() -> SecretStr | None:
        return await laptop_db.set_up(admin_url(password))

    with tempfile.TemporaryDirectory(prefix="agentzaaheen-") as private:  # 0700, removed on exit
        folder = Path(private)
        try:
            options, env = plan(
                creds,
                folder / VAULT_KEY,
                ns.config,
                send=ns.send,
                pages=ns.ui is not None,
                state=state,
                docs_root=ns.docs_root,
            )
            _state_ready(state, standby=ns.standby)
        except NotReadyError as exc:
            print(f"server: not started: {exc}.")
            return 1
        private_copy(creds[VAULT_KEY], folder)
        if ns.ui is None:
            (folder / "index.html").write_text(PAGE, encoding="utf-8")
            static = folder
        else:
            static = ns.ui
            if ns.recover_owner is not None:
                options += ["--recover-owner", *([ns.recover_owner] if ns.recover_owner else [])]
                if ns.keep_other_passkeys:
                    options.append("--keep-other-passkeys")
        model = (
            "the first model hosts from model-hosts.yaml (used only while none is saved)"
            if "--model-url" in options
            else "no model-hosts.yaml (only the model hosts saved in Customize, Models)"
        )
        print(
            f"server: starting with {len(env)} keys; phone {'on' if ns.send else 'off (start with --send)'}; "
            f"{'the dashboard with sign-in' if ns.ui is not None else 'no pages, no sign-in'}; {model}."
        )
        result: int = start(options, environ=env, static_dir=static, prepare=prepare)
    return result


if __name__ == "__main__":
    sys.exit(main())
