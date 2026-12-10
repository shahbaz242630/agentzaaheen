"""The bundle's Cloudflare Tunnel (ADR-047 slice 3): the token moves with the data; only a live copy runs it.

With the optional ``tunnel`` profile on (``COMPOSE_PROFILES=tunnel`` in ``.env``), the
``tunnel`` service in ``deploy/compose.yaml`` runs Cloudflare's own ``cloudflared``
(pinned by digest) as ``cloudflared tunnel run --token-file /run/tunnel/connector``.
The tunnel is a **remotely-managed** one: its public host names and the service
each one goes to are set in Cloudflare's dashboard, so the box holds one thing
only, the tunnel's token.

**Where the token is kept, and why.** ``set`` seals it with the vault master key
(``core.vault``, AES-256-GCM, bound to its own slot) into
``/data/config/tunnel.sealed``. It is inside the app data volume, so every backup
and every move carries it (with the vault key it needs), and it is never in a
file, a backup or a log in plain text, and never on a command line. ``cloudflared``
cannot open a sealed file, so a live copy **hands** it the opened token: one file,
``connector`` (mode 0600), in ``/run/tunnel``, a volume kept **in memory** (tmpfs)
that only the app and the tunnel mount. It is gone when the box stops, and it is
never in a backup. ``--token-file`` (``TUNNEL_TOKEN_FILE``, cloudflared 2025.4.0
and later, Cloudflare's "Tunnel run parameters" page) is used instead of
``TUNNEL_TOKEN`` because an environment variable would have to be written into
``.env`` or the compose file on disk, and ``docker inspect`` shows it.

**Only a live copy runs the tunnel.** Two connectors on one tunnel split the
visitors between two boxes. So:

- every start of the app first takes the handed token back (:func:`withdraw`);
- a live copy hands it over once its page is up (:func:`when_live`, run by the
  dashboard with its other jobs, which standby holds back);
- a copy in standby hands nothing; Go live on the page runs the same step, so
  the tunnel comes up by itself, within about a minute: while there is no token
  ``cloudflared`` stops at once and Docker starts it again, waiting longer each
  time (at most a minute);
- ``cloudflared`` reads the token only when it starts, so a copy that goes back
  into standby (or is restored over) must also restart its tunnel, which then
  finds no token and waits: ``docker compose restart tunnel`` (``restore.sh``
  does it; see README, "Moving the tunnel"). ``stop`` would work too, but a
  stopped container is not started again by Docker, so Go live could not bring
  it back by itself.

Commands (inside the app container, run by ``install.sh --tunnel-token-stdin``):
    set      read the tunnel's token (one line) on standard input, seal it, and hand it over when live
    forget   remove the sealed token and the handed one (the tunnel lets go at its next start)
    status   say whether a token is saved, whether this copy is in standby, and whether it is handed over
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import sys
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from pydantic import SecretStr, ValidationError

from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.vault import (
    CredentialSlot,
    Keyring,
    SealedSecret,
    VaultError,
    load_master_key,
    open_secret,
    seal,
)
from tools.standby_file import FILE_NAME as STANDBY_NAME

DATA = Path("/data")
RUN = Path("/run/tunnel")  # the in-memory volume the app and the tunnel share
SEALED_PATH = Path("config") / "tunnel.sealed"  # inside the app data
HANDED_NAME = "connector"  # inside RUN; compose.yaml's --token-file names the same file
VAULT_KEY = Path("keys") / "vault.key"
SLOT = CredentialSlot(
    tenant_id=uuid5(NAMESPACE_URL, "agentzaaheen:bundle"),
    project_id=uuid5(NAMESPACE_URL, "agentzaaheen:bundle:cloudflare-tunnel"),
    connector="cloudflare-tunnel",
    name="tunnel_token",
    environment="production",
)
TOKEN_PARTS = ("a", "t", "s")  # a tunnel token is base64 JSON: account, tunnel id, tunnel secret


class TunnelError(Exception):
    """The tunnel's token could not be saved, opened or handed over; the message says why, never the token."""


def tell(text: str) -> None:
    """One plain line for the owner, on standard error."""
    print(f"tunnel: {text}", file=sys.stderr)


def cleaned(text: str) -> str:
    """The token in what was pasted; a whole pasted command (``... --token TOKEN``) gives its last word.

    Checked to be a tunnel token (base64 JSON with an account, a tunnel and a secret), so a wrong paste is
    refused at once instead of failing later inside ``cloudflared``. The message never repeats the text.
    """
    words = text.split()
    if not words:
        raise TunnelError("no token was given (paste the tunnel's token as one line, then press Enter)")
    token = words[-1]
    try:
        decoded = json.loads(base64.b64decode(token + "=" * (-len(token) % 4), validate=True))
    except (binascii.Error, ValueError):
        decoded = None
    if not isinstance(decoded, dict) or not all(isinstance(decoded.get(k), str) for k in TOKEN_PARTS):
        raise TunnelError(
            "that is not a tunnel token. In Cloudflare: Zero Trust, Networks, Tunnels, your tunnel,"
            " Configure: copy the long text after --token (it starts with eyJ)"
        )
    return token


def keyring(data: Path) -> Keyring:
    """The vault master key in the app data, as a keyring."""
    try:
        key = load_master_key(data / VAULT_KEY)
    except VaultError as exc:
        raise TunnelError(f"the vault master key could not be used ({exc.code})") from exc
    return Keyring([key], current_id=key.key_id)


def _write_private(target: Path, text: str) -> None:
    """Write ``text`` to ``target``, readable by this user only, in one step (never seen half-written)."""
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".new")
    temporary.unlink(missing_ok=True)
    temporary.touch(mode=0o600)
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(target)


def save(text: str, data: Path = DATA) -> Path:
    """Seal the pasted token with the vault master key into ``config/tunnel.sealed``."""
    sealed = seal(SecretStr(cleaned(text)), SLOT, keyring(data))
    target = data / SEALED_PATH
    _write_private(target, sealed.model_dump_json())
    return target


def saved(data: Path = DATA) -> bool:
    """Whether a sealed token is in the app data."""
    return (data / SEALED_PATH).is_file()


def opened(data: Path = DATA) -> SecretStr | None:
    """The opened token; ``None`` when none is saved."""
    path = data / SEALED_PATH
    if not path.is_file():
        return None
    try:
        sealed = SealedSecret.model_validate_json(path.read_text(encoding="utf-8"))
        return open_secret(sealed, SLOT, keyring(data))
    except (OSError, ValidationError, VaultError) as exc:
        raise TunnelError(
            f"the saved tunnel token ({SEALED_PATH.as_posix()}) could not be opened with this box's vault"
            " master key; save it again with: install.sh --tunnel-token-stdin"
        ) from exc


def in_standby(data: Path = DATA) -> bool:
    """Whether this copy's app data holds the standby file (``tools.standby_file``)."""
    return (data / STANDBY_NAME).exists()


def handed(run: Path = RUN) -> bool:
    """Whether the tunnel has been handed its token on this box."""
    return (run / HANDED_NAME).is_file()


def withdraw(run: Path = RUN) -> bool:
    """Take the handed token back (a tunnel that starts after this finds none); True if there was one."""
    path = run / HANDED_NAME
    if not path.exists():
        return False
    path.unlink()
    return True


def hand_over(data: Path = DATA, run: Path = RUN, *, mind_standby: bool = True) -> bool:
    """Give the tunnel its token when one is saved (and, with ``mind_standby``, this copy is live).

    False, with nothing handed (and any earlier handed token taken back), when no token is saved or this copy
    is in standby. ``mind_standby=False`` is for Go live, which the dashboard has already decided.
    """
    token = opened(data)
    if token is None or (mind_standby and in_standby(data)):
        withdraw(run)
        return False
    if not run.is_dir():
        raise TunnelError(f"the tunnel's in-memory folder {run} is not there; is the tunnel volume mounted?")
    _write_private(run / HANDED_NAME, token.get_secret_value())
    return True


def forget(data: Path = DATA, run: Path = RUN) -> bool:
    """Remove the sealed token and the handed one; True when a sealed token was there."""
    withdraw(run)
    path = data / SEALED_PATH
    if not path.exists():
        return False
    path.unlink()
    return True


def start_line(data: Path = DATA) -> str:
    """The bundle's start-up line about the tunnel, in plain words (no token, ever)."""
    if not saved(data):
        return (
            "no Cloudflare Tunnel token is saved, so this copy hands no tunnel a token (optional; see"
            ' README.md, "Cloudflare Tunnel").'
        )
    if in_standby(data):
        return (
            "a Cloudflare Tunnel token is saved, but this copy is in standby, so the tunnel is held: two"
            " copies on one tunnel would split the visitors between them. Go live on the page starts it"
            " within about a minute. If this box's tunnel was connected before, make it let go now:"
            " docker compose restart tunnel"
        )
    return "a Cloudflare Tunnel token is saved and this copy is live: the tunnel gets it once the page is up"


def when_live(data: Path = DATA, run: Path = RUN) -> Callable[[], Awaitable[None]]:
    """The dashboard's step for a live copy (at start, or at Go live): hand the tunnel its token.

    Never raises: a tunnel that cannot start must not stop the page; the log line says why and what to do.
    """
    log = get_logger("agentzaaheen.tunnel")

    async def step() -> None:
        try:
            if hand_over(data, run, mind_standby=False):
                say(log, "tunnel_handed")
        except (TunnelError, OSError) as exc:
            say(log, "tunnel_not_handed", kind=type(exc).__name__)

    return step


def main(argv: Sequence[str] | None = None, *, data: Path = DATA, run: Path = RUN) -> int:
    """Save, forget or describe the tunnel's token; 1 (after saying why) when that cannot be done."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("set", "forget", "status"))
    ns = parser.parse_args(argv)
    try:
        if ns.command == "set":
            save(sys.stdin.readline(), data)
            tell(f"saved the tunnel token, sealed with the vault master key, in {SEALED_PATH.as_posix()}.")
            if hand_over(data, run):
                tell("this copy is live, so the tunnel was handed the token; it connects within a minute.")
            else:
                tell("this copy is in standby, so the tunnel is held until the owner presses Go live.")
        elif ns.command == "forget":
            had = forget(data, run)
            tell(
                ("removed the saved tunnel token" if had else "no tunnel token was saved")
                + "; the tunnel lets go at its next start (docker compose restart tunnel does it now)."
            )
        else:
            yes = {True: "yes", False: "no"}
            tell(
                f"token saved: {yes[saved(data)]}; this copy in standby: {yes[in_standby(data)]};"
                f" handed to the tunnel: {yes[handed(run)]}."
            )
    except (TunnelError, OSError) as exc:
        tell(f"not done: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
