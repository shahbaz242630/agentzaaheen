"""The laptop's model hosts: the one-time import of ``--model-url`` and the read-only list (ADR-046 slice 1).

Split from ``tools.dashboard`` so it stays wiring only. At start, with the
laptop database, :func:`import_model_url` writes the address given with
``--model-url`` as the tenant's first model host, once (the policy layer
decides the row and audits it). The dashboard says whether the address is our
own server by its own rule (``_our_server``), so the trust written here is
exactly today's. Nothing reads the row to route a call yet: chat, meaning,
search and the folder gates keep using the address as before.

:class:`LaptopModelHosts` is the read-only route's view of the database.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import SecretStr

from agentzaaheen.core.net import NetError, check_model_url
from agentzaaheen.core.policy import HostSummary, import_model_host
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Database, DatabaseSettings, StoreError
from tools.dashboard_switches import LaptopSwitches

LOOPBACK_HTTP = "http://127.0.0.1:"  # the laptop's own model: the only plain http the model client accepts


def clean_model_url(model_url: str) -> str | None:
    """The address as the model client cleans it (scheme, host, port), or ``None`` if it refuses it.

    Any https host is accepted here (the model client itself reaches only our server); the rules on
    credentials, paths, ports and plain http are the client's own.
    """
    try:
        host = urlsplit(model_url).hostname or ""
        return check_model_url(model_url, frozenset({host}))
    except (NetError, ValueError):  # ValueError: a port that is not a number
        return None


def import_model_url(  # noqa: PLR0913  # the database, whose, the address, today's rule, the time
    url: SecretStr | None,
    tenant_id: UUID,
    workspace_id: UUID,
    model_url: str | None,
    *,
    our_server: bool,
    clock: Callable[[], datetime],
) -> bool:
    """Write ``model_url`` as the tenant's first model host if it has none; True if written now.

    Nothing to do without the database (``url``) or an address. ``our_server`` is the dashboard's own
    rule; with the laptop's own model it marks the host ``private``, as the folder gates treat it today.
    A refused address or a database that cannot be used is said and skipped: the start goes on, and the
    import is tried again next time.
    """
    if url is None or not model_url:
        return False
    log = get_logger("agentzaaheen.model_hosts")
    base = clean_model_url(model_url)
    if base is None:
        say(log, "model_host_import_skipped", reason="the model client does not accept that address")
        return False

    async def write() -> bool:
        db = await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=1))
        try:
            return await import_model_host(
                db,
                tenant_id,
                workspace_id,
                base,
                private=our_server or base.startswith(LOOPBACK_HTTP),
                search=our_server,
                now=clock(),
            )
        finally:
            await db.close()

    try:
        return asyncio.run(write())
    except StoreError as exc:
        reason = f"the laptop database could not be used ({exc.code.value})"
        say(log, "model_host_import_skipped", reason=reason)
        return False


class LaptopModelHosts:
    """The model hosts route's view of the laptop database (opens it on first use)."""

    def __init__(self, switches: LaptopSwitches) -> None:
        self._switches = switches

    async def read(self) -> list[HostSummary]:
        """Every host that is not removed, oldest first."""
        return await self._switches.model_hosts()
