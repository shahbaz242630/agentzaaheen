"""Tell Healthchecks how each bundle backup went, so a failed or missing backup alerts someone (ADR-047).

Run inside the ``app`` container by ``deploy/backup.sh`` / ``backup.ps1``: ``start``
when a backup begins, ``success`` when it ended well (the off-box copy too, when
one is set up), ``fail`` when anything failed. Without this, a failed nightly
backup shows only in ``agentzaaheen-backup.log`` and the timer's status, which
nobody reads at 03:30.

**Healthchecks** (https://healthchecks.io, or one the owner runs) is a dead man's
switch: the owner makes a check there with the backup's schedule, and it alerts
them (email, phone, chat: its own integrations) when a ``fail`` ping arrives, or
when no success ping arrives in time. That second case covers what no ping can
say: the box is off, Docker is stopped, the app is down. So nothing else (ntfy,
the dashboard's alert keys) is needed here.

**The ping address lives in the app data**, ``/data/config/backup-ping.txt``: one
line, the check's ping URL (``https://hc-ping.com/<uuid>``, or
``https://hc-ping.com/<ping-key>/<slug>``, or the same on another host the owner
runs). A file of its own, not a key in ``offsite.yaml``: the ping works with or
without an off-box copy, and ``offsite.yaml`` with no store in it is refused. In
the app data, a backup and a move carry it, like the other backup settings. It
is kept in plain text, as ``backup-recipient.txt`` is: whoever can read
``/data`` already holds the vault master key. Nothing is set up: nothing is sent,
and a finished backup says so.

The endpoints, as Healthchecks documents them (https://healthchecks.io/docs/http_api/):
``<ping URL>`` (success), ``<ping URL>/start`` and ``<ping URL>/fail``, by HEAD, GET
or POST; the answer is ``200`` with the body ``OK`` (``OK (not found)`` or
``OK (rate limited)`` for a UUID the server does not know, or too many pings),
``201`` when a slug check was made on the spot, and ``400``/``404``/``409``/``429``
for a slug URL it cannot use.

Safety: only ``https``, no user name or password in it, nothing after the path;
no redirect is followed (a ping goes only where it was told), short time limits,
one more try after a network error. The address is a secret (whoever knows it can
mark the check as up), so only its **host** is ever said or logged. A ping that
fails is said, with why, and never fails the backup itself (the scripts ignore
this tool's exit code). A copy in standby (``/data/standby``) sends nothing, so it
pings nothing either: a restored copy can never hide a failing live box by
pinging the same check.

Commands:
    start     tell Healthchecks a backup has begun (lets it time the backup)
    success   tell it the backup ended well
    fail      tell it the backup failed (it alerts the owner straight away)
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx

from tools.standby_file import FILE_NAME as STANDBY_FILE

DATA = Path("/data")
PING_FILE = Path("config") / "backup-ping.txt"
MAX_FILE = 4096
TIMEOUT = httpx.Timeout(10.0, connect=5.0)
TRIES = 2
USER_AGENT = "AgentZaaheen-backup-ping/1"
PATH = re.compile(r"^(/[A-Za-z0-9._~-]+)+$")
MAX_ANSWER = 100

Kind = Literal["start", "success", "fail"]
SUFFIX: dict[Kind, str] = {"start": "/start", "success": "", "fail": "/fail"}
WHAT: dict[Kind, str] = {
    "start": "that a backup has begun",
    "success": "that the backup ended well",
    "fail": "that the backup FAILED (it alerts you now)",
}


class PingError(Exception):
    """The ping could not be sent or was refused; the message says why, never with the address."""


def tell(text: str) -> None:
    """One plain line for the owner and the backup log, on standard error."""
    print(f"alert ping: {text}", file=sys.stderr)


@dataclass(frozen=True)
class PingAddress:
    """A checked ping URL; its ``repr`` and ``host`` never show the secret path."""

    url: str
    host: str

    def __repr__(self) -> str:
        return f"PingAddress(host={self.host!r})"


def check_address(text: str) -> PingAddress:
    """The ping URL if it is ``https://host/<path>`` and nothing else; refused (never quoting it) if not."""
    where = PING_FILE.as_posix()
    parts = urlsplit(text.strip())
    if parts.scheme != "https":
        raise PingError(f"the address in {where} must start with https://")
    if parts.username is not None or parts.password is not None or not parts.hostname:
        raise PingError(f"the address in {where} must be https://HOST/... with no user name or password")
    if parts.query or parts.fragment:
        raise PingError(f"the address in {where} must have nothing after its path (no ? or #)")
    try:
        port = parts.port
    except ValueError:
        raise PingError(f"the address in {where} has a port that is not a number") from None
    path = parts.path.rstrip("/")
    if not PATH.match(path):
        raise PingError(
            f"the address in {where} must be the check's ping URL, such as https://hc-ping.com/ followed by"
            " the check's UUID (copy it from the check's page)"
        )
    host = parts.hostname if port in (None, 443) else f"{parts.hostname}:{port}"
    return PingAddress(url=f"https://{host}{path}", host=host)


def read_address(data: Path = DATA) -> PingAddress | None:
    """The checked ping address from ``backup-ping.txt``; ``None`` when there is no file."""
    path = data / PING_FILE
    if not path.is_file():
        return None
    raw = path.read_bytes()[: MAX_FILE + 1]
    if len(raw) > MAX_FILE:
        raise PingError(f"{PING_FILE.as_posix()} is too big: it should hold one line, the ping URL")
    lines = [line.strip() for line in raw.decode("utf-8", errors="replace").splitlines()]
    wanted = [line for line in lines if line and not line.startswith("#")]
    if len(wanted) != 1:
        raise PingError(f"{PING_FILE.as_posix()} must hold exactly one line: the check's ping URL")
    return check_address(wanted[0])


def new_client() -> httpx.Client:
    """The HTTP client for a ping: short time limits, no redirects (a ping goes only where it is told)."""
    return httpx.Client(timeout=TIMEOUT, follow_redirects=False, headers={"User-Agent": USER_AGENT})


def _answer(response: httpx.Response) -> str:
    return re.sub(r"\s+", " ", response.text[:MAX_ANSWER]).strip()


def send(client: httpx.Client, address: PingAddress, kind: Kind) -> None:
    """One ping (with one more try after a network error); raises ``PingError`` with why if it failed."""
    failure = ""
    for _ in range(TRIES):
        try:
            response = client.get(address.url + SUFFIX[kind])
        except httpx.TimeoutException:
            failure = f"{address.host} did not answer in time"
            continue
        except httpx.HTTPError as exc:
            failure = f"{address.host} could not be reached ({type(exc).__name__})"
            continue
        status, said = response.status_code, _answer(response)
        if response.is_redirect:
            raise PingError(
                f"{address.host} answered {status} (a redirect, not followed): is the address right?"
            )
        if not response.is_success:
            raise PingError(f"{address.host} answered {status} ({said or 'no reason given'})")
        if said.startswith("OK (") or (said and said != "OK" and status != httpx.codes.CREATED):
            raise PingError(f"{address.host} answered '{said}'")  # e.g. "OK (not found)": it did not count
        return
    raise PingError(failure)


def main(argv: Sequence[str] | None = None, *, data: Path = DATA) -> int:
    """Send one ping; 0 when it was sent (or none is due), 1 (after saying why) when it failed."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("kind", choices=list(SUFFIX))
    kind: Kind = parser.parse_args(argv).kind
    try:
        address = read_address(data)
        if address is None:
            if kind != "start":
                tell(
                    f"no alert ping is set up ({PING_FILE.as_posix()} is not there), so nobody is told when"
                    " a backup fails. Next: set one up (README, 'Nightly backups')."
                )
            return 0
        if (data / STANDBY_FILE).exists():
            if kind != "start":
                tell(
                    "this copy is in standby (it sends nothing), so Healthchecks was not told. Next:"
                    " nothing; the copy that is live pings it."
                )
            return 0
        with new_client() as http:
            send(http, address, kind)
    except (PingError, OSError) as exc:
        tell(f"could not tell Healthchecks {WHAT[kind]}: {exc}. The backup itself is not affected by this.")
        tell(
            f"Next: check {PING_FILE.as_posix()} (README, 'Nightly backups'). If no ping arrives in time,"
            " Healthchecks alerts you by itself."
        )
        return 1
    tell(f"told Healthchecks at {address.host} {WHAT[kind]}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
