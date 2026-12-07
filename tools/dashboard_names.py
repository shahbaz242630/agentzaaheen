"""The customer-name check on this laptop's dashboard (white label G24). Only with ``--switches``.

``core.policy.name_check.NameCheck`` decides and audits; this module gives it
the laptop's parts:

- :class:`KeyFileOnDisk`: the name key's file (``tools.name_prints.KEY_FILE``
  unless ``--names-key`` says otherwise), made once and never overwritten.
- :func:`connected_feeds`: each project's connected Paddle and Stripe (the
  Connect flow's keys in the vault, F21), read only, through the same one-host
  client their cards use. Only the customers' names are read, and only to be
  fingerprinted at once.
- :class:`NameRefresh`: the daily fill, a first round some minutes after start.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from uuid import UUID

import httpx
from pydantic import SecretStr

from agentzaaheen.core.broker import BrokerError
from agentzaaheen.core.llm_gateway import KeyedPrinter
from agentzaaheen.core.policy.name_check import NameFeed, NameFeeds
from agentzaaheen.core.runner.connections import ClientFor
from agentzaaheen.core.sdk import JsonReader, SourceError, SourceErrorCode, get_logger, say
from agentzaaheen.core.store import ConnectionRow, Connections, Database, StoreError
from agentzaaheen.core.vault import NamePrinter, VaultError, load_master_key
from agentzaaheen.plugins.connectors.paddle import PaddleSource
from agentzaaheen.plugins.connectors.stripe import StripeSource
from tools.dashboard_connections import Connectables, reader_client
from tools.name_prints import make_key

REFRESH_FIRST_AFTER_S = 10 * 60.0  # the first daily round waits until the dashboard has settled
REFRESH_EVERY_S = 24 * 60 * 60.0
READABLE = frozenset({"live", "failing"})  # a connection whose read-only key is in the vault and read
KEY_UNOPENED = "name_check.key_unopened"
type Reader = Callable[[JsonReader], Awaitable[list[str]]]
type KeyOpener = Callable[[ConnectionRow], Awaitable[SecretStr]]


async def _paddle(http: JsonReader) -> list[str]:
    return await PaddleSource(http).customer_names()


async def _stripe(http: JsonReader) -> list[str]:
    return await StripeSource(http).customer_names()


# The connectors that can name a project's customers, and how each reads them.
READERS: dict[str, Reader] = {"paddle": _paddle, "stripe": _stripe}


class KeyFileOnDisk:
    """The name key's file on this machine: made once (never overwritten), loaded into a printer."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def make(self) -> bool:
        """Create it if there is none; ``True`` if it was made now (a folder that cannot be written: no)."""
        try:
            return make_key(self._path)
        except OSError:
            return False

    def load(self) -> KeyedPrinter | None:
        """The printer made from it; ``None`` if it is missing or cannot be used."""
        try:
            return NamePrinter(load_master_key(self._path))
        except (VaultError, OSError):
            return None


class _ConnectedFeed:
    """One connected service of one project, read for its customers' names only."""

    def __init__(self, row: ConnectionRow, read: Reader, open_key: KeyOpener, client_for: ClientFor) -> None:
        self._row = row
        self._read = read
        self._open_key = open_key
        self._client_for = client_for

    @property
    def source(self) -> str:
        return self._row.connector

    async def customer_names(self) -> list[str]:
        try:
            key = await self._open_key(self._row)
        except (BrokerError, VaultError, LookupError, StoreError):
            raise SourceError(
                SourceErrorCode.AUTH, "the saved key would not open", detail_code=KEY_UNOPENED
            ) from None
        async with self._client_for(self._row.connector, key) as http:
            return await self._read(http)


def connected_feeds(
    database: Callable[[], Awaitable[Database]],
    tenant: UUID,
    found: Connectables,
    open_key: KeyOpener,
    transport: httpx.AsyncBaseTransport | None = None,
) -> NameFeeds:
    """Each project's connected Paddle and Stripe, as sources of its customers' names."""
    client_for = reader_client(found, transport)

    async def feeds(workspace_id: UUID) -> Sequence[NameFeed]:
        db = await database()
        rows = await Connections(db.scoped(tenant, workspace_id)).list_for_workspace()
        return [
            _ConnectedFeed(row, READERS[row.connector], open_key, client_for)
            for row in rows
            if row.connector in READERS and row.connector in found.plans and row.status in READABLE
        ]

    return feeds


class NameRefresh:
    """The daily fill of the customer-name check: a round some minutes after start, then every day."""

    def __init__(
        self,
        refresh: Callable[[], Awaitable[int]],
        *,
        first_after_s: float = REFRESH_FIRST_AFTER_S,
        every_s: float = REFRESH_EVERY_S,
    ) -> None:
        self._refresh = refresh
        self._first_after_s = first_after_s
        self._every_s = every_s
        self._task: asyncio.Task[None] | None = None
        self._log = get_logger("agentzaaheen.name_check")

    async def round(self) -> None:
        """One round; a failure is logged, never raised."""
        try:
            await self._refresh()
        except Exception as exc:  # noqa: BLE001  # a failed round must never end the daily fills
            say(self._log, "name_check_daily_failed", kind=type(exc).__name__)

    async def start(self) -> None:
        """Start the rounds (inside the web server's event loop)."""
        self._task = asyncio.create_task(self._run())

    async def close(self) -> None:
        """Stop the rounds."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self) -> None:
        await asyncio.sleep(self._first_after_s)
        while True:
            await self.round()
            await asyncio.sleep(self._every_s)


__all__ = ["READERS", "KeyFileOnDisk", "NameRefresh", "connected_feeds"]
