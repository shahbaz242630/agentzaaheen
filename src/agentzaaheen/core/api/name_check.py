"""Customize -> Customer names: the customer-name check, set up by a customer alone (white label G24).

- ``GET /api/name-check``: whether the check is on and, per active project,
  how many fingerprints it holds, which sources fed its last fill (with what
  each said, in plain English) and when; never a name.
- ``POST /api/name-check/turn-on``: make the key (once, never overwriting one),
  use it at once with no restart, and fill every project.
- ``POST /api/workspaces/{slug}/name-check/refresh``: read that project's
  connected Paddle and Stripe again now.
- ``POST /api/workspaces/{slug}/name-check/names``: names typed one per line,
  fingerprinted in this request at once.

The typed names are read from the raw body by hand, on purpose: a field the
framework checked could echo the text back in a refusal. Every refusal here is
one fixed code; the request log line names the route template only, and the
audit entry and log line say counts only. Nothing here is ever stored but the
fingerprints. All changes are same-origin only and an admin's (no passkey:
more names only make every check stricter).
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict

from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.name_check import (
    MAX_TYPED_CHARS,
    SOURCE_READ,
    NameCheckStatus,
    NameCheckVerdict,
    ProjectNames,
    SourceFill,
    TypedCount,
)
from agentzaaheen.core.sdk import explain
from agentzaaheen.core.store import StoreError, WorkspaceRow

EXPLAINS = (
    "Agents' findings and reply drafts are checked for your customers' names. Names are turned into codes "
    "at once; the names themselves are never kept."
)
MAX_BODY_BYTES = MAX_TYPED_CHARS * 4 + 1024  # every character at its widest in UTF-8, and the JSON around it
_LABEL = {"paddle": "Paddle", "stripe": "Stripe"}
_STATUS = {
    NameCheckVerdict.NOT_ALLOWED: 403,
    NameCheckVerdict.OFF: 409,
    NameCheckVerdict.KEY_UNUSABLE: 409,
    NameCheckVerdict.NO_NAMES: 422,
    NameCheckVerdict.TOO_MANY: 422,
}
BAD_NAMES = "name_check.bad_names"


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SourceOut(_View):
    """One source of a project's last fill: how it went, in our words, and its counts."""

    source: str
    label: str
    ok: bool
    outcome: str
    said: str
    names: int
    new: int


class ProjectNamesOut(_View):
    """One project: fingerprints held, its last fill and when names were last added from email or by hand."""

    slug: str
    name: str
    prints: int
    refreshed_at: AwareDatetime | None
    sources: tuple[SourceOut, ...]
    email_at: AwareDatetime | None
    typed_at: AwareDatetime | None


class NameCheckOut(_View):
    """The panel. ``switches``: there is a database, so the check can be set up here."""

    switches: bool
    on: bool
    explains: str = EXPLAINS
    projects: tuple[ProjectNamesOut, ...] = ()


class TypedOut(_View):
    """What a typed batch gave (counts only), and the panel after it."""

    names: int
    prints: int
    new: int
    page: NameCheckOut


class NameCheckApi(Protocol):
    """What the routes need (``core.policy.name_check.NameCheck`` in real use)."""

    async def status(self) -> NameCheckStatus:
        """Whether the check is on, and each active project's counts."""
        ...

    async def turn_on(self, principal: Principal) -> NameCheckVerdict:
        """Make the key once, use it at once, fill every project."""
        ...

    async def refresh(self, workspace: WorkspaceRow, principal: Principal) -> NameCheckVerdict:
        """Read the project's sources again now."""
        ...

    async def add_typed(
        self, workspace: WorkspaceRow, text: str, principal: Principal
    ) -> tuple[NameCheckVerdict, TypedCount]:
        """Fingerprint names typed one per line, at once."""
        ...


def label_of(source: str) -> str:
    """A source's name as the page shows it (``paddle`` reads as ``Paddle``)."""
    return _LABEL.get(source, source[:1].upper() + source[1:])


def _source_out(fill: SourceFill) -> SourceOut:
    label = label_of(fill.source)
    ok = fill.outcome == SOURCE_READ
    if ok:
        said = f"{fill.names} names read, {fill.new} new."
    else:
        found = explain(fill.outcome, vendor=label)
        said = f"{found.what} {found.fix}"
    return SourceOut(
        source=fill.source,
        label=label,
        ok=ok,
        outcome=fill.outcome,
        said=said,
        names=fill.names,
        new=fill.new,
    )


def _project_out(project: ProjectNames) -> ProjectNamesOut:
    return ProjectNamesOut(
        slug=project.workspace.slug,
        name=project.workspace.name,
        prints=project.prints,
        refreshed_at=project.refreshed_at,
        sources=tuple(_source_out(fill) for fill in project.sources),
        email_at=project.email_at,
        typed_at=project.typed_at,
    )


def page_of(status: NameCheckStatus) -> NameCheckOut:
    """The panel for ``status``."""
    return NameCheckOut(switches=True, on=status.on, projects=tuple(_project_out(p) for p in status.projects))


async def typed_text(request: Request) -> str:
    """The ``names`` text of the raw JSON body; one fixed code for anything else (never echoing it)."""
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail=NameCheckVerdict.TOO_MANY.value)
    try:
        body = json.loads(raw)
    except ValueError:
        raise HTTPException(status_code=422, detail=BAD_NAMES) from None
    text = body.get("names") if isinstance(body, dict) else None
    if not isinstance(text, str) or set(body) != {"names"}:
        raise HTTPException(status_code=422, detail=BAD_NAMES)
    return text


def name_check_routes(app: FastAPI, check: NameCheckApi | None, refuse_foreign: Callable[..., Any]) -> None:
    """The customer-name check's routes."""

    def ready() -> NameCheckApi:
        if check is None:
            raise HTTPException(status_code=503, detail="name_check.read_only")
        return check

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="name_check.store_unavailable") from None

    def judged(verdict: NameCheckVerdict) -> None:
        if verdict is not NameCheckVerdict.DONE:
            raise HTTPException(status_code=_STATUS.get(verdict, 409), detail=verdict.value)

    async def page() -> NameCheckOut:
        return page_of(await stored(ready().status()))

    @app.get("/api/name-check")
    async def read() -> NameCheckOut:
        if check is None:
            return NameCheckOut(switches=False, on=False)
        return await page()

    @app.post("/api/name-check/turn-on", dependencies=[Depends(refuse_foreign)])
    async def turn_on() -> NameCheckOut:
        judged(await stored(ready().turn_on(acting())))
        return await page()

    @app.post("/api/workspaces/{slug}/name-check/refresh", dependencies=[Depends(refuse_foreign)])
    async def refresh(workspace: InWorkspace) -> NameCheckOut:
        judged(await stored(ready().refresh(workspace, acting())))
        return await page()

    @app.post("/api/workspaces/{slug}/name-check/names", dependencies=[Depends(refuse_foreign)])
    async def add_names(workspace: InWorkspace, request: Request) -> TypedOut:
        desk, principal = ready(), acting()
        text = await typed_text(request)
        verdict, counted = await stored(desk.add_typed(workspace, text, principal))
        del text  # the names go no further than this request
        judged(verdict)
        return TypedOut(names=counted.names, prints=counted.prints, new=counted.new, page=await page())


__all__ = [
    "BAD_NAMES",
    "EXPLAINS",
    "NameCheckApi",
    "NameCheckOut",
    "TypedOut",
    "label_of",
    "name_check_routes",
    "page_of",
    "typed_text",
]
