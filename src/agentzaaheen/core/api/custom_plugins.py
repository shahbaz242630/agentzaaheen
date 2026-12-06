"""The Customize page's Plugins tab: custom plugins uploaded for review, and removed (ADR-041 slice 4a).

``GET /api/plugins/custom`` lists the plugins uploaded (what each brings, never
the files' text). ``GET /api/plugins/custom/{name}`` is one plugin's whole
review: every file with its text, its skills, MCP servers, hooks and scripts.
``POST /api/plugins/custom`` uploads one: the page sends the zip as base64
inside JSON (so the same "our page only" guard as every other write
applies), at most 5 MB; it is read in memory and kept for review only.
``POST /api/plugins/custom/{name}/remove`` removes it. Slice 4b:
``/approve/options`` then ``/approve`` approve the skills the Chairman ticked
(the upload's fingerprint and the skill ids), signed with Windows Hello;
``/off`` switches it off at once. All as the signed-in Chairman.

Only approved skills are ever used, by the chat, as untrusted text; hooks,
scripts, commands and agents never run. The page shows every text as plain
text (never markup), marked as the plugin's own words.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Annotated, Any, Protocol

from fastapi import Depends, FastAPI, HTTPException, Path, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from agentzaaheen.core.api.agents import StepUpOptions
from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Channel, CustomPluginControl, PluginVerdict, Refusal
from agentzaaheen.core.registry import Layout, McpKind, PluginUpload
from agentzaaheen.core.registry.upload import MAX_ZIP_BYTES
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import CustomPluginRow, StoreError

_NAME = r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$"
MAX_BASE64 = (MAX_ZIP_BYTES + 2) // 3 * 4
MAX_REQUEST_BYTES = MAX_BASE64 + 1024  # the JSON around it
MAX_WHY = 200  # what the page reads of a refusal's reason
_REFUSED_STATUS = {
    PluginVerdict.NOT_ALLOWED: 403,
    PluginVerdict.REFUSED: 422,
    PluginVerdict.RESERVED_NAME: 422,
    PluginVerdict.NAME_TAKEN: 409,
    PluginVerdict.UNKNOWN_PLUGIN: 404,
    PluginVerdict.NEEDS_PASSKEY: 409,
    PluginVerdict.PASSKEY_FAILED: 409,
    PluginVerdict.CHANGED: 409,
    PluginVerdict.NO_SKILLS: 422,
    PluginVerdict.UNKNOWN_SKILL: 422,
    PluginVerdict.ALREADY_APPROVED: 409,
    PluginVerdict.NOT_ON: 409,
}
_FINGERPRINT = r"^[0-9a-f]{64}$"
_SKILL = r"^[a-z0-9]+(-[a-z0-9]+)*$"
type SkillId = Annotated[str, Field(pattern=_SKILL, max_length=64)]


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class PluginSummary(_View):
    """One uploaded plugin: what it brings; ``approved``: only its approved skills are usable."""

    name: str
    description: str
    version: str | None
    layout: Layout
    fingerprint: str
    size: int
    status: str
    added_at: AwareDatetime
    files: int
    skills: int
    mcp_web: int
    mcp_command: int
    hooks: bool
    scripts: int
    approved_skills: tuple[str, ...] = ()
    approved_at: AwareDatetime | None = None


class CustomPluginsPage(_View):
    """The uploaded plugins. ``available``: plugins can be uploaded here (a database is connected)."""

    available: bool
    max_bytes: int = MAX_ZIP_BYTES
    plugins: tuple[PluginSummary, ...] = ()


class PluginApproveIn(_View):
    """What the Chairman approves: the upload he saw (its fingerprint) and the skills he ticked."""

    fingerprint: str = Field(pattern=_FINGERPRINT)
    skills: tuple[SkillId, ...] = Field(default=(), max_length=100)


class PluginSignedApproveIn(PluginApproveIn):
    """The approval and Windows Hello's signed answer."""

    credential: dict[str, Any] | None = None


class PluginUploadIn(_View):
    """The zip, as base64 (checked and read by the policy layer)."""

    zip_base64: str = Field(min_length=1, max_length=MAX_BASE64)


def summary(row: CustomPluginRow) -> PluginSummary:
    """The list's view of one stored plugin (its review without the files' text)."""
    review = row.review
    servers: list[dict[str, Any]] = list(review.get("mcp_servers", []))
    return PluginSummary(
        name=row.name,
        description=str(review.get("description", "")),
        version=review.get("version"),
        layout=Layout(row.layout),
        fingerprint=row.fingerprint,
        size=row.size,
        status=row.status,
        added_at=row.added_at,
        files=len(review.get("files", [])),
        skills=len(review.get("skills", [])),
        mcp_web=sum(server.get("kind") == McpKind.WEB.value for server in servers),
        mcp_command=sum(server.get("kind") == McpKind.COMMAND.value for server in servers),
        hooks=bool(review.get("hooks")),
        scripts=int(review.get("scripts", 0)),
        approved_skills=() if row.approval is None else tuple(skill for skill, _ in row.approval.skills),
        approved_at=None if row.approval is None else row.approval.at,
    )


class CustomPlugins(Protocol):
    """What the routes need (:class:`DashboardCustomPlugins` in real use)."""

    async def plugins(self) -> list[CustomPluginRow]:
        """Every plugin uploaded and not removed."""
        ...

    async def review(self, name: str) -> PluginUpload | None:
        """One plugin's whole review."""
        ...

    async def upload(self, data: bytes) -> tuple[PluginVerdict, Refusal | None]:
        """Keep an uploaded zip for review."""
        ...

    async def remove(self, name: str) -> PluginVerdict:
        """Remove one plugin."""
        ...

    async def approve_options(self, name: str, fingerprint: str, skills: tuple[str, ...]) -> dict[str, Any]:
        """Options for Windows Hello to sign approving exactly these skills."""
        ...

    async def approve(
        self, name: str, fingerprint: str, skills: tuple[str, ...], credential: dict[str, Any] | None
    ) -> PluginVerdict:
        """Approve once this exact approval is signed."""
        ...

    async def switch_off(self, name: str) -> PluginVerdict:
        """Switch a plugin off at once."""
        ...


class DashboardCustomPlugins:
    """The Plugins tab's actions, as the signed-in Chairman on the dashboard."""

    def __init__(self, control: CustomPluginControl, clock: Callable[[], datetime]) -> None:
        self._control = control
        self._clock = clock

    async def plugins(self) -> list[CustomPluginRow]:
        """Every plugin uploaded and not removed."""
        return await self._control.plugins()

    async def review(self, name: str) -> PluginUpload | None:
        """One plugin's whole review."""
        return await self._control.review(name)

    async def upload(self, data: bytes) -> tuple[PluginVerdict, Refusal | None]:
        """Keep an uploaded zip for review."""
        return await self._control.upload(
            data, principal=acting(), channel=Channel.DASHBOARD, now=self._clock()
        )

    async def remove(self, name: str) -> PluginVerdict:
        """Remove one plugin."""
        return await self._control.remove(
            name, principal=acting(), channel=Channel.DASHBOARD, now=self._clock()
        )

    async def approve_options(self, name: str, fingerprint: str, skills: tuple[str, ...]) -> dict[str, Any]:
        """Options for Windows Hello to sign approving exactly these skills."""
        return dict(await self._control.approve_options(name, fingerprint, skills))

    async def approve(
        self, name: str, fingerprint: str, skills: tuple[str, ...], credential: dict[str, Any] | None
    ) -> PluginVerdict:
        """Approve once this exact approval is signed."""
        return await self._control.approve(
            name, fingerprint, skills, credential, principal=acting(), now=self._clock()
        )

    async def switch_off(self, name: str) -> PluginVerdict:
        """Switch a plugin off at once."""
        return await self._control.switch_off(
            name, principal=acting(), channel=Channel.DASHBOARD, now=self._clock()
        )


def _not_too_big(request: Request) -> None:
    """Refuse an upload whose request says it is too big, before reading it."""
    length = request.headers.get("content-length")
    if length is not None and (not length.isdigit() or int(length) > MAX_REQUEST_BYTES):
        raise HTTPException(status_code=413, detail="plugin.too_big")


def custom_plugin_routes(
    app: FastAPI, plugins: CustomPlugins | None, refuse_foreign: Callable[..., Any]
) -> None:
    """The Plugins tab's upload routes. Without ``plugins`` (no database) uploads can't be made here."""

    def ready() -> CustomPlugins:
        if plugins is None:
            raise HTTPException(status_code=503, detail="plugin.not_available")
        return plugins

    async def guarded[T](call: Callable[[], Awaitable[T]]) -> T:
        try:
            return await call()
        except StoreError as exc:
            say(get_logger("agentzaaheen.api"), "custom_plugin_store_failed", code=exc.code.value)
            raise HTTPException(status_code=503, detail="plugin.store_unavailable") from None
        except PasskeyError as exc:  # a code only (``plugin.*`` or ``passkey.*``)
            raise HTTPException(status_code=409, detail=exc.code) from None

    def refuse(verdict: PluginVerdict) -> None:
        if verdict is not PluginVerdict.DONE:
            raise HTTPException(status_code=_REFUSED_STATUS[verdict], detail=verdict.value)

    async def page() -> CustomPluginsPage:
        if plugins is None:
            return CustomPluginsPage(available=False)
        rows = await guarded(plugins.plugins)
        return CustomPluginsPage(available=True, plugins=tuple(summary(row) for row in rows))

    @app.get("/api/plugins/custom")
    async def list_plugins() -> CustomPluginsPage:
        return await page()

    @app.get("/api/plugins/custom/{name}")
    async def review(name: str = Path(pattern=_NAME, max_length=64)) -> PluginUpload:
        found = await guarded(lambda: ready().review(name))
        if found is None:
            raise HTTPException(status_code=404, detail=PluginVerdict.UNKNOWN_PLUGIN.value)
        return found

    @app.post("/api/plugins/custom", dependencies=[Depends(_not_too_big), Depends(refuse_foreign)])
    async def upload(body: PluginUploadIn) -> CustomPluginsPage:
        try:
            data = base64.b64decode(body.zip_base64, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(status_code=422, detail="plugin.not_base64") from None
        verdict, refusal = await guarded(lambda: ready().upload(data))
        if verdict is not PluginVerdict.DONE:
            detail: dict[str, str] | str = (
                verdict.value
                if refusal is None
                else {"code": verdict.value, "reason": refusal.code, "why": refusal.why[:MAX_WHY]}
            )
            raise HTTPException(status_code=_REFUSED_STATUS[verdict], detail=detail)
        return await page()

    @app.post("/api/plugins/custom/{name}/remove", dependencies=[Depends(refuse_foreign)])
    async def remove(name: str = Path(pattern=_NAME, max_length=64)) -> CustomPluginsPage:
        refuse(await guarded(lambda: ready().remove(name)))
        return await page()

    @app.post("/api/plugins/custom/{name}/approve/options", dependencies=[Depends(refuse_foreign)])
    async def approve_options(
        body: PluginApproveIn, name: str = Path(pattern=_NAME, max_length=64)
    ) -> StepUpOptions:
        options = await guarded(lambda: ready().approve_options(name, body.fingerprint, body.skills))
        return StepUpOptions(options=options)

    @app.post("/api/plugins/custom/{name}/approve", dependencies=[Depends(refuse_foreign)])
    async def approve(
        body: PluginSignedApproveIn, name: str = Path(pattern=_NAME, max_length=64)
    ) -> CustomPluginsPage:
        refuse(await guarded(lambda: ready().approve(name, body.fingerprint, body.skills, body.credential)))
        return await page()

    @app.post("/api/plugins/custom/{name}/off", dependencies=[Depends(refuse_foreign)])
    async def switch_off(name: str = Path(pattern=_NAME, max_length=64)) -> CustomPluginsPage:
        refuse(await guarded(lambda: ready().switch_off(name)))
        return await page()
