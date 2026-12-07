"""A project's email triage lists on the dashboard (ADR-045 E3, ADR-042 amendment a).

Every route sits behind the workspace door (``/api/workspaces/{slug}/...``) and
names the person acting, so every one is a POST:

- ``.../email-settings/read``: the VIP senders, routine categories and languages
  for a member or above (a viewer gets ``may_read: false`` and no lists), whether
  this person may change them, and the categories that may be routine;
- ``.../email-settings``: a change. One that only raises classes is saved for an
  admin at once; one that lowers the ladder answers ``email_settings.needs_passkey``
  until Windows Hello signs exactly those lists (``.../email-settings/options``).
  Any refusal is a 409 with its code.

Nothing here reads or sends an email.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.email_settings import ChangeVerdict, SettingsVerdict, SettingsView
from agentzaaheen.core.sdk.email_triage import (
    MAX_LANGUAGES,
    MAX_VIPS,
    ROUTINE_CHOICES,
    TriageSettings,
    clean_lists,
)
from agentzaaheen.core.store import StoreError, WorkspaceRow

_OK = frozenset({SettingsVerdict.SAVED, SettingsVerdict.UNCHANGED})


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ListsIn(_View):
    """The lists a person wants (cleaned and checked again by the policy)."""

    vip_senders: tuple[str, ...] = Field(default=(), max_length=MAX_VIPS)
    routine_categories: tuple[str, ...] = Field(default=(), max_length=len(ROUTINE_CHOICES))
    languages: tuple[str, ...] = Field(default=(), max_length=MAX_LANGUAGES)

    def wanted(self) -> TriageSettings:
        """The lists as the policy reads them."""
        return clean_lists(self.vip_senders, self.routine_categories, self.languages)


class ChangeIn(ListsIn):
    """A change, with Windows Hello's signed answer when it lowers the ladder."""

    credential: dict[str, Any] | None = None


class EmailSettingsOut(_View):
    """The lists as the page shows them (empty for someone who may not read them)."""

    may_read: bool
    may_change: bool
    vip_senders: tuple[str, ...]
    routine_categories: tuple[str, ...]
    languages: tuple[str, ...]
    routine_choices: tuple[str, ...] = ROUTINE_CHOICES
    changed_at: datetime | None = None


class StepUpOptionsOut(_View):
    """WebAuthn options for signing exactly one set of lists."""

    options: dict[str, Any]


class EmailSettingsApi(Protocol):
    """The lists' rules (``policy.EmailSettingsControl`` in real use)."""

    async def read(self, workspace_id: UUID, principal: Principal) -> SettingsView:
        """The lists, if this person may read them."""
        ...

    async def options(self, workspace_id: UUID, wanted: TriageSettings) -> dict[str, object]:
        """Windows Hello options for exactly these lists."""
        ...

    async def change(
        self,
        workspace_id: UUID,
        wanted: TriageSettings,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> ChangeVerdict:
        """Keep these lists, if this person may."""
        ...


def _out(view: SettingsView) -> EmailSettingsOut:
    lists = view.lists
    return EmailSettingsOut(
        may_read=view.may_read,
        may_change=view.may_change,
        vip_senders=tuple(sorted(lists.vip_senders)) if view.may_read else (),
        routine_categories=tuple(sorted(lists.routine_categories)) if view.may_read else (),
        languages=tuple(sorted(lists.languages)) if view.may_read else (),
        changed_at=view.changed_at,
    )


def email_settings_routes(
    app: FastAPI, settings: EmailSettingsApi | None, refuse_foreign: Callable[..., Any]
) -> None:
    """The email triage lists' routes, every one behind the workspace door."""

    def ready() -> EmailSettingsApi:
        if settings is None:
            raise HTTPException(status_code=503, detail="email_settings.read_only")
        return settings

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="email_settings.store_unavailable") from None
        except PasskeyError as exc:
            raise HTTPException(status_code=409, detail=exc.code) from None

    async def shown(workspace: WorkspaceRow) -> EmailSettingsOut:
        return _out(await stored(ready().read(workspace.workspace_id, acting())))

    @app.post("/api/workspaces/{slug}/email-settings/read", dependencies=[Depends(refuse_foreign)])
    async def read_email_settings(workspace: InWorkspace) -> EmailSettingsOut:
        return await shown(workspace)

    @app.post("/api/workspaces/{slug}/email-settings/options", dependencies=[Depends(refuse_foreign)])
    async def email_settings_options(workspace: InWorkspace, lists: ListsIn) -> StepUpOptionsOut:
        options = await stored(ready().options(workspace.workspace_id, lists.wanted()))
        return StepUpOptionsOut(options=options)

    @app.post("/api/workspaces/{slug}/email-settings", dependencies=[Depends(refuse_foreign)])
    async def change_email_settings(workspace: InWorkspace, change: ChangeIn) -> EmailSettingsOut:
        verdict = await stored(
            ready().change(workspace.workspace_id, change.wanted(), change.credential, principal=acting())
        )
        if verdict not in _OK:
            raise HTTPException(status_code=409, detail=verdict.value)
        return await shown(workspace)


__all__ = [
    "ChangeIn",
    "EmailSettingsApi",
    "EmailSettingsOut",
    "ListsIn",
    "email_settings_routes",
]
