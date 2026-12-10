"""Standby start on the page (ADR-047 slice 1): whether this copy is in standby, and going live.

``GET /api/standby`` says whether this copy is in standby (it reads no mailbox,
sends nothing and runs no timed job) and whether the person looking may take it
out (the owner). ``POST /api/standby/options`` gives passkey options that sign
exactly "go live"; ``POST /api/standby/live`` answers ``standby.needs_passkey``
until it carries that signed answer, then makes this copy live with no restart.
Both changes are same-origin only. The rules are the policy layer's
(``core.policy.standby``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict

from agentzaaheen.core.api.agents import StepUpOptions
from agentzaaheen.core.api.principal import acting, current
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal, StandbyVerdict
from agentzaaheen.core.store import StoreError


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class StandbyOut(_View):
    """Whether this copy is in standby, and whether the person looking may take it out of standby."""

    standby: bool
    may_go_live: bool


class SignedLiveIn(_View):
    """The owner's signed answer, once going live has asked for one."""

    credential: dict[str, Any] | None = None


@dataclass(frozen=True)
class StandbyStatus:
    """This copy's standby as the page shows it."""

    standby: bool
    may_go_live: bool


class StandbyApi(Protocol):
    """What the routes need (the dashboard's standby, over ``StandbyControl``)."""

    async def status(self, principal: Principal | None) -> StandbyStatus:
        """Whether this copy is in standby; whether ``principal`` (``None``: not known yet) may go live."""
        ...

    async def options(self, *, principal: Principal) -> dict[str, Any]:
        """Options for the owner's passkey to sign going live."""
        ...

    async def go_live(self, credential: dict[str, Any] | None, *, principal: Principal) -> StandbyVerdict:
        """Take this copy out of standby once the owner signed it."""
        ...


def standby_routes(app: FastAPI, standby: StandbyApi | None, refuse_foreign: Callable[..., Any]) -> None:
    """The standby routes; without ``standby`` this copy is never in standby and cannot be put there."""

    def ready() -> StandbyApi:
        if standby is None:
            raise HTTPException(status_code=409, detail=StandbyVerdict.ALREADY_LIVE.value)
        return standby

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="standby.store_unavailable") from None
        except PasskeyError as exc:
            raise HTTPException(status_code=409, detail=exc.code) from None

    @app.get("/api/standby")
    async def read() -> StandbyOut:
        if standby is None:
            return StandbyOut(standby=False, may_go_live=False)
        # A read may not know who is looking (no sign-in asked here): going live checks the person again.
        now = await stored(standby.status(current()))
        return StandbyOut(standby=now.standby, may_go_live=now.may_go_live)

    @app.post("/api/standby/options", dependencies=[Depends(refuse_foreign)])
    async def options() -> StepUpOptions:
        return StepUpOptions(options=await stored(ready().options(principal=acting())))

    @app.post("/api/standby/live", dependencies=[Depends(refuse_foreign)])
    async def go_live(given: SignedLiveIn) -> StandbyOut:
        verdict = await stored(ready().go_live(given.credential, principal=acting()))
        if verdict is not StandbyVerdict.LIVE:
            raise HTTPException(status_code=409, detail=verdict.value)
        return await read()


__all__ = ["SignedLiveIn", "StandbyApi", "StandbyOut", "StandbyStatus", "standby_routes"]
