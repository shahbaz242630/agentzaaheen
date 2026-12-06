"""The tenant's model hosts on the Customize page, read only (ADR-046 slice 1).

``GET /api/model-hosts`` lists the hosts that are not removed: each one's
label, kind, host name (never the full address, a path, a key or which vault
slot holds it), trust, what it is used for, the jobs it does and what its last
test found. ``switches`` is false without a database: then the list is empty
and the page says model hosts are kept in the database. Adding, testing and
removing hosts come in a later slice.
"""

from __future__ import annotations

from typing import Protocol

from fastapi import FastAPI, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict

from agentzaaheen.core.policy import HostSummary
from agentzaaheen.core.store import HostKind, HostTrust, HostUse, ModelJob, StoreError


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelHostOut(_View):
    """One host as the page shows it."""

    label: str
    kind: HostKind
    host: str
    trust: HostTrust
    uses: tuple[HostUse, ...]
    jobs: tuple[ModelJob, ...]
    context_tokens: int | None
    embed_dims: int | None
    verdict: str | None
    tested_at: AwareDatetime | None


class ModelHostsOut(_View):
    """The page's list. ``switches``: there is a database, so the list is the tenant's own."""

    switches: bool
    hosts: tuple[ModelHostOut, ...]


class ModelHostsApi(Protocol):
    """What the route needs (``ModelHosts`` in real use)."""

    async def read(self) -> list[HostSummary]:
        """Every host that is not removed, oldest first."""
        ...


def _out(host: HostSummary) -> ModelHostOut:
    return ModelHostOut(
        label=host.label,
        kind=host.kind,
        host=host.host,
        trust=host.trust,
        uses=host.uses,
        jobs=host.jobs,
        context_tokens=host.context_tokens,
        embed_dims=host.embed_dims,
        verdict=host.verdict,
        tested_at=host.tested_at,
    )


def model_host_routes(app: FastAPI, model_hosts: ModelHostsApi | None) -> None:
    """The read-only route for the tenant's model hosts."""

    @app.get("/api/model-hosts")
    async def read() -> ModelHostsOut:
        if model_hosts is None:
            return ModelHostsOut(switches=False, hosts=())
        try:
            hosts = await model_hosts.read()
        except StoreError:
            raise HTTPException(status_code=503, detail="model_hosts.store_unavailable") from None
        return ModelHostsOut(switches=True, hosts=tuple(_out(h) for h in hosts))
