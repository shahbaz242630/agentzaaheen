"""The tenant's own settings on the Customize page (white label A3).

``GET /api/settings`` says the time zone, the briefing's two times, the
meeting day, the owner's name and the product's name (the defaults when none
were saved, or when there is no database: then ``switches`` is false and the
page shows them read-only). Changing them answers ``settings.needs_passkey``
until Windows Hello signs that exact change (``/api/settings/options``, then
the save again with the signed answer). Both changes are same-origin only.

The body's fields are plain text with generous limits: the rules (a known
zone, ``HH:MM``, gathering first, a weekday, short names) are the policy
layer's, which answers one ``settings.bad_*`` code.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from fastapi import Depends, FastAPI, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from agentzaaheen.core.api.agents import StepUpOptions
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import DEFAULT_SETTINGS, SavedSettings, SettingsVerdict, TenantSettings
from agentzaaheen.core.store import StoreError

_MAX_TEXT = 200  # far above every rule's limit: the policy layer gives the real reason


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SettingsIn(_View):
    """The settings the page sends (checked by the policy layer)."""

    time_zone: str = Field(max_length=_MAX_TEXT)
    briefing_gather_time: str = Field(max_length=_MAX_TEXT)
    briefing_send_time: str = Field(max_length=_MAX_TEXT)
    weekly_meeting_day: str = Field(max_length=_MAX_TEXT)
    owner_display_name: str = Field(max_length=_MAX_TEXT)
    product_name: str = Field(max_length=_MAX_TEXT)

    def wanted(self) -> TenantSettings:
        """The same values as the policy layer's settings."""
        return TenantSettings(**self.model_dump(exclude={"credential"}))


class SignedSettingsIn(SettingsIn):
    """The settings and Windows Hello's signed answer, once the save has asked for one."""

    credential: dict[str, Any] | None = None


class SettingsOut(_View):
    """What the page shows. ``switches``: they can be changed here (there is a database)."""

    switches: bool
    time_zone: str
    briefing_gather_time: str
    briefing_send_time: str
    weekly_meeting_day: str
    owner_display_name: str
    product_name: str
    changed_at: AwareDatetime | None


class TenantSettingsApi(Protocol):
    """What the routes need (``TenantSettingsControl`` in real use)."""

    async def read(self) -> SavedSettings:
        """The settings in use now."""
        ...

    async def options(self, wanted: TenantSettings) -> dict[str, Any]:
        """Options for Windows Hello to sign changing to exactly ``wanted``."""
        ...

    async def save(self, wanted: TenantSettings, credential: dict[str, Any] | None) -> SettingsVerdict:
        """Save once this exact change is signed."""
        ...


def _out(saved: SavedSettings, *, switches: bool) -> SettingsOut:
    values = saved.settings
    return SettingsOut(
        switches=switches,
        time_zone=values.time_zone,
        briefing_gather_time=values.briefing_gather_time,
        briefing_send_time=values.briefing_send_time,
        weekly_meeting_day=values.weekly_meeting_day,
        owner_display_name=values.owner_display_name,
        product_name=values.product_name,
        changed_at=saved.changed_at,
    )


def settings_routes(
    app: FastAPI, settings: TenantSettingsApi | None, refuse_foreign: Callable[..., Any]
) -> None:
    """The routes for the tenant's settings."""

    def ready() -> TenantSettingsApi:
        if settings is None:
            raise HTTPException(status_code=503, detail="settings.read_only")
        return settings

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="settings.store_unavailable") from None
        except PasskeyError as exc:
            raise HTTPException(status_code=409, detail=exc.code) from None

    @app.get("/api/settings")
    async def read() -> SettingsOut:
        if settings is None:
            return _out(SavedSettings(DEFAULT_SETTINGS, None), switches=False)
        return _out(await stored(settings.read()), switches=True)

    @app.post("/api/settings/options", dependencies=[Depends(refuse_foreign)])
    async def options(given: SettingsIn) -> StepUpOptions:
        return StepUpOptions(options=await stored(ready().options(given.wanted())))

    @app.post("/api/settings", dependencies=[Depends(refuse_foreign)])
    async def save(given: SignedSettingsIn) -> SettingsOut:
        verdict = await stored(ready().save(given.wanted(), given.credential))
        if verdict is not SettingsVerdict.SAVED:
            raise HTTPException(status_code=409, detail=verdict.value)
        return await read()
