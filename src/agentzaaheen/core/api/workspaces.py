"""The workspace door: the dashboard picks a workspace once, by its address, and nowhere else (ADR-039).

Every per-project route is ``/api/workspaces/{slug}/...`` and takes its
workspace through :data:`InWorkspace`. The door looks the slug up in the
server's own list (:class:`WorkspaceDirectory`, from the database on the
laptop, never from the browser) and hands the route that one workspace.
Nothing further in takes a workspace from a request body, so a wrong id in the
middle of the code has nowhere to go. An unknown slug is refused.

The door is also where workspace roles count (ADR-042 slice 4): a person with
no role in the workspace, tenant-wide or there, gets the same 404 as for an
unknown slug (the workspace does not exist for them, so nothing says it is
there), and a person with one acts inside it with the higher of their tenant
role and their role there (:meth:`~agentzaaheen.core.policy.Principal.in_workspace`).
Every route that names a workspace must take it through :data:`InWorkspace`;
a test walks the route list so a new one cannot skip it. :func:`uses_door`
tells the session gate which routes are a workspace's.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Path, Request
from fastapi.dependencies.models import Dependant

from agentzaaheen.core.api.principal import act_as, current
from agentzaaheen.core.store import WorkspaceRow

SLUG = r"^[a-z0-9]+(-[a-z0-9]+)*$"
# Where the door leaves the chosen workspace's slug for the request's log line.
SCOPE_KEY = "agentzaaheen.workspace"


class WorkspaceDirectory:
    """The tenant's active workspaces this dashboard serves, read by the server from the database.

    Read at start, and again whenever a workspace is archived or brought back,
    so an archived workspace's address stops answering at once.
    """

    def __init__(self, workspaces: Sequence[WorkspaceRow]) -> None:
        self._by_slug = _by_slug(workspaces)

    def replace(self, workspaces: Sequence[WorkspaceRow]) -> None:
        """Serve this list from now on (read fresh from the database)."""
        self._by_slug = _by_slug(workspaces)

    def all(self) -> tuple[WorkspaceRow, ...]:
        """Every workspace, in the order given."""
        return tuple(self._by_slug.values())

    def find(self, slug: str) -> WorkspaceRow | None:
        """One workspace by its address, or ``None``."""
        return self._by_slug.get(slug)

    def by_id(self, workspace_id: UUID) -> WorkspaceRow | None:
        """One active workspace by its id, or ``None`` (archived or unknown)."""
        return next((w for w in self._by_slug.values() if w.workspace_id == workspace_id), None)


def _by_slug(workspaces: Sequence[WorkspaceRow]) -> dict[str, WorkspaceRow]:
    found = {w.slug: w for w in workspaces}
    if len(found) != len(workspaces):
        raise ValueError("workspace slugs must be unique")
    return found


def directory_of(request: Request) -> WorkspaceDirectory:
    """The directory the app was built with."""
    found = request.app.state.workspaces
    if not isinstance(found, WorkspaceDirectory):  # pragma: no cover  # create_app always sets it
        raise TypeError("the app has no workspace directory")
    return found


async def door(request: Request, slug: Annotated[str, Path(pattern=SLUG, max_length=64)]) -> WorkspaceRow:
    """The workspace in the address, or 404 ``workspace.not_found`` (also when the person has no role in it).

    With a person acting, the rest of the request acts for them inside this workspace. Async on purpose:
    a plain function would run in a worker thread, and the person set there would not reach the route.
    """
    found = directory_of(request).find(slug)
    who = current()
    if found is None or (who is not None and not who.sees(found.workspace_id)):
        raise HTTPException(status_code=404, detail="workspace.not_found")
    request.scope[SCOPE_KEY] = found.slug
    if who is not None:
        act_as(who.in_workspace(found.workspace_id))
    return found


def visible(request: Request) -> tuple[WorkspaceRow, ...]:
    """The active workspaces the acting person has a role in (all of them when nobody is known)."""
    who = current()
    return tuple(w for w in directory_of(request).all() if who is None or who.sees(w.workspace_id))


def _through_door(dependant: Dependant) -> bool:
    return any(d.call is door or _through_door(d) for d in dependant.dependencies)


def uses_door(route: object) -> bool:
    """Whether a route takes its workspace through the door (it is a workspace's route)."""
    dependant = getattr(route, "dependant", None)
    return isinstance(dependant, Dependant) and _through_door(dependant)


InWorkspace = Annotated[WorkspaceRow, Depends(door)]
