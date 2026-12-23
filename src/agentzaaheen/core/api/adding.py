"""Adding a project from the Board (F17 slice 5a, ADR-039 amended 24 Oct).

``GET /api/github/repos`` lists the repositories the read-only GitHub keys
cover (each GitHub connection's in the vault, and the key given at start;
G25), each marked if a workspace already reads it, so the Board offers only
repositories Agent Zaaheen can read. ``POST /api/workspaces`` adds a workspace from a
name and (optionally) one of those repositories. No Windows Hello: a new
workspace has no agents, is switched off and has no cap. Its repository is only
saved here: reading it needs a GitHub connection of its own, which the page asks
for next (``use_saved_key``, signed by the owner). After adding, the
workspace directory is read again, so the new address answers at once.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Protocol

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.principal import current
from agentzaaheen.core.api.profile import NotConnectedError
from agentzaaheen.core.api.workspaces import SLUG, WorkspaceDirectory
from agentzaaheen.core.policy import Added, LifecycleVerdict, Operation, may_on_dashboard
from agentzaaheen.core.sdk import REPO_PATTERN, SourceError
from agentzaaheen.core.store import StoreError, WorkspaceRow


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RepoOption(_View):
    """One repository the token covers. ``used_by``: the workspace that reads it already, if any."""

    repo: str = Field(pattern=REPO_PATTERN)
    used_by: str | None = Field(default=None, pattern=SLUG)


class RepoList(_View):
    """What the Add a project form offers. ``connected``: some GitHub key can list repositories."""

    repos: tuple[RepoOption, ...]
    connected: bool


class AddIn(_View):
    """A new project: its name, and the repository it reads (or none)."""

    name: str = Field(max_length=200)
    repo: str | None = Field(default=None, max_length=142)


class AddedOut(_View):
    """The new workspace's address and name."""

    slug: str = Field(pattern=SLUG)
    name: str = Field(max_length=80)


class WorkspaceAdding(Protocol):
    """What the adding routes need (``LaptopAdding`` in real use)."""

    @property
    def connected(self) -> bool:
        """True if GitHub may be read at all (a key given at start, or a vault to connect it in)."""
        ...

    async def repos(self) -> list[RepoOption]:
        """The repositories the keys cover.

        Raises ``SourceError`` if GitHub cannot be read, ``NotConnectedError`` if no key is connected yet.
        """
        ...

    async def add(self, name: str, repo: str | None) -> Added:
        """Add a workspace."""
        ...

    async def active(self) -> list[WorkspaceRow]:
        """The workspaces the dashboard serves."""
        ...


def adding_routes(
    app: FastAPI,
    adding: WorkspaceAdding | None,
    directory: WorkspaceDirectory,
    refuse_foreign: Callable[..., Any],
) -> None:
    """The routes for adding a project."""

    def _may_add() -> bool:
        """Only someone who may add a project sees the repositories every workspace's key can read."""
        asking = current()
        if asking is None:  # sign-in off: this computer's owner
            return True
        role = asking.tenant_role
        return role is not None and may_on_dashboard(role, Operation.ADD_WORKSPACE, datetime.now(UTC))

    def ready() -> WorkspaceAdding:
        if adding is None:
            raise HTTPException(status_code=503, detail="workspaces.read_only")
        return adding

    @app.get("/api/github/repos")
    async def list_repos() -> RepoList:
        if adding is None or not adding.connected or not _may_add():
            return RepoList(repos=(), connected=False)
        try:
            return RepoList(repos=tuple(await adding.repos()), connected=True)
        except NotConnectedError:
            return RepoList(repos=(), connected=False)
        except SourceError as exc:
            raise HTTPException(status_code=503, detail=exc.code.value) from None
        except StoreError:
            raise HTTPException(status_code=503, detail="workspaces.store_unavailable") from None

    @app.post("/api/workspaces", status_code=201, dependencies=[Depends(refuse_foreign)])
    async def add(wanted: AddIn) -> AddedOut:
        rules = ready()
        try:
            added = await rules.add(wanted.name, wanted.repo)
            if added.verdict is not LifecycleVerdict.DONE or added.workspace is None:
                raise HTTPException(status_code=409, detail=added.verdict.value)
            directory.replace(await rules.active())
        except SourceError as exc:
            raise HTTPException(status_code=503, detail=exc.code.value) from None
        except StoreError:
            raise HTTPException(status_code=503, detail="workspaces.store_unavailable") from None
        return AddedOut(slug=added.workspace.slug, name=added.workspace.name)
