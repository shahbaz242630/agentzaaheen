"""The items of a shared account that belong to no project, and the owner's "Belongs to" (20 Dec 2026).

One Healthchecks project often holds the checks of every product. The app matches each check to its
project by itself (``core.sdk.shared``); the ones it cannot match are never silent:

- ``GET /api/assignments`` lists them, each once (by its key) across every workspace's connection:
  its name, short name and status, with the connector's name and the projects it may be given to.
  The names come from the vendor's answer, in memory only: never stored, never logged. ``checked``
  False means no shared account has been read yet (so "none" is not claimed).
- ``POST /api/assignments/options`` gives Windows Hello options that sign exactly one choice
  (``step:assign:...``, made by :class:`~agentzaaheen.core.policy.assignments.AssignmentControl`);
  ``POST /api/assignments`` sends the choice (``project`` null clears it) and the signed answer, then
  answers with the new list. Without a signature it answers ``assign.needs_passkey`` (409).

Home's Action required counts the same list; Customize, Connectors shows it beside the connections.
All of it as the signed-in person, from our own page only (``refuse_foreign``), and only for someone
who may edit the tenant's settings (``EDIT_TENANT_SETTINGS``): check names can reveal other
workspaces' products to a person invited to one workspace only. Anyone else gets 403
``assign.not_allowed`` (Home then simply shows no item).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.agents import StepUpOptions
from agentzaaheen.core.api.principal import acting, current
from agentzaaheen.core.api.workspaces import SLUG, WorkspaceDirectory
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy.access import Operation
from agentzaaheen.core.policy.assignments import AssignmentControl, AssignVerdict
from agentzaaheen.core.policy.principal import may_on_dashboard
from agentzaaheen.core.runner.connections import UnownedItems
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.sdk.shared import ITEM_KEY
from agentzaaheen.core.store import StoreError

CONNECTOR = r"^[a-z][a-z0-9_-]{0,63}$"
MAX_LISTED = 200  # items shown at most (one account's checks are at most 200)

_STATUS: Mapping[AssignVerdict, int] = {
    AssignVerdict.NEEDS_PASSKEY: 409,
    AssignVerdict.PASSKEY_FAILED: 409,
    AssignVerdict.NOT_ALLOWED: 403,
    AssignVerdict.BAD_ITEM: 422,
    AssignVerdict.UNKNOWN_ITEM: 404,
    AssignVerdict.UNKNOWN_PROJECT: 404,
}


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class UnownedItemView(_View):
    """One item that belongs to no project: its key (what a choice names), name, short name and status."""

    key: str
    name: str | None
    slug: str | None
    status: str


class UnownedGroupView(_View):
    """One shared connector's items with no project."""

    connector: str
    display_name: str
    items: tuple[UnownedItemView, ...]


class ProjectChoice(_View):
    """A project an item may be given to."""

    slug: str
    name: str


class AssignmentsPage(_View):
    """The items with no project. ``available`` False: not on this server; ``checked`` False: none read."""

    available: bool
    checked: bool = False
    count: int = 0
    groups: tuple[UnownedGroupView, ...] = ()
    projects: tuple[ProjectChoice, ...] = ()


class AssignIn(_View):
    """One choice: this item of this connector belongs to ``project`` (``None``: to no project by choice)."""

    connector: str = Field(pattern=CONNECTOR, max_length=64)
    key: str = Field(pattern=ITEM_KEY, max_length=64)
    project: Annotated[str, Field(pattern=SLUG, max_length=64)] | None = None


class SignedAssignIn(AssignIn):
    """The choice and the passkey's signed answer (none yet: the server asks for one)."""

    credential: dict[str, Any] | None = None


class AssignmentsDesk:
    """What the routes need: the list of items with no project, the control, and each connector's name."""

    def __init__(
        self,
        unowned: Callable[[], Awaitable[UnownedItems]],
        control: Callable[[], Awaitable[AssignmentControl]],
        names: Mapping[str, str],
    ) -> None:
        self.unowned = unowned
        self.control = control
        self.names = dict(names)


def page_of(found: UnownedItems, names: Mapping[str, str], directory: WorkspaceDirectory) -> AssignmentsPage:
    """The page's view of the items with no project."""
    groups = tuple(
        UnownedGroupView(
            connector=group.connector,
            display_name=names.get(group.connector, group.connector),
            items=tuple(
                UnownedItemView(key=item.key, name=item.name, slug=item.slug, status=item.status)
                for item in group.items[:MAX_LISTED]
            ),
        )
        for group in found.groups
    )
    return AssignmentsPage(
        available=True,
        checked=found.checked,
        count=sum(len(group.items) for group in groups),
        groups=groups,
        projects=tuple(ProjectChoice(slug=w.slug, name=w.name) for w in directory.all()),
    )


def assignment_routes(
    app: FastAPI,
    desk: AssignmentsDesk | None,
    directory: WorkspaceDirectory,
    refuse_foreign: Callable[..., Any],
) -> None:
    """The routes. Without ``desk`` (no database or vault) the list says it is not available here."""
    log = get_logger("agentzaaheen.api")

    def ready() -> AssignmentsDesk:
        if desk is None:
            raise HTTPException(status_code=503, detail="assign.not_available")
        return desk

    def settings_editor() -> None:
        """Only someone who may edit the tenant's settings sees or chooses: check names cross workspaces."""
        asking = current()
        if asking is None:  # sign-in off: this computer's owner
            return
        role = asking.tenant_role  # None: a person of some workspaces only
        if role is None or not may_on_dashboard(role, Operation.EDIT_TENANT_SETTINGS, datetime.now(UTC)):
            raise HTTPException(status_code=403, detail=AssignVerdict.NOT_ALLOWED.value)

    async def page(here: AssignmentsDesk) -> AssignmentsPage:
        return page_of(await here.unowned(), here.names, directory)

    async def guarded[T](call: Callable[[], Awaitable[T]]) -> T:
        try:
            return await call()
        except StoreError as exc:
            say(log, "assignments_store_failed", code=exc.code.value)
            raise HTTPException(status_code=503, detail="assign.store_unavailable") from None
        except PasskeyError as exc:  # a code only (``assign.*`` or ``passkey.*``)
            status = {v.value: s for v, s in _STATUS.items()}.get(exc.code, 409)
            raise HTTPException(status_code=status, detail=exc.code) from None

    @app.get("/api/assignments")
    async def get_assignments() -> AssignmentsPage:
        if desk is None:
            return AssignmentsPage(available=False)
        settings_editor()
        return await guarded(lambda: page(desk))

    @app.post("/api/assignments/options", dependencies=[Depends(refuse_foreign)])
    async def options(body: AssignIn) -> StepUpOptions:
        here = ready()
        settings_editor()
        control = await guarded(here.control)
        found = await guarded(
            lambda: control.options(body.connector, body.key, body.project, principal=acting())
        )
        return StepUpOptions(options=dict(found))

    @app.post("/api/assignments", dependencies=[Depends(refuse_foreign)])
    async def assign(body: SignedAssignIn) -> AssignmentsPage:
        here = ready()
        control = await guarded(here.control)
        verdict = await guarded(
            lambda: control.save(body.connector, body.key, body.project, body.credential, principal=acting())
        )
        if verdict is not AssignVerdict.SAVED:
            raise HTTPException(status_code=_STATUS[verdict], detail=verdict.value)
        return await guarded(lambda: page(here))
