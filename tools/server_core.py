"""Agent Zaaheen on our server (F17 slice 7): the dashboard program, run by systemd, on 127.0.0.1 only.

The server is on all day, so the 05:00 summaries and the 07:00 briefing can be
made there instead of on the laptop. This starts the same program the laptop
runs (``tools.dashboard --switches``), with three differences:

- **Secrets come from systemd credentials**, never from files we write or
  from the environment: systemd decrypts each one into ``$CREDENTIALS_DIRECTORY``
  for this service only. ``postgres_password`` opens the server's Postgres,
  ``vault_key`` is the server's own vault master key, and each credential
  named in capitals (``PADDLE_LIVE_API_KEY_ZAAHEEN``, ``SUPABASE_READ_TOKEN_*``
  …) is handed to the dashboard under that name, as the laptop's env vars are.
- **The database** is the server's Postgres on 127.0.0.1, set up the same way
  as the laptop's (roles, migrations, the tenant and the install's own workspace;
  our projects are already in it, and a fresh install starts with none).
- **Nothing reaches the phone unless ``--send`` is given.** The laptop sends
  the alerts and the briefing until the server has proved itself; two senders
  would mean two of everything. With ``--send`` the ntfy topic and the
  Healthchecks briefing ping are used, if their credentials are there.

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

from tools import dashboard, laptop_db

CREDENTIALS = "CREDENTIALS_DIRECTORY"
DB_PASSWORD = "postgres_password"  # noqa: S105  # nosec B105  # a credential's name, not a secret
VAULT_KEY = "vault_key"
DB_HOST = "127.0.0.1"
DB_PORT = 5432
CONFIG = Path("/opt/agentzaaheen/config")
LOG_DIR = Path("/var/log/agentzaaheen")
PAGE = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Agent Zaaheen server</title></head>'
    "<body><p>Agent Zaaheen is running on the server: it makes the daily summaries and the morning"
    " briefing. There is no dashboard page here yet; use the laptop's.</p></body></html>\n"
)
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")
# Which credential turns on which reader; the Supabase tokens are named inside supabase.yaml.
PADDLE_KEY = "PADDLE_LIVE_API_KEY_ZAAHEEN"
GITHUB_TOKEN = "GITHUB_READ_TOKEN_AGENTZAAHEEN"  # noqa: S105  # nosec B105  # a credential's name, not a secret
READERS = {
    PADDLE_KEY: "--paddle-key-env",
    GITHUB_TOKEN: "--github-token-env",
}
# Uptime targets need the checker's D1 key, slo.yaml and which D1 (checker-db.txt: ACCOUNT_ID/DATABASE_ID).
CHECKER_KEY = "CLOUDFLARE_D1_READ_TOKEN_AGENTZAAHEEN"
SENDERS = {
    "AGENTZAAHEEN_NTFY_TOPIC": "--ntfy-topic-env",
    "AGENTZAAHEEN_BRIEFING_PING_URL": "--briefing-ping-env",
}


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


def plan(
    creds: Mapping[str, str], vault_key: Path, config: Path, *, send: bool, pages: bool = False
) -> tuple[list[str], dict[str, str]]:
    """The dashboard's options and the environment it reads its keys from.

    ``pages``: the real UI is served, so sign-in is on; otherwise none is (ADR-SEC-010).
    """
    for needed in (DB_PASSWORD, VAULT_KEY):
        if not creds.get(needed):
            raise NotReadyError(f"the credential {needed} is missing")
    env = {name: value for name, value in creds.items() if ENV_NAME.match(name) and value}
    argv = ["--switches", "--vault-key", str(vault_key), "--log-dir", str(LOG_DIR)]
    if not pages:
        # No sign-in: this copy serves no pages and answers only on 127.0.0.1 (ADR-SEC-010).
        argv.insert(1, "--no-sign-in")
    for name, option in READERS.items():
        if name in env:
            argv += [option, name]
    for option, file in (
        ("--uptime", "uptime.yaml"),
        ("--supabase", "supabase.yaml"),
        ("--keys", "keys.yaml"),
    ):
        if (config / file).is_file():
            argv += [option, str(config / file)]
    checker_db = config / "checker-db.txt"
    if CHECKER_KEY in env and (config / "slo.yaml").is_file() and checker_db.is_file():
        argv += ["--slo", str(config / "slo.yaml"), "--checker-db-key-env", CHECKER_KEY]
        argv += ["--checker-db", checker_db.read_text(encoding="utf-8").strip()]
    if send:
        for name, option in SENDERS.items():
            if name in env:
                argv += [option, name]
    return argv, env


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
        help="the folder with uptime.yaml, supabase.yaml, keys.yaml, slo.yaml and checker-db.txt",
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

    async def prepare() -> SecretStr | None:
        return await laptop_db.set_up(admin_url(password))

    with tempfile.TemporaryDirectory(prefix="agentzaaheen-") as private:  # 0700, removed on exit
        folder = Path(private)
        try:
            options, env = plan(creds, folder / VAULT_KEY, ns.config, send=ns.send, pages=ns.ui is not None)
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
        print(
            f"server: starting with {len(env)} keys; phone {'on' if ns.send else 'off (the laptop sends)'}; "
            f"{'the dashboard with sign-in' if ns.ui is not None else 'no pages, no sign-in'}."
        )
        result: int = start(options, environ=env, static_dir=static, prepare=prepare)
    return result


if __name__ == "__main__":
    sys.exit(main())
