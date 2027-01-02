"""Publishing an accepted result as a GitHub pull request: the page's routes (ADR-SEC-024, F23).

Every route sits behind the workspace door (``/api/workspaces/{slug}/publishing...``):

- ``POST .../publishing/read`` (a POST, as it names the person acting): the project's publisher (repository,
  folder, whether the repository is public, what guards its default branch, when the key ends; never the key),
  what this person may do, and the newest publications with their state, plain words and pull request link.
- ``POST .../publishing/connect/options`` and ``.../connect``: the owner's passkey on exactly one repository,
  folder and key; the key is a ``SecretStr``, never echoed, logged or sent back. ``.../folder/options`` and
  ``.../folder`` the same for a new folder. ``.../disconnect`` deletes the key, with no passkey.
- ``POST .../publishing/results/{id}/preview``: exactly the file one accepted result would become, where it
  would go, every link in it and its ``digest``; or why it cannot be published now.
- ``.../results/{id}/options`` and ``.../results/{id}/publish``, both with that ``digest``: passkey options
  that sign exactly it, then every rule again and at most one pull request. A digest that no longer fits is
  refused.
- ``.../check``: look now for publications that got no clear answer (nothing is ever sent again), and say what
  came of it. ``.../publications/{id}/close/options`` and ``.../close``: a person who looked on GitHub closes
  one that stayed unclear, with their passkey on exactly that one.

A refusal about one result comes back as 200 with its code and plain words (``ready`` false, or no
``pull_url``), as approving an email reply does; a refused change of the set-up is a 409 with its
``publisher.*`` code and words.
The file's text is a model's: the page shows it as plain text.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.publisher import (
    PublisherCode,
    PublisherOutcome,
    PublisherView,
    publisher_says,
)
from agentzaaheen.core.policy.publishing import NotNow, Preview, PublicationView, PublishOutcome
from agentzaaheen.core.store import StoreError

type ProtectionWord = Literal["pull_request", "some_rules", "none", "unknown"]


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class PublisherOut(_View):
    """The project's publisher. Nothing secret."""

    connected: bool  # false: it was disconnected, its key deleted
    repo: str
    folder: str
    public: bool
    base: str
    protection: ProtectionWord  # as GitHub last said; "unknown" is never "protected"
    checked_at: datetime
    connected_at: datetime
    key_ends: datetime | None


class PublicationOut(_View):
    """One publication: where it went and how it stands."""

    id: UUID
    review_id: UUID
    state: Literal["approved", "sending", "opened", "failed", "maybe"]
    code: str | None
    says: str
    repo: str
    public: bool
    path: str
    pull_url: str | None
    approved_at: datetime
    finished_at: datetime | None
    branch: str  # our own branch: what to look for on GitHub
    may_close: bool  # not clear for long enough that an owner or admin may close it


class PublishingOut(_View):
    """The publisher, what this person may do, and the newest publications."""

    available: bool
    publisher: PublisherOut | None = None
    may_connect: bool = False
    may_disconnect: bool = False
    may_publish: bool = False
    publications: tuple[PublicationOut, ...] = ()


class ConnectPublisherIn(_View):
    """The repository, the folder and the key to connect."""

    repo: str = Field(max_length=200)
    folder: str = Field(max_length=200)
    key: SecretStr = Field(max_length=512)


class SignedConnectPublisherIn(ConnectPublisherIn):
    """The same, with the passkey's signed answer."""

    credential: dict[str, Any] | None = None


class FolderIn(_View):
    """The folder published files go to, with the passkey's signed answer when it is sent."""

    folder: str = Field(max_length=200)
    credential: dict[str, Any] | None = None


class StepOptionsOut(_View):
    """WebAuthn options for signing exactly one change."""

    options: dict[str, Any]


class FileOut(_View):
    """Exactly what would be published, and where."""

    title: str
    text: str  # the whole file, byte for byte what the digest covers
    path: str
    repo: str
    public: bool
    base: str
    protection: ProtectionWord
    links: tuple[str, ...]
    names: tuple[str, ...]  # bare names some sites turn into links: a help, not a complete list
    outside_text: bool  # made from outside text, or not known
    left_out: tuple[str, ...]  # what of the accepted result is not in the file, in plain words
    still_in: tuple[str, ...]  # source numbers still in the file, each with the words around it
    digest: str


class PreviewOut(_View):
    """The file one result would become, or why it cannot be published now."""

    ready: bool
    file: FileOut | None = None
    code: str | None = None
    says: str | None = None


class DigestIn(_View):
    """The digest of the file the person was shown."""

    digest: str = Field(max_length=64)


class SignedDigestIn(DigestIn):
    """The same, with the passkey's signed answer."""

    credential: dict[str, Any] | None = None


class PublishOptionsOut(_View):
    """Passkey options for exactly that file, or why it cannot be published now."""

    ready: bool
    options: dict[str, Any] | None = None
    code: str | None = None
    says: str | None = None


class PublishedOut(_View):
    """How an approval ended, in plain words, and the publications after it."""

    code: str
    says: str
    pull_url: str | None
    publishing: PublishingOut


class CheckedOut(_View):
    """What a look at GitHub came to, in plain words, and the publications after it."""

    says: str
    publishing: PublishingOut


class SignedCloseIn(_View):
    """The passkey's signed answer for closing exactly one publication."""

    credential: dict[str, Any] | None = None


class PublisherApi(Protocol):
    """The set-up's rules (``core.policy.publisher.PublisherControl`` in real use)."""

    async def view(self, workspace_id: UUID, principal: Principal) -> PublisherView:
        """The publisher and what this person may do."""
        ...

    async def connect_options(
        self, workspace_id: UUID, *, repo: str, folder: str, key: SecretStr, principal: Principal
    ) -> dict[str, object]:
        """Options to sign exactly this connection."""
        ...

    async def connect(  # noqa: PLR0913  # what, the signature, who
        self,
        workspace_id: UUID,
        *,
        repo: str,
        folder: str,
        key: SecretStr,
        credential: dict[str, object] | None,
        principal: Principal,
    ) -> PublisherOutcome:
        """Connect it once signed and proven."""
        ...

    async def folder_options(
        self, workspace_id: UUID, *, folder: str, principal: Principal
    ) -> dict[str, object]:
        """Options to sign exactly this folder."""
        ...

    async def set_folder(
        self, workspace_id: UUID, *, folder: str, credential: dict[str, object] | None, principal: Principal
    ) -> PublisherOutcome:
        """Change the folder once signed."""
        ...

    async def disconnect(self, workspace_id: UUID, *, principal: Principal) -> PublisherOutcome:
        """Delete the key."""
        ...


class PublishApi(Protocol):
    """Publishing's rules (``core.policy.publishing.Publishing`` in real use)."""

    def may_publish(self, principal: Principal) -> bool:
        """Whether this person may publish here."""
        ...

    async def listed(self, workspace_id: UUID) -> tuple[PublicationView, ...]:
        """The newest publications."""
        ...

    async def preview(self, workspace_id: UUID, review_id: UUID, principal: Principal) -> Preview | NotNow:
        """The file one result would become."""
        ...

    async def options(
        self, workspace_id: UUID, review_id: UUID, digest: str, principal: Principal
    ) -> dict[str, object] | NotNow:
        """Options to sign exactly that file."""
        ...

    async def publish(
        self,
        workspace_id: UUID,
        review_id: UUID,
        digest: str,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> PublishOutcome:
        """Publish exactly that file, once."""
        ...

    async def settle(self, workspace_id: UUID) -> int:
        """Look for publications that got no clear answer."""
        ...

    async def check(self, workspace_id: UUID) -> str:
        """The same look, now, with what came of it in plain words."""
        ...

    async def close_options(
        self, workspace_id: UUID, publication_id: UUID, principal: Principal
    ) -> dict[str, object] | NotNow:
        """Options to sign closing exactly one that stayed unclear."""
        ...

    async def close(
        self,
        workspace_id: UUID,
        publication_id: UUID,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> PublishOutcome:
        """Close it, on the word of a person who looked on GitHub."""
        ...


class PublishingDesk(Protocol):
    """Both parts, made once the database is open (``tools.dashboard_publishing`` in real use)."""

    async def publisher(self) -> PublisherApi:
        """The set-up's part."""
        ...

    async def publishing(self) -> PublishApi:
        """The publishing part."""
        ...


def _publisher_out(view: PublisherView) -> PublisherOut | None:
    row = view.row
    if row is None:
        return None
    return PublisherOut(
        connected=row.status == "live",
        repo=row.repo,
        folder=row.folder,
        public=row.public,
        base=row.base,
        protection=row.protection.value,
        checked_at=row.checked_at,
        connected_at=row.connected_at,
        key_ends=view.key_ends,
    )


def _publication_out(view: PublicationView) -> PublicationOut:
    return PublicationOut.model_validate(
        {
            "id": view.publication_id,
            "review_id": view.review_id,
            "state": view.state,
            "code": view.code,
            "says": view.says,
            "repo": view.repo,
            "public": view.public,
            "path": view.path,
            "pull_url": view.pull_url,
            "approved_at": view.approved_at,
            "finished_at": view.finished_at,
            "branch": view.branch,
            "may_close": view.may_close,
        }
    )


def _file_out(found: Preview) -> FileOut:
    plan = found.plan
    return FileOut(
        title=found.title,
        text=plan.text,
        path=plan.path,
        repo=plan.repo,
        public=plan.public,
        base=plan.base,
        protection=found.protection.value,
        links=found.links,
        names=found.names,
        outside_text=found.outside_text,
        left_out=found.left_out,
        still_in=found.still_in,
        digest=plan.digest,
    )


class _Door:
    """What every route here needs: both parts, plain failures, and the page after a change."""

    def __init__(self, desk: PublishingDesk | None) -> None:
        self._desk = desk

    def _ready(self) -> PublishingDesk:
        if self._desk is None:
            raise HTTPException(status_code=503, detail="publishing.not_available")
        return self._desk

    async def publisher(self) -> PublisherApi:
        """The set-up's part (503 without a database)."""
        return await self.stored(self._ready().publisher())

    async def publishing(self) -> PublishApi:
        """The publishing part (503 without a database)."""
        return await self.stored(self._ready().publishing())

    @staticmethod
    async def stored[T](call: Awaitable[T]) -> T:
        """What ``call`` gives, or its failure as a code the page has words for."""
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="publishing.store_unavailable") from None
        except PasskeyError as exc:  # a code only (``publisher.*`` or ``passkey.*``)
            why = {"code": exc.code, "why": publisher_says(exc.code)[:200]}
            raise HTTPException(status_code=409, detail=why) from None

    async def page(self, workspace_id: UUID) -> PublishingOut:
        """The project's publishing as the person acting sees it."""
        if self._desk is None:
            return PublishingOut(available=False)
        principal = acting()
        control, publishing = await self.publisher(), await self.publishing()
        view = await self.stored(control.view(workspace_id, principal))
        listed = await self.stored(publishing.listed(workspace_id))
        return PublishingOut(
            available=True,
            publisher=_publisher_out(view),
            may_connect=view.may_connect,
            may_disconnect=view.may_disconnect,
            may_publish=publishing.may_publish(principal),
            publications=tuple(_publication_out(v) for v in listed),
        )

    async def changed(self, workspace_id: UUID, outcome: PublisherOutcome) -> PublishingOut:
        """The page after a change of the set-up, or why there was none (409)."""
        if outcome.code is PublisherCode.NEEDS_PASSKEY:  # the page's own cue to ask for the passkey
            raise HTTPException(status_code=409, detail=outcome.code.value)
        if outcome.code is not PublisherCode.DONE:
            why = {"code": outcome.code.value, "why": outcome.says[:200]}
            raise HTTPException(status_code=409, detail=why)
        return await self.page(workspace_id)


_BASE = "/api/workspaces/{slug}/publishing"
_RESULT = _BASE + "/results/{review_id}"


def publishing_routes(app: FastAPI, desk: PublishingDesk | None, refuse_foreign: Callable[..., Any]) -> None:
    """The publishing routes, every one behind the workspace door."""
    door = _Door(desk)
    _set_up_routes(app, door, refuse_foreign)
    _result_routes(app, door, refuse_foreign)

    @app.post(_BASE + "/read", dependencies=[Depends(refuse_foreign)])
    async def read_publishing(workspace: InWorkspace) -> PublishingOut:
        return await door.page(workspace.workspace_id)


def _set_up_routes(app: FastAPI, door: _Door, refuse_foreign: Callable[..., Any]) -> None:
    """Connect the publisher, change its folder, disconnect it."""

    @app.post(_BASE + "/connect/options", dependencies=[Depends(refuse_foreign)])
    async def connect_publisher_options(workspace: InWorkspace, body: ConnectPublisherIn) -> StepOptionsOut:
        control = await door.publisher()
        found = await door.stored(
            control.connect_options(
                workspace.workspace_id, repo=body.repo, folder=body.folder, key=body.key, principal=acting()
            )
        )
        return StepOptionsOut(options=dict(found))

    @app.post(_BASE + "/connect", dependencies=[Depends(refuse_foreign)])
    async def connect_publisher(workspace: InWorkspace, body: SignedConnectPublisherIn) -> PublishingOut:
        control = await door.publisher()
        outcome = await door.stored(
            control.connect(
                workspace.workspace_id,
                repo=body.repo,
                folder=body.folder,
                key=body.key,
                credential=body.credential,
                principal=acting(),
            )
        )
        return await door.changed(workspace.workspace_id, outcome)

    @app.post(_BASE + "/folder/options", dependencies=[Depends(refuse_foreign)])
    async def publisher_folder_options(workspace: InWorkspace, body: FolderIn) -> StepOptionsOut:
        control = await door.publisher()
        found = await door.stored(
            control.folder_options(workspace.workspace_id, folder=body.folder, principal=acting())
        )
        return StepOptionsOut(options=dict(found))

    @app.post(_BASE + "/folder", dependencies=[Depends(refuse_foreign)])
    async def set_publisher_folder(workspace: InWorkspace, body: FolderIn) -> PublishingOut:
        control = await door.publisher()
        outcome = await door.stored(
            control.set_folder(
                workspace.workspace_id, folder=body.folder, credential=body.credential, principal=acting()
            )
        )
        return await door.changed(workspace.workspace_id, outcome)

    @app.post(_BASE + "/disconnect", dependencies=[Depends(refuse_foreign)])
    async def disconnect_publisher(workspace: InWorkspace) -> PublishingOut:
        control = await door.publisher()
        outcome = await door.stored(control.disconnect(workspace.workspace_id, principal=acting()))
        return await door.changed(workspace.workspace_id, outcome)


def _result_routes(app: FastAPI, door: _Door, refuse_foreign: Callable[..., Any]) -> None:
    """Show one result as the file it would become, publish it, look for unclear ones."""

    @app.post(
        _RESULT + "/preview",
        dependencies=[Depends(refuse_foreign)],
    )
    async def preview_publication(workspace: InWorkspace, review_id: UUID) -> PreviewOut:
        publishing = await door.publishing()
        found = await door.stored(publishing.preview(workspace.workspace_id, review_id, acting()))
        if isinstance(found, NotNow):
            return PreviewOut(ready=False, code=found.code, says=found.says)
        return PreviewOut(ready=True, file=_file_out(found))

    @app.post(
        _RESULT + "/options",
        dependencies=[Depends(refuse_foreign)],
    )
    async def publication_options(
        workspace: InWorkspace, review_id: UUID, body: DigestIn
    ) -> PublishOptionsOut:
        publishing = await door.publishing()
        found = await door.stored(
            publishing.options(workspace.workspace_id, review_id, body.digest, acting())
        )
        if isinstance(found, NotNow):  # it would be refused: say why, sign nothing
            return PublishOptionsOut(ready=False, code=found.code, says=found.says)
        return PublishOptionsOut(ready=True, options=dict(found))

    @app.post(
        _RESULT + "/publish",
        dependencies=[Depends(refuse_foreign)],
    )
    async def publish_result(workspace: InWorkspace, review_id: UUID, body: SignedDigestIn) -> PublishedOut:
        publishing = await door.publishing()
        outcome = await door.stored(
            publishing.publish(
                workspace.workspace_id, review_id, body.digest, body.credential, principal=acting()
            )
        )
        return PublishedOut(
            code=outcome.code,
            says=outcome.says,
            pull_url=outcome.pull_url,
            publishing=await door.page(workspace.workspace_id),
        )

    @app.post(_BASE + "/check", dependencies=[Depends(refuse_foreign)])
    async def check_publications(workspace: InWorkspace) -> CheckedOut:
        publishing = await door.publishing()
        if not publishing.may_publish(acting()):
            raise HTTPException(status_code=403, detail="publishing.not_allowed")
        says = await door.stored(publishing.check(workspace.workspace_id))
        return CheckedOut(says=says, publishing=await door.page(workspace.workspace_id))

    _close_routes(app, door, refuse_foreign)


def _close_routes(app: FastAPI, door: _Door, refuse_foreign: Callable[..., Any]) -> None:
    """Close one publication GitHub can no longer tell about."""

    @app.post(_BASE + "/publications/{publication_id}/close/options", dependencies=[Depends(refuse_foreign)])
    async def close_options(workspace: InWorkspace, publication_id: UUID) -> PublishOptionsOut:
        publishing = await door.publishing()
        found = await door.stored(publishing.close_options(workspace.workspace_id, publication_id, acting()))
        if isinstance(found, NotNow):
            return PublishOptionsOut(ready=False, code=found.code, says=found.says)
        return PublishOptionsOut(ready=True, options=dict(found))

    @app.post(_BASE + "/publications/{publication_id}/close", dependencies=[Depends(refuse_foreign)])
    async def close_publication(
        workspace: InWorkspace, publication_id: UUID, body: SignedCloseIn
    ) -> PublishedOut:
        publishing = await door.publishing()
        outcome = await door.stored(
            publishing.close(workspace.workspace_id, publication_id, body.credential, principal=acting())
        )
        return PublishedOut(
            code=outcome.code,
            says=outcome.says,
            pull_url=None,
            publishing=await door.page(workspace.workspace_id),
        )


__all__ = ["PublishingDesk", "PublishingOut", "publishing_routes"]
