"""Agent Zaaheen in the self-host bundle (ADR-044): start the dashboard inside its container.

The bundle (``deploy/compose.yaml``) runs two containers: ``db`` (Postgres with
pgvector, never published to the host) and ``app`` (this). This starts the same
program the laptop runs (``tools.dashboard --switches``), set up from the
bundle's settings instead of by hand:

- **The database** is the ``db`` container, reached by its name on the
  bundle's own network. Its password is a Docker Compose secret: the file
  ``deploy/secrets/db_password`` that ``install.sh`` / ``install.ps1`` made at
  random, mounted at ``/run/secrets/db_password``. It is never an environment
  variable, so it is not shown by ``docker inspect``. At every start the roles, the migrations, the
  tenant and the install's own workspace are set up (``tools.laptop_db.set_up``,
  the same set-up as the laptop and our server); migrations already applied
  are skipped, so an update applies only the new ones.
- **Everything kept lives in the app data volume** (``/data``): the vault
  master key, the customer-name key and 30 days of log files.
- **The vault master key is made on the first start** if the volume has none
  (white label G15): no command to run. It is saved inside every backup.
- **The page listens on the container's own addresses** (``--listen-all``);
  the bundle publishes it on the host's 127.0.0.1 only.
- **Standby (ADR-047)**: while the app data holds the file ``standby``, the
  copy serves its page and checks but reads no mailbox, sends nothing and runs
  no timed job (``tools.dashboard_standby``). A restore always leaves the file;
  ``AGENTZAAHEEN_STANDBY=1`` in ``.env`` writes it at every start (a rehearsal
  copy). Go live on the page (the owner's passkey) removes it.
- **The config folder** ``/data/config`` (ADR-047 slice 2): the same optional
  files our own server reads (``uptime.yaml``, ``slo.yaml``, ``model-hosts.yaml``,
  ``briefs/`` …), each turned into the same dashboard options by the same code
  (``tools.config_folder``). It is inside the app data volume, so every backup
  carries it. Missing files are skipped; one line at start says what was found
  and what was not. ``company-knowledge.yaml`` reads its documents from
  ``/data/docs-root``. ``slo.yaml`` reads the checker's D1 key and id saved on
  the page; ``otel.txt`` needs a key the bundle cannot take yet, so it stays
  off and says so.
- **The Cloudflare Tunnel** (ADR-047 slice 3, ``tools.bundle_tunnel``): every
  start first takes back the token handed to the ``tunnel`` service, so a copy
  in standby never runs the tunnel; a live copy hands it over once its page is
  up, and Go live does the same. One line at start says which.
- **The phone switch**: ``AGENTZAAHEEN_SEND=1`` in ``.env`` is our server's
  ``--send`` (off by default): alerts and the briefing may go to the phone.
- **The alert keys** (ntfy topic, Healthchecks briefing ping, the checker's D1
  key and id) are saved by the owner on the page (Customize, Settings, Alerts),
  sealed in the vault, so every backup carries them (ADR-047 slice 2). No
  secret is handed in from ``.env``: the dashboard reads them from the vault at
  start, so a change is used after ``docker compose restart app``.

**The first passkey with no code (ADR-SEC-015) is this computer's only.** On
the laptop "this computer" is a caller from 127.0.0.1. Inside a container the
host's browser arrives instead from the container network's **gateway**
(Docker's proxy for the published port connects from the host's end of the
network). So the gateway, read from the container's routing table, is passed
as ``--local-peer``, and only when the port is published on the host's
loopback (``AGENTZAAHEEN_PUBLISHED_ON``, which ``compose.yaml`` sets from the
same setting as the port itself). Every other caller keeps its own address
(other containers on the network, and other computers, whose packets Docker
forwards without changing who sent them), so none counts as this computer.
Published anywhere else, the gateway is not trusted and the first passkey
needs the start-up code: set ``AGENTZAAHEEN_RECOVER_OWNER=1`` and read the code
with ``docker compose logs app`` (the existing ``--recover-owner`` path).

Usage (the container's command; not run by hand):
    python -m tools.bundle_start            # start Agent Zaaheen
    python -m tools.bundle_start --health   # the container's health check: 0 when the page answers
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from urllib.parse import quote

import asyncpg
import httpx
from pydantic import SecretStr

from agentzaaheen.core.store import StoreError
from tools import bundle_tunnel, config_folder, dashboard, laptop_db, vault_key
from tools.name_prints import make_key
from tools.standby_file import FILE_NAME as STANDBY_FILE
from tools.standby_file import put_standby_file

DATA = Path("/data")
ROUTES = Path("/proc/net/route")
SECRET_FILE = Path("/run/secrets/db_password")  # the Compose secret db_password, a file, never a variable
DB_HOST = "AGENTZAAHEEN_DB_HOST"
PORT = "AGENTZAAHEEN_PORT"
PUBLISHED_ON = "AGENTZAAHEEN_PUBLISHED_ON"
RECOVER_OWNER = "AGENTZAAHEEN_RECOVER_OWNER"
STANDBY = "AGENTZAAHEEN_STANDBY"
SEND = "AGENTZAAHEEN_SEND"
CONFIG = "config"  # the config folder, inside the app data volume
DOCS_ROOT = "docs-root"  # company-knowledge.yaml's documents, inside the app data volume
# How a key a config file needs is given in the bundle: the tracing token cannot be given yet (the alert
# keys can: they are saved on the page and read from the vault).
ADD_KEY = "the bundle cannot take that key yet, so this part stays off"
DEFAULT_DB_HOST = "db"
DEFAULT_PORT = dashboard.DEFAULT_PORT
DB_TRIES = 10  # the database container says it is ready a moment before it takes logins
DB_WAIT_S = 3.0
RTF_UP = 0x1
RTF_GATEWAY = 0x2


class NotReadyError(Exception):
    """A setting the bundle needs is missing or odd; the message says which, never a secret."""


def gateway(routes: str) -> str | None:
    """The default route's gateway in ``/proc/net/route`` text; ``None`` if there is none.

    Each line is ``Iface Destination Gateway Flags ...``, addresses in little-endian hex.
    """
    for line in routes.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 4:
            continue
        try:
            destination, via, flags = int(fields[1], 16), int(fields[2], 16), int(fields[3], 16)
        except ValueError:
            continue
        if destination == 0 and flags & RTF_UP and flags & RTF_GATEWAY and via:
            return str(ipaddress.IPv4Address(via.to_bytes(4, "little")))
    return None


def port_of(env: Mapping[str, str]) -> int:
    """The page's port: the same inside the container as on the host, so passkeys see one address."""
    raw = env.get(PORT, str(DEFAULT_PORT)).strip()
    if not raw.isdigit() or not 1024 <= int(raw) <= 65535:
        raise NotReadyError(f"{PORT} must be a port between 1024 and 65535, not {raw!r}")
    return int(raw)


def published_on_loopback(env: Mapping[str, str]) -> bool:
    """Whether ``compose.yaml`` published the page on the host's loopback only (127.0.0.1 or ::1)."""
    try:
        return ipaddress.ip_address(env.get(PUBLISHED_ON, "").strip()).is_loopback
    except ValueError:
        return False


def local_peers(env: Mapping[str, str], routes: str) -> list[str]:
    """``--local-peer GATEWAY`` when the host's browser may set up the first passkey, after saying why."""
    if not published_on_loopback(env):
        shown = env.get(PUBLISHED_ON, "") or "an address not given"
        print(
            f"bundle: the page is published on {shown}, not on this computer only, so the first passkey"
            f" is not set up from the page without a code. Set {RECOVER_OWNER}=1 in .env, restart, and"
            " read the code with: docker compose logs app"
        )
        return []
    found = gateway(routes)
    if found is None:
        print(
            "bundle: the container has no network gateway, so the first passkey needs the start-up code."
            f" Set {RECOVER_OWNER}=1 in .env, restart, and read the code with: docker compose logs app"
        )
        return []
    return ["--local-peer", found]


def standby_ready(env: Mapping[str, str], data: Path) -> None:
    """With ``AGENTZAAHEEN_STANDBY=1``, leave the standby file in the app data, after saying why."""
    if env.get(STANDBY, "").strip() != "1":
        return
    put_standby_file(data / STANDBY_FILE)
    print(
        f"bundle: {STANDBY}=1, so this copy starts in standby: it reads no mailbox, sends nothing and runs no"
        " timed job. The owner presses Go live on the page to take over; remove the setting from .env to"
        " stay live after the next restart."
    )


def vault_key_ready(path: Path) -> None:
    """Make the vault master key in the app data volume on the first start (G15); keep one already there."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if make_key(path, vault_key.KEY_ID):
        print(
            "bundle: made a new vault master key in the app data volume, because there was none (first"
            " start). Keys you connect are locked with it; every backup saves it."
        )
    else:
        print("bundle: using the vault master key already in the app data volume.")


def read_secret(path: Path) -> str:
    """The database password from the Compose secret file (surrounding spaces and line ends dropped)."""
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        text = ""
    if not text:
        raise NotReadyError(
            f"the database secret {path} is missing or empty; run install.sh or install.ps1, which make"
            " deploy/secrets/db_password"
        )
    return text


def admin_url(env: Mapping[str, str], secret: str) -> str:
    """The bundle Postgres's admin address (the password quoted, so any character is safe)."""
    host = env.get(DB_HOST, DEFAULT_DB_HOST).strip() or DEFAULT_DB_HOST
    return f"postgresql://postgres:{quote(secret, safe='')}@{host}:5432/postgres"


def _left_out(text: str) -> None:
    """Say once at start that a part is left out, why, and what turns it on."""
    print(f"bundle: {text}.")


def config_options(data: Path, keys: Mapping[str, str]) -> list[str]:
    """What ``/data/config`` turns on, after one line saying which files were found and which were not.

    ``keys`` is the environment handed to the dashboard (none yet in the bundle).
    """
    config = data / CONFIG
    if not config.is_dir():
        print(
            f"bundle: no config folder at {config}, so no lists are read (uptime, SLOs, model hosts …);"
            ' all are optional. See README.md, "Server lists".'
        )
        return []
    found, missing = config_folder.inventory(config)
    print(
        f"bundle: config folder {config}: found {', '.join(found) or 'nothing'};"
        f" not there (skipped): {', '.join(missing) or 'nothing'}."
    )
    try:
        return config_folder.options(config, keys, data / DOCS_ROOT, left_out=_left_out, add_key=ADD_KEY)
    except config_folder.ConfigError as exc:
        raise NotReadyError(str(exc)) from None


def send_on(env: Mapping[str, str]) -> bool:
    """Whether ``.env`` turned the phone switch on (``AGENTZAAHEEN_SEND=1``; anything else is off)."""
    return env.get(SEND, "").strip() == "1"


def plan(env: Mapping[str, str], data: Path, routes: str, keys: Mapping[str, str] | None = None) -> list[str]:
    """The dashboard's options in the bundle; ``keys`` is the environment the dashboard is handed."""
    keys = {} if keys is None else keys
    argv = [
        "--switches",
        "--port",
        str(port_of(env)),
        "--vault-key",
        str(data / "keys" / "vault.key"),
        "--names-key",
        str(data / "keys" / "names.key"),
        "--log-dir",
        str(data / "logs"),
        "--listen-all",
        *local_peers(env, routes),
        # Honoured whenever the file is there: a restore leaves it, and so does AGENTZAAHEEN_STANDBY=1.
        "--standby-file",
        str(data / STANDBY_FILE),
    ]
    if env.get(RECOVER_OWNER, "").strip() == "1":
        argv.append("--recover-owner")
    argv += config_options(data, keys)
    argv += config_folder.sender_options(send=send_on(env))
    return argv


async def set_up_with_tries(
    admin: str, *, tries: int = DB_TRIES, wait_s: float = DB_WAIT_S
) -> SecretStr | None:
    """Set the database up, trying again while the ``db`` container is still starting."""
    for attempt in range(1, tries + 1):
        try:
            return await laptop_db.set_up(admin)
        except (OSError, TimeoutError, asyncpg.PostgresError, StoreError) as exc:
            if attempt == tries:
                print(f"bundle: the database could not be set up ({type(exc).__name__}); is db running?")
                return None
            print(f"bundle: the database is not ready yet ({type(exc).__name__}); trying again.")
            await asyncio.sleep(wait_s)
    return None  # pragma: no cover  # the loop always returns


def health(env: Mapping[str, str], get: Callable[[str], int] | None = None) -> int:
    """0 when the page answers on the container's own loopback; 1 otherwise (Docker's health check)."""
    try:
        url = f"http://127.0.0.1:{port_of(env)}/"
        status = (get or _get)(url)
    except (NotReadyError, httpx.HTTPError) as exc:
        print(f"bundle: not healthy: {exc.__class__.__name__}.")
        return 1
    if status != 200:  # HTTP OK
        print(f"bundle: not healthy: the page answered {status}.")
        return 1
    return 0


def _get(url: str) -> int:  # pragma: no cover - a real request, made inside the container
    return httpx.get(url, timeout=5.0).status_code


def main(  # noqa: PLR0913  # the outside world (files, env, the dashboard) is injectable for tests
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    data: Path = DATA,
    routes_file: Path = ROUTES,
    secret_file: Path = SECRET_FILE,
    start: Callable[..., int] = dashboard.main,
    tunnel_run: Path = bundle_tunnel.RUN,
) -> int:
    """Start Agent Zaaheen in the bundle; 1 (after saying why) if a setting is missing."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--health", action="store_true", help="check the page answers (Docker health check)")
    ns = parser.parse_args(argv)
    env = os.environ if environ is None else environ
    if ns.health:
        return health(env)
    keys: dict[str, str] = {}  # no secret is handed on: the dashboard reads keys from the vault
    try:
        admin = admin_url(env, read_secret(secret_file))
        routes = routes_file.read_text(encoding="ascii") if routes_file.is_file() else ""
        (data / CONFIG).mkdir(mode=0o700, parents=True, exist_ok=True)
        options = plan(env, data, routes, keys)
        vault_key_ready(data / "keys" / "vault.key")
        standby_ready(env, data)
        bundle_tunnel.withdraw(tunnel_run)  # only a live copy hands it over again, once its page is up
    except (NotReadyError, OSError) as exc:
        print(f"bundle: not started: {exc}.")
        return 1
    print(
        "bundle: phone "
        + (
            f"on ({SEND}=1): alerts and the briefing use the ntfy topic and the Healthchecks ping saved on"
            " the page (Customize, Settings, Alerts)."
            if send_on(env)
            else f"off (set {SEND}=1 in .env to send alerts and the briefing)."
        )
    )

    print(f"bundle: {bundle_tunnel.start_line(data)}")

    async def prepare() -> SecretStr | None:
        return await set_up_with_tries(admin)

    # No secret is handed on: the dashboard reads keys from the vault, set up in the page.
    result: int = start(
        options, environ=keys, prepare=prepare, when_live=bundle_tunnel.when_live(data, tunnel_run)
    )
    return result


if __name__ == "__main__":
    sys.exit(main())
