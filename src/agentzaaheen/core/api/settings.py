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

The owner's **site address** (ADR-042 §8) has its own routes and its own
signature: ``GET /api/settings/site`` (the address, or none, and the address
this page was opened at), ``POST /api/settings/site/options`` and
``POST /api/settings/site`` (blank clears it). Only an owner may change it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from agentzaaheen.core.api.agents import StepUpOptions
from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.sites import base_here
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import (
    DEFAULT_SETTINGS,
    Principal,
    SavedSettings,
    SavedSite,
    SettingsVerdict,
    SiteVerdict,
    TenantSettings,
)
from agentzaaheen.core.store import StoreError

_MAX_TEXT = 200  # far above every rule's limit: the policy layer gives the real reason
_MAX_ADDRESS = 600  # twice the site address's own limit: the policy layer gives the real reason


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


class SiteAddressIn(_View):
    """The site address the page sends; blank or missing clears it (checked by the policy layer)."""

    address: str | None = Field(default=None, max_length=_MAX_ADDRESS)


class SignedSiteAddressIn(SiteAddressIn):
    """The address and the owner's signed answer, once the save has asked for one."""

    credential: dict[str, Any] | None = None


class SiteAddressOut(_View):
    """The site address (``None``: localhost only), and the address this page was opened at.

    ``switches``: it can be changed here (there is a database and sign-in, so the site can be answered).
    """

    switches: bool
    address: str | None
    opened_at: str
    changed_at: AwareDatetime | None


class SiteAddressApi(Protocol):
    """What the site address routes need (``SiteAddressControl`` in real use)."""

    async def read(self) -> SavedSite:
        """The site address in use now."""
        ...

    async def options(self, address: str | None, *, principal: Principal) -> dict[str, Any]:
        """Options for the owner's passkey to sign exactly this address (``None``: clear it)."""
        ...

    async def save(
        self, address: str | None, credential: dict[str, Any] | None, *, principal: Principal
    ) -> SiteVerdict:
        """Save once the owner signed this exact address."""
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
    app: FastAPI,
    settings: TenantSettingsApi | None,
    refuse_foreign: Callable[..., Any],
    site: SiteAddressApi | None = None,
) -> None:
    """The routes for the tenant's settings, and for the owner's site address."""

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

    def site_ready() -> SiteAddressApi:
        if site is None:
            raise HTTPException(status_code=503, detail="site.read_only")
        return site

    @app.get("/api/settings/site")
    async def read_site(request: Request) -> SiteAddressOut:
        saved = SavedSite(None, None) if site is None else await stored(site.read())
        return SiteAddressOut(
            switches=site is not None,
            address=saved.address,
            opened_at=base_here(request),
            changed_at=saved.changed_at,
        )

    @app.post("/api/settings/site/options", dependencies=[Depends(refuse_foreign)])
    async def site_options(given: SiteAddressIn) -> StepUpOptions:
        return StepUpOptions(options=await stored(site_ready().options(given.address, principal=acting())))

    @app.post("/api/settings/site", dependencies=[Depends(refuse_foreign)])
    async def save_site(given: SignedSiteAddressIn, request: Request) -> SiteAddressOut:
        verdict = await stored(site_ready().save(given.address, given.credential, principal=acting()))
        if verdict is not SiteVerdict.SAVED:
            raise HTTPException(status_code=409, detail=verdict.value)
        return await read_site(request)
