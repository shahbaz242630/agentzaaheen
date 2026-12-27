"""Start Customer Desk: ``python -m desk.main``.

For trying it on this computer, without a key and at no cost::

    cd apps/customer-desk
    uv run python -m desk.main --fake-model

``--fake-model`` gives scripted answers instead of Claude's and the page says so. It
only works at this computer's own address, so the real demo can never run on it. With
no login file it then lets you in as ``demo`` / ``demo``.
"""

from __future__ import annotations

import argparse
import sys
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from pydantic import SecretStr, ValidationError
from starlette.types import ASGIApp

from agentzaaheen.core.net.errors import NetError
from desk.api import create_app
from desk.config import SecretMissingError, Settings, load_settings, read_host_key, read_key, read_logins
from desk.fake_model import FakeClaude, fake_key
from desk.host import host_for
from desk.log import note
from desk.sessions import Login
from desk.store import Store

STREAM_SECONDS = 2  # what an open page's live updates get when the app stops; then the calls settle
# Connections taken in at one go. Each may bring 100 KB at once, so in a rush the others wait outside,
# where they cost next to nothing, until these are looked at.
BACKLOG = 128
# How long a quiet connection stays open. Longer than the tunnel keeps one for its next request (90 s), or the
# tunnel may send a visitor's click down a connection that is just being closed, and the click is lost.
KEEP_ALIVE_SECONDS = 180


def _demo_login() -> list[tuple[SecretStr, SecretStr]]:
    return [(SecretStr("demo"), SecretStr("demo"))]


def _is_local(settings: Settings) -> bool:
    return urlsplit(settings.site).hostname in {"localhost", "127.0.0.1"}


def build(settings: Settings, *, fake_model: bool) -> ASGIApp:
    """The app for these settings. Raises ``SecretMissingError`` rather than start half set up."""
    login: Login | None = None
    if fake_model:
        settings = settings.model_copy(  # what the stand-in speaks, and no network at all
            update={"model": "claude", "public_repositories": False}
        )
        if not settings.login_file.exists():
            login = _demo_login
    elif settings.model == "claude":
        read_key(settings)
    elif settings.private_key_file is not None:
        read_host_key(settings)
    if login is None:
        read_logins(settings)
    host = host_for(settings) if not fake_model else None  # a refused address stops the start
    if fake_model:
        store = Store(settings.database.with_suffix(".fake.sqlite3"))  # never mixed with real spend
        return create_app(settings, store, login=login, key=fake_key, transport=FakeClaude(), fake_model=True)
    return create_app(settings, Store(settings.database), host=host)


def healthy(port: int) -> bool:
    """Whether the app on this computer answers and can read its store."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=4) as answer:  # nosec B310 - a fixed http address on this computer
            return bool(answer.status == 204)
    except OSError:
        return False


def main(argv: Sequence[str] | None = None) -> int:
    """Read the settings and serve until stopped."""
    parser = argparse.ArgumentParser(prog="desk", description="Agent Zaaheen, the judges' demo.")
    parser.add_argument("--config", type=Path, help="the settings file (YAML)")
    parser.add_argument("--host", default="127.0.0.1", help="the address to listen on")
    parser.add_argument("--fake-model", action="store_true", help="SCRIPTED answers, not Claude; local only")
    parser.add_argument("--health", action="store_true", help="only ask the running app whether it is well")
    ns = parser.parse_args(argv)
    try:
        settings = load_settings(ns.config)
    except (OSError, ValidationError) as exc:
        sys.stderr.write(f"The settings file cannot be used: {type(exc).__name__}\n")
        return 2
    if ns.health:
        return 0 if healthy(settings.port) else 1
    if ns.fake_model and not _is_local(settings):
        sys.stderr.write("--fake-model only works at this computer's own address.\n")
        return 2
    try:
        app = build(settings, fake_model=ns.fake_model)
    except SecretMissingError:
        note("secret_missing")
        return 2
    except NetError as exc:
        sys.stderr.write(f"The private model's address cannot be used. {exc.plain}\n")
        return 2
    if ns.fake_model:
        sys.stderr.write(f"SCRIPTED MODEL, not Claude. Open {settings.site}\n")
    # One worker: running agents and the counters live in this process.
    uvicorn.run(
        app, host=ns.host, port=settings.port, access_log=False, server_header=False, proxy_headers=False,
        timeout_graceful_shutdown=STREAM_SECONDS, backlog=BACKLOG,
        timeout_keep_alive=KEEP_ALIVE_SECONDS,
    )  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
