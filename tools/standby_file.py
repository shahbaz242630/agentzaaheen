"""The standby file (ADR-047 slice 1): while it exists, the copy starts in standby.

A copy in standby serves its dashboard and read-only checks, but reads no
mailbox, sends nothing to anyone and runs no timed job, so it can run next to
the live copy (``tools.dashboard_standby`` says why a file was chosen and what
is held). It is written by:

- a restore (``tools.bundle_backup put-data``), always: a restored copy never
  starts live by surprise;
- the bundle's start when ``AGENTZAAHEEN_STANDBY=1`` (``tools.bundle_start``);
- our server's start with ``--standby`` (``tools.server_core``).

Only Go live on the dashboard (the owner, with their passkey) removes it. This
module has no other imports, so the restore step can use it on its own.
"""

from __future__ import annotations

from pathlib import Path

FILE_NAME = "standby"  # in the app data: the bundle's /data/standby, our server's state folder
FILE_TEXT = (
    "This copy of Agent Zaaheen is in standby: it reads no mailbox, sends nothing and runs no timed job.\n"
    "The owner takes it out of standby with Go live on the dashboard (with their passkey), which removes\n"
    "this file. Delete it by hand only if the dashboard cannot be opened.\n"
)


def put_standby_file(path: Path) -> bool:
    """Leave the standby file at ``path`` (one already there is kept); True when a new one was written."""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(FILE_TEXT, encoding="utf-8")
    return True
