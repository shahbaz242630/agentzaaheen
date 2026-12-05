"""The Connectors tab's banner: "Import N keys into the vault" (F21 slice 7).

Before F21 the dashboard read some services with keys kept in environment
variables named by its flags. When such keys are set for services that can now
be connected, the banner lists them (the project, the service, the variable's
name, never the key) and imports them all with **one Windows Hello touch**:

- ``GET /api/connections/import`` lists what could be imported and how each
  stands (``ready``, ``in_vault``, ``not_set`` or ``not_usable``);
- ``POST /api/connections/import/options`` gives Windows Hello options that
  sign exactly this list (``core.policy.connection_import.import_purpose``),
  with the owner's word for each service that allows no write probe;
- ``POST /api/connections/import`` sends the signed answer. The server reads
  each key from its own environment again (no key ever passes through the
  browser), runs each through the full proof, and answers each item's result
  in plain words, with the new Connectors grid.

Without the importer (no database, no vault, or no such keys) the banner is not shown.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal, Protocol

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.agents import StepUpOptions
from agentzaaheen.core.api.connections import ConnectionsPage, ProbeLine, page_code, probe_line
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import ConnectVerdict, ImportLine
from agentzaaheen.core.registry.connectors import ConnectSpec
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import StoreError

MAX_OFFERS = 20
IMPORT_ID = r"^[a-z0-9][a-z0-9-]{0,63}/[a-z][a-z0-9_-]{0,63}$"  # "slug/connector"

type OfferState = Literal["ready", "in_vault", "not_set", "not_usable"]
type ImportId = Annotated[str, Field(pattern=IMPORT_ID, max_length=129)]


@dataclass(frozen=True)
class ImportOffer:
    """A key kept outside the vault that could be imported: where it would go and where it is now."""

    project: str  # the workspace's slug
    connector: str
    source: str  # the environment variable's name (never its value)
    state: OfferState

    @property
    def id(self) -> str:
        """``slug/connector``: how the page names it (the owner's word is given per id)."""
        return f"{self.project}/{self.connector}"


class KeyImports(Protocol):
    """The laptop's keys that could be imported, and the import (``tools.dashboard_connections``)."""

    async def offers(self) -> Sequence[ImportOffer]:
        """What could be imported now, and how each stands (reads only the variables' names and shapes)."""
        ...

    async def options(self, attested: frozenset[str]) -> dict[str, object]:
        """Windows Hello options that sign exactly the ready keys, with the owner's word for ``attested``."""
        ...

    async def run(
        self, attested: frozenset[str], credential: dict[str, object] | None, now: datetime
    ) -> list[ImportLine] | ConnectVerdict:
        """Import the ready keys once Windows Hello signed exactly that list; else why not."""
        ...


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ImportOfferView(_View):
    """One key the banner could import. Nothing secret: the variable's name only."""

    id: str
    slug: str
    name: str
    connector: str
    display_name: str
    source: str
    state: OfferState
    write_proof: Literal["probe", "unavailable"]
    unverified_reason: str | None = None
    # The probes run and the owner's word is needed too (``attest: required``: some writes cannot be probed).
    attest_required: bool = False


class ImportPage(_View):
    """The banner. ``ready``: how many keys one Windows Hello touch would import now."""

    available: bool
    ready: int = 0
    offers: tuple[ImportOfferView, ...] = ()


class ImportIn(_View):
    """The owner's word, per ``slug/connector``, for services that allow no write probe."""

    attest: tuple[ImportId, ...] = Field(default=(), max_length=MAX_OFFERS)


class SignedImportIn(ImportIn):
    """The same, with Windows Hello's signed answer once the list asked for one."""

    credential: dict[str, Any] | None = None


class ImportLineView(_View):
    """How one key went. ``code``: ``connect.accepted`` (or ``..._write_unverified``) or why not."""

    slug: str
    connector: str
    display_name: str
    source: str
    imported: bool
    code: str
    says: str
    probes: tuple[ProbeLine, ...] = ()


class ImportResult(_View):
    """Every key's result and the new Connectors grid."""

    imported: int
    refused: int
    lines: tuple[ImportLineView, ...]
    page: ConnectionsPage


_REFUSED: Mapping[ConnectVerdict, int] = {
    ConnectVerdict.NOT_ALLOWED: 403,
    ConnectVerdict.NO_VAULT: 409,
    ConnectVerdict.NEEDS_PASSKEY: 409,
    ConnectVerdict.PASSKEY_FAILED: 409,
}


def offer_views(
    offers: Sequence[ImportOffer], catalogue: Mapping[str, ConnectSpec], directory: WorkspaceDirectory
) -> tuple[ImportOfferView, ...]:
    """The offers as the banner shows them (a project or service no longer here is left out)."""
    out = []
    for offer in offers[:MAX_OFFERS]:
        spec = catalogue.get(offer.connector)
        workspace = directory.find(offer.project)
        if spec is None or workspace is None:
            continue
        provable = spec.write_provable
        out.append(
            ImportOfferView(
                id=offer.id,
                slug=offer.project,
                name=workspace.name,
                connector=offer.connector,
                display_name=spec.display_name,
                source=offer.source,
                state=offer.state,
                write_proof="probe" if provable else "unavailable",
                unverified_reason=None if provable else spec.unverified_reason,
                attest_required=provable and spec.needs_attestation,
            )
        )
    return tuple(out)


def line_view(line: ImportLine, catalogue: Mapping[str, ConnectSpec]) -> ImportLineView:
    """One item's result in plain words: the probes' verdict if they ran, else the refusal's code."""
    spec = catalogue.get(line.connector)
    key = line.outcome.key
    probes = () if key is None else (probe_line(key.read), probe_line(key.write))
    code = key.reason.value if key is not None else page_code(line.outcome.verdict.value)
    return ImportLineView(
        slug=line.project,
        connector=line.connector,
        display_name=line.connector if spec is None else spec.display_name,
        source=line.source,
        imported=line.imported,
        code=code,
        says=line.outcome.says,
        probes=probes,
    )


def import_routes(  # noqa: PLR0913  # the app, the importer and what it shares with the Connectors tab
    app: FastAPI,
    importer: KeyImports | None,
    *,
    catalogue: Mapping[str, ConnectSpec],
    directory: WorkspaceDirectory,
    page: Callable[[], Awaitable[ConnectionsPage]],
    now: Callable[[], datetime],
    refuse_foreign: Callable[..., Any],
) -> None:
    """The banner's routes. Without ``importer`` the banner says nothing can be imported here."""
    log = get_logger("agentzaaheen.api")

    def ready() -> KeyImports:
        if importer is None:
            raise HTTPException(status_code=503, detail="connect.not_available")
        return importer

    async def guarded[T](call: Callable[[], Awaitable[T]]) -> T:
        try:
            return await call()
        except StoreError as exc:
            say(log, "connections_store_failed", code=exc.code.value)
            raise HTTPException(status_code=503, detail="connect.store_unavailable") from None
        except PasskeyError as exc:  # a code only (``connections.*`` or ``passkey.*``)
            raise HTTPException(status_code=409, detail=page_code(exc.code)) from None

    async def offered(here: KeyImports) -> tuple[ImportOfferView, ...]:
        return offer_views(await guarded(here.offers), catalogue, directory)

    async def worded(here: KeyImports, attest: Sequence[str]) -> frozenset[str]:
        """The owner's word must cover every ready service that allows no write probe."""
        given = frozenset(attest)
        for offer in await offered(here):
            needs_word = offer.write_proof == "unavailable" or offer.attest_required
            if offer.state == "ready" and needs_word and offer.id not in given:
                raise HTTPException(status_code=422, detail="connect.needs_attestation")
        return given

    @app.get("/api/connections/import")
    async def get_import() -> ImportPage:
        if importer is None:
            return ImportPage(available=False)
        offers = await offered(importer)
        return ImportPage(available=True, ready=sum(1 for o in offers if o.state == "ready"), offers=offers)

    @app.post("/api/connections/import/options", dependencies=[Depends(refuse_foreign)])
    async def import_options(body: ImportIn) -> StepUpOptions:
        here = ready()
        given = await worded(here, body.attest)
        return StepUpOptions(options=dict(await guarded(lambda: here.options(given))))

    @app.post("/api/connections/import", dependencies=[Depends(refuse_foreign)])
    async def run_import(body: SignedImportIn) -> ImportResult:
        here = ready()
        given = await worded(here, body.attest)
        done = await guarded(lambda: here.run(given, body.credential, now()))
        if isinstance(done, ConnectVerdict):
            raise HTTPException(status_code=_REFUSED.get(done, 409), detail=page_code(done.value))
        lines = tuple(line_view(line, catalogue) for line in done)
        imported = sum(1 for line in lines if line.imported)
        return ImportResult(imported=imported, refused=len(lines) - imported, lines=lines, page=await page())
