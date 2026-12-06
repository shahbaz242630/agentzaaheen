"""The Customize page's MCP tab: custom MCP servers added, tested, removed (ADR-041 slice 1).

``GET /api/mcp`` lists the servers added and what each one's last test found.
``POST /api/mcp`` adds one (a name and an https address) as a request: it is
not called and cannot be used. ``POST /api/mcp/{name}/test`` connects, lists
its tools and disconnects (8 s at most, none of our keys or text sent).
``POST /api/mcp/{name}/remove`` removes it and deletes its key.
Slice 2: ``POST /api/mcp/{name}/key/options`` then ``/key`` save its key,
signed with Windows Hello (only that server ever gets it, when tested);
``/approve/options`` then ``/approve`` approve the exact tool list shown, with
the tools ticked "only reads", signed with Windows Hello; ``/off`` switches it
off at once. All as the signed-in Chairman. An approval gives the server to no
agent yet (slice 3). The key is a ``SecretStr`` with no limits of its own, so
a refused field is never echoed back.

Tool names and descriptions are the server's own words: the page shows them
as plain text, marked as not checked.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Path
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr

from agentzaaheen.core.api.agents import StepUpOptions
from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Channel, CustomMcpControl, McpVerdict
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import CustomMcpRow, StoreError

_NAME = r"^[a-z][a-z0-9_-]{0,31}$"
_REFUSED_STATUS = {
    McpVerdict.NOT_ALLOWED: 403,
    McpVerdict.BAD_NAME: 422,
    McpVerdict.RESERVED_NAME: 422,
    McpVerdict.BAD_ADDRESS: 422,
    McpVerdict.NAME_TAKEN: 409,
    McpVerdict.UNKNOWN_SERVER: 404,
    McpVerdict.NEEDS_PASSKEY: 409,
    McpVerdict.PASSKEY_FAILED: 409,
    McpVerdict.NO_VAULT: 409,
    McpVerdict.BAD_KEY: 422,
    McpVerdict.NOT_LISTED: 409,
    McpVerdict.LIST_CHANGED: 409,
    McpVerdict.UNKNOWN_TOOL: 422,
    McpVerdict.ALREADY_APPROVED: 409,
    McpVerdict.NOT_ON: 409,
}
_FINGERPRINT = r"^[0-9a-f]{64}$"


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class McpToolView(_View):
    """One tool, in the server's own words (untrusted)."""

    name: str
    description: str


class McpTestView(_View):
    """The last test: when, what came of it (``mcp.listed`` or why not), and the tools it listed."""

    at: AwareDatetime
    outcome: str
    server_name: str | None = None
    tools: tuple[McpToolView, ...] | None = None
    skipped: int | None = None
    fingerprint: str | None = None


class McpApprovalView(_View):
    """The Chairman's approval: when, the list approved, and the tools ticked "only reads" (the rest act)."""

    at: AwareDatetime
    fingerprint: str
    read_only: tuple[str, ...]


class McpServerView(_View):
    """One custom server: ``requested``, ``approved``, or ``changed`` (off: its tools changed)."""

    name: str
    url: str
    status: str
    added_at: AwareDatetime
    test: McpTestView | None = None
    approval: McpApprovalView | None = None
    key_saved_at: AwareDatetime | None = None


class McpPage(_View):
    """The MCP tab. ``available``: servers can be added here (a database is connected)."""

    available: bool
    servers: tuple[McpServerView, ...] = ()


class McpAdd(_View):
    """What the page sends to add a server."""

    name: str = Field(max_length=64)
    url: str = Field(max_length=512)


class McpKeyIn(_View):
    """A server's key, pasted once (checked by the policy layer, never echoed)."""

    key: SecretStr


class McpSignedKeyIn(McpKeyIn):
    """The key and Windows Hello's signed answer, once the save asked for one."""

    credential: dict[str, Any] | None = None


class McpApproveIn(_View):
    """What the Chairman approves: the tool list he saw (its fingerprint) and the tools that only read."""

    fingerprint: str = Field(pattern=_FINGERPRINT)
    read_only: tuple[str, ...] = Field(default=(), max_length=500)


class McpSignedApproveIn(McpApproveIn):
    """The approval and Windows Hello's signed answer."""

    credential: dict[str, Any] | None = None


def server_view(row: CustomMcpRow, key_saved_at: datetime | None = None) -> McpServerView:
    """The page's view of one stored server."""
    test = None
    if row.test is not None:
        tools = row.test.tools
        test = McpTestView(
            at=row.test.at,
            outcome=row.test.outcome,
            server_name=row.test.server_name,
            tools=None
            if tools is None
            else tuple(McpToolView(name=t.name, description=t.description) for t in tools),
            skipped=row.test.skipped,
            fingerprint=row.test.fingerprint,
        )
    approval = None
    if row.approval is not None:
        approval = McpApprovalView(
            at=row.approval.at, fingerprint=row.approval.fingerprint, read_only=row.approval.read_only
        )
    return McpServerView(
        name=row.name,
        url=row.url,
        status=row.status,
        added_at=row.added_at,
        test=test,
        approval=approval,
        key_saved_at=key_saved_at,
    )


class CustomMcp(Protocol):
    """What the MCP routes need (:class:`DashboardCustomMcp` in real use)."""

    async def servers(self) -> list[CustomMcpRow]:
        """Every server added and not removed."""
        ...

    async def keys_saved(self) -> dict[UUID, datetime]:
        """When each server's key was saved, by server id."""
        ...

    async def add(self, name: str, url: str) -> tuple[McpVerdict, str | None]:
        """Add a server as a request."""
        ...

    async def key_options(self, name: str, key: SecretStr) -> dict[str, Any]:
        """Options for Windows Hello to sign saving exactly ``key``."""
        ...

    async def save_key(self, name: str, key: SecretStr, credential: dict[str, Any] | None) -> McpVerdict:
        """Seal the key once this exact save is signed."""
        ...

    async def approve_options(
        self, name: str, fingerprint: str, read_only: tuple[str, ...]
    ) -> dict[str, Any]:
        """Options for Windows Hello to sign approving exactly this list with these ticks."""
        ...

    async def approve(
        self, name: str, fingerprint: str, read_only: tuple[str, ...], credential: dict[str, Any] | None
    ) -> McpVerdict:
        """Approve once this exact approval is signed."""
        ...

    async def switch_off(self, name: str) -> McpVerdict:
        """Switch a server off at once."""
        ...

    async def test(self, name: str) -> McpVerdict:
        """List one server's tools and keep what was found."""
        ...

    async def remove(self, name: str) -> McpVerdict:
        """Remove one server."""
        ...


class DashboardCustomMcp:
    """The MCP tab's actions, by the person the request acts for (ADR-042)."""

    def __init__(self, control: CustomMcpControl, clock: Callable[[], datetime]) -> None:
        self._control = control
        self._clock = clock

    async def servers(self) -> list[CustomMcpRow]:
        """Every server added and not removed."""
        return await self._control.servers()

    async def keys_saved(self) -> dict[UUID, datetime]:
        """When each server's key was saved, by server id."""
        return await self._control.keys_saved()

    async def key_options(self, name: str, key: SecretStr) -> dict[str, Any]:
        """Options for Windows Hello to sign saving exactly ``key``."""
        return dict(await self._control.key_options(name, key))

    async def save_key(self, name: str, key: SecretStr, credential: dict[str, Any] | None) -> McpVerdict:
        """Seal the key once this exact save is signed."""
        return await self._control.save_key(name, key, credential, principal=acting(), now=self._clock())

    async def approve_options(
        self, name: str, fingerprint: str, read_only: tuple[str, ...]
    ) -> dict[str, Any]:
        """Options for Windows Hello to sign approving exactly this list with these ticks."""
        return dict(await self._control.approve_options(name, fingerprint, read_only))

    async def approve(
        self, name: str, fingerprint: str, read_only: tuple[str, ...], credential: dict[str, Any] | None
    ) -> McpVerdict:
        """Approve once this exact approval is signed."""
        return await self._control.approve(
            name, fingerprint, read_only, credential, principal=acting(), now=self._clock()
        )

    async def switch_off(self, name: str) -> McpVerdict:
        """Switch a server off at once."""
        return await self._control.switch_off(
            name, principal=acting(), channel=Channel.DASHBOARD, now=self._clock()
        )

    async def add(self, name: str, url: str) -> tuple[McpVerdict, str | None]:
        """Add a server as a request."""
        return await self._control.add(
            name, url, principal=acting(), channel=Channel.DASHBOARD, now=self._clock()
        )

    async def test(self, name: str) -> McpVerdict:
        """List one server's tools and keep what was found."""
        return await self._control.test(
            name, principal=acting(), channel=Channel.DASHBOARD, now=self._clock()
        )

    async def remove(self, name: str) -> McpVerdict:
        """Remove one server."""
        return await self._control.remove(
            name, principal=acting(), channel=Channel.DASHBOARD, now=self._clock()
        )


def custom_mcp_routes(app: FastAPI, mcp: CustomMcp | None, refuse_foreign: Callable[..., Any]) -> None:
    """The MCP tab's routes. Without ``mcp`` (no database) the tab says servers can't be added here."""

    def ready() -> CustomMcp:
        if mcp is None:
            raise HTTPException(status_code=503, detail="mcp.not_available")
        return mcp

    async def page() -> McpPage:
        if mcp is None:
            return McpPage(available=False)
        try:
            rows, keys = await mcp.servers(), await mcp.keys_saved()
            return McpPage(available=True, servers=tuple(server_view(row, keys.get(row.id)) for row in rows))
        except StoreError as exc:
            say(get_logger("agentzaaheen.api"), "custom_mcp_store_failed", code=exc.code.value)
            raise HTTPException(status_code=503, detail="mcp.store_unavailable") from None

    def refuse(verdict: McpVerdict, why: str | None = None) -> None:
        if verdict is not McpVerdict.DONE:
            detail: dict[str, str | None] | str = (
                verdict.value if why is None else {"code": verdict.value, "why": why}
            )
            raise HTTPException(status_code=_REFUSED_STATUS[verdict], detail=detail)

    async def guarded[T](call: Callable[[], Awaitable[T]]) -> T:
        try:
            return await call()
        except StoreError as exc:
            say(get_logger("agentzaaheen.api"), "custom_mcp_store_failed", code=exc.code.value)
            raise HTTPException(status_code=503, detail="mcp.store_unavailable") from None
        except PasskeyError as exc:  # a code only (``mcp.*`` or ``passkey.*``)
            raise HTTPException(status_code=409, detail=exc.code) from None

    @app.get("/api/mcp")
    async def get_mcp() -> McpPage:
        return await page()

    @app.post("/api/mcp", dependencies=[Depends(refuse_foreign)])
    async def add_mcp(body: McpAdd) -> McpPage:
        verdict, why = await guarded(lambda: ready().add(body.name, body.url))
        refuse(verdict, why)
        return await page()

    @app.post("/api/mcp/{name}/test", dependencies=[Depends(refuse_foreign)])
    async def test_mcp(name: str = Path(pattern=_NAME)) -> McpPage:
        refuse(await guarded(lambda: ready().test(name)))
        return await page()

    @app.post("/api/mcp/{name}/key/options", dependencies=[Depends(refuse_foreign)])
    async def key_options(body: McpKeyIn, name: str = Path(pattern=_NAME)) -> StepUpOptions:
        return StepUpOptions(options=await guarded(lambda: ready().key_options(name, body.key)))

    @app.post("/api/mcp/{name}/key", dependencies=[Depends(refuse_foreign)])
    async def save_key(body: McpSignedKeyIn, name: str = Path(pattern=_NAME)) -> McpPage:
        refuse(await guarded(lambda: ready().save_key(name, body.key, body.credential)))
        return await page()

    @app.post("/api/mcp/{name}/approve/options", dependencies=[Depends(refuse_foreign)])
    async def approve_options(body: McpApproveIn, name: str = Path(pattern=_NAME)) -> StepUpOptions:
        options = await guarded(lambda: ready().approve_options(name, body.fingerprint, body.read_only))
        return StepUpOptions(options=options)

    @app.post("/api/mcp/{name}/approve", dependencies=[Depends(refuse_foreign)])
    async def approve(body: McpSignedApproveIn, name: str = Path(pattern=_NAME)) -> McpPage:
        refuse(
            await guarded(lambda: ready().approve(name, body.fingerprint, body.read_only, body.credential))
        )
        return await page()

    @app.post("/api/mcp/{name}/off", dependencies=[Depends(refuse_foreign)])
    async def switch_off(name: str = Path(pattern=_NAME)) -> McpPage:
        refuse(await guarded(lambda: ready().switch_off(name)))
        return await page()

    @app.post("/api/mcp/{name}/remove", dependencies=[Depends(refuse_foreign)])
    async def remove_mcp(name: str = Path(pattern=_NAME)) -> McpPage:
        refuse(await guarded(lambda: ready().remove(name)))
        return await page()
