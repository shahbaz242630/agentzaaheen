"""Publishing accepted results as GitHub pull requests, wired for the dashboard (ADR-SEC-024, F23).

- :class:`LaptopPublishing`: the two parts the routes ask for, made once the database is open: the set-up
  (:class:`~agentzaaheen.core.policy.publisher.PublisherControl`) and publishing itself
  (:class:`~agentzaaheen.core.policy.publishing.Publishing`), over the one GitHub client that may write
  (:class:`~agentzaaheen.core.net.github_publish.GitHubPublish`). The client is built with the ``endpoints``
  of the ``github-publish`` manifest: without it there is no publishing, and with other endpoints in
  it the dashboard does not start. The manifest's switch on Customize switches publishing off.
- :class:`StandbyPublishing`: while this copy is in standby (ADR-047) nothing is signed or published; looking
  and the set-up keep working.
- :class:`PublishLooks`: every two minutes, in each active workspace, looks for publications that got no clear
  answer. It starts with the other timed jobs, so standby holds it.

A key is opened from the vault for the one call that needs it, never kept, logged or shown.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

import httpx
from pydantic import SecretStr

from agentzaaheen.core.api.publishing import PublishApi, PublisherApi, PublishingDesk
from agentzaaheen.core.broker import BrokerError, KeySealer, open_credential
from agentzaaheen.core.llm_gateway import NameSource
from agentzaaheen.core.net.github_publish import GitHubPublish, GitHubPublishHttp
from agentzaaheen.core.net.public import Resolver, resolve
from agentzaaheen.core.policy import Principal, RegistryControl
from agentzaaheen.core.policy.chain_results import ChainResults
from agentzaaheen.core.policy.publisher import PublisherControl
from agentzaaheen.core.policy.publishing import (
    SAYS,
    NotNow,
    Preview,
    PublicationView,
    PublishCode,
    Publishing,
    PublishOutcome,
)
from agentzaaheen.core.registry import Kind, Registry
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.sdk.publish import CONNECTOR
from agentzaaheen.core.store import SlotKey, StoreError, WorkspaceRow
from agentzaaheen.core.vault import CredentialSlot, Keyring, VaultError
from tools.dashboard_standby import Standby
from tools.dashboard_switches import LAPTOP_TENANT, LaptopSwitches

LOOK_EVERY_S = 120.0


def publish_endpoints(registry: Registry) -> tuple[str, ...] | None:
    """The ``github-publish`` manifest's closed list of calls; ``None`` without that manifest."""
    return next((c.endpoints for c in registry.connectors if c.id == CONNECTOR), None)


class LaptopPublishing:
    """Both parts of publishing over the dashboard's database, vault and passkeys."""

    def __init__(  # noqa: PLR0913  # the database, what exists, the vault, the names, the time, the outside world
        self,
        switches: LaptopSwitches,
        registry: Registry,
        endpoints: Sequence[str],
        keyring: Keyring | None,
        *,
        names: Callable[[], Awaitable[NameSource | None]],
        clock: Callable[[], datetime],
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Resolver = resolve,
    ) -> None:
        self._switches = switches
        self._registry = registry
        self._host = GitHubPublish(
            GitHubPublishHttp(resolver=resolver, transport=transport), endpoints=endpoints
        )
        self._keyring = keyring
        self._names = names
        self._clock = clock
        self._control: PublisherControl | None = None  # kept: it counts the tries to connect
        self._publishing: Publishing | None = None

    async def publisher(self) -> PublisherControl:
        """The set-up's rules (opens the database on first use)."""
        if self._control is None:
            self._control = PublisherControl(
                await self._switches.database(),
                LAPTOP_TENANT,
                host=self._host,
                sealer=None if self._keyring is None else KeySealer(self._keyring),
                passkeys=self._switches,
                clock=self._clock,
            )
        return self._control

    async def publishing(self) -> Publishing:
        """Publishing's rules (opens the database on first use)."""
        if self._publishing is None:
            db = await self._switches.database()
            self._publishing = Publishing(
                db,
                LAPTOP_TENANT,
                host=self._host,
                results=ChainResults(db, LAPTOP_TENANT, clock=self._clock),
                passkeys=self._switches,
                names=await self._names(),
                no_names=self._switches.no_names,
                opener=self._open_key,
                switched_on=self._switched_on,
                clock=self._clock,
            )
        return self._publishing

    async def _open_key(self, slot: SlotKey) -> SecretStr | None:
        """The key in ``slot`` for one use; ``None`` when it is not there or cannot be opened."""
        if self._keyring is None:
            return None
        where = CredentialSlot.model_validate(
            {
                "tenant_id": slot.tenant_id,
                "project_id": slot.project_id,
                "connector": slot.connector,
                "name": slot.name,
                "environment": slot.environment,
            }
        )
        scope = (await self._switches.database()).scoped(slot.tenant_id, slot.project_id)
        try:
            return await open_credential(scope, self._keyring, where)
        except (BrokerError, VaultError):
            return None

    async def _switched_on(self) -> bool:
        """Whether the ``github-publish`` item is on under Customize, asked fresh."""
        db = await self._switches.database()
        standing = await RegistryControl(db, LAPTOP_TENANT, self._registry).standing()
        return CONNECTOR in standing.on(Kind.CONNECTOR)


class _HeldPublishing:
    """Publishing while this copy may be in standby: looking works, nothing is signed or sent."""

    def __init__(self, inner: PublishApi, standby: Standby) -> None:
        self._inner = inner
        self._standby = standby

    def may_publish(self, principal: Principal) -> bool:
        return self._inner.may_publish(principal)

    async def listed(self, workspace_id: UUID) -> tuple[PublicationView, ...]:
        return await self._inner.listed(workspace_id)

    async def preview(self, workspace_id: UUID, review_id: UUID, principal: Principal) -> Preview | NotNow:
        return await self._inner.preview(workspace_id, review_id, principal)

    async def options(
        self, workspace_id: UUID, review_id: UUID, digest: str, principal: Principal
    ) -> dict[str, object] | NotNow:
        if self._standby.on:
            return NotNow(PublishCode.STANDBY.value, SAYS[PublishCode.STANDBY])
        return await self._inner.options(workspace_id, review_id, digest, principal)

    async def publish(
        self,
        workspace_id: UUID,
        review_id: UUID,
        digest: str,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> PublishOutcome:
        if self._standby.on:
            self._standby.held("publication")
            return PublishOutcome(PublishCode.STANDBY.value, SAYS[PublishCode.STANDBY])
        return await self._inner.publish(workspace_id, review_id, digest, credential, principal=principal)

    async def settle(self, workspace_id: UUID) -> int:
        return 0 if self._standby.on else await self._inner.settle(workspace_id)


class StandbyPublishing:
    """The routes' two parts, with publishing held while this copy is in standby (ADR-047)."""

    def __init__(self, desk: PublishingDesk, standby: Standby) -> None:
        self._desk = desk
        self._standby = standby

    async def publisher(self) -> PublisherApi:
        """The set-up: never held (it publishes nothing)."""
        return await self._desk.publisher()

    async def publishing(self) -> PublishApi:
        """Publishing, held in standby."""
        return _HeldPublishing(await self._desk.publishing(), self._standby)


class ActiveWorkspaces(Protocol):
    """The active workspaces (``WorkspaceDirectory`` in real use)."""

    def all(self) -> Sequence[WorkspaceRow]:
        """Every active workspace."""
        ...


class PublishLooks:
    """Looks for publications that got no clear answer, every two minutes. Never sends one again."""

    def __init__(
        self,
        publishing: Callable[[], Awaitable[PublishApi]],
        directory: ActiveWorkspaces,
        *,
        every_s: float = LOOK_EVERY_S,
    ) -> None:
        self._publishing = publishing
        self._directory = directory
        self._every_s = every_s
        self._task: asyncio.Task[None] | None = None
        self._log = get_logger("agentzaaheen.publishing")

    async def start(self) -> None:
        """Start looking (inside the web server's event loop)."""
        self._task = asyncio.create_task(self._run(), name="publish-looks")

    async def close(self) -> None:
        """Stop looking (the dashboard is stopping)."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        while True:
            await self.tick()
            await asyncio.sleep(self._every_s)

    async def tick(self) -> int:
        """One look in every active workspace; how many were settled. One that fails waits for the next."""
        settled = 0
        for workspace in self._directory.all():
            try:
                settled += await (await self._publishing()).settle(workspace.workspace_id)
            except StoreError as exc:
                say(self._log, "publish_look_failed", workspace=workspace.slug, code=exc.code.value)
            except Exception:  # noqa: BLE001  # a failed look must never end the job
                say(self._log, "publish_look_failed", workspace=workspace.slug, code="publish.look_failed")
        return settled


__all__ = [
    "LaptopPublishing",
    "PublishLooks",
    "StandbyPublishing",
    "publish_endpoints",
]
