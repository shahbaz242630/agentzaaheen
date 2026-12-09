"""The "Your passkeys" page: the signed-in person's own passkeys (ADR-042 slice 3).

``GET /api/passkeys`` lists them (name, added, last used, whether each works
at this address) and says whether to nag a sole owner with only one passkey to
add a second. Every change acts for the person the session gate found
(:func:`~agentzaaheen.core.api.principal.acting`) and only on their own
passkeys; all are same-origin only:

- adding: ``/add/step-up-options`` (Windows Hello signs with an existing
  passkey), ``/add/options`` with that signed answer (answers
  ``passkeys.needs_passkey`` without one) gives the options to make the new
  passkey on this device, and ``/add`` keeps it under a name;
- renaming: ``/{ref}/rename``, no Windows Hello;
- removing: ``/{ref}/remove/options`` (only the person's *other* passkeys are
  offered), then ``/{ref}/remove`` with the signed answer (answers
  ``passkeys.needs_passkey`` without one; ``passkey.same_key`` or
  ``passkey.last_one`` when refused).

``ref`` is a passkey's public credential id (base64url), as the browser itself
names it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Annotated, Any, Protocol

from fastapi import Depends, FastAPI, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.agents import StepUpOptions
from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import PasskeyList, PasskeyVerdict, Principal
from agentzaaheen.core.store import MAX_PASSKEYS, StoreError

_REF = r"^[A-Za-z0-9_-]{1,1400}$"
_MAX_NAME = 200  # above the real limit (60): the policy layer gives the reason
Ref = Annotated[str, Path(pattern=_REF)]


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class PasskeyOut(_View):
    """One of the person's passkeys. ``here``: it was made for this address, so it works on this page.

    ``site``: the host name it was made at (``localhost``, or the site address's), the only one it works at.
    """

    ref: str = Field(pattern=_REF)
    name: str
    added_at: datetime
    last_used_at: datetime | None
    here: bool
    site: str = Field(max_length=253)


class PasskeysOut(_View):
    """The person's passkeys, oldest first. ``switches``: they can be changed here (there is a database)."""

    switches: bool
    passkeys: tuple[PasskeyOut, ...]
    add_a_second: bool  # a sole owner with only one passkey: losing that device would lock them out
    most: int


class NameIn(_View):
    """A passkey's name, as typed (checked by the policy layer)."""

    name: str = Field(max_length=_MAX_NAME)


class NewPasskeyIn(NameIn):
    """The new passkey made on this device (``credential.toJSON()``) and its name."""

    credential: dict[str, Any]


class SignedIn(_View):
    """Windows Hello's signed answer for a step-up, once the change has asked for one."""

    credential: dict[str, Any] | None = None


class PasskeyOptionsOut(_View):
    """WebAuthn options for making the new passkey (handed to ``navigator.credentials.create``)."""

    options: dict[str, Any]


class YourPasskeys(Protocol):
    """What the routes need (``policy.OwnPasskeys`` in real use)."""

    async def listed(self, by: Principal) -> PasskeyList:
        """``by``'s passkeys."""
        ...

    async def add_step_up_options(self, by: Principal) -> dict[str, Any]:
        """Options for the step-up that lets ``by`` add a passkey."""
        ...

    async def add_options(self, by: Principal, credential: dict[str, Any] | None) -> dict[str, Any]:
        """Options to make the new passkey, once the step-up checks out."""
        ...

    async def add(self, by: Principal, name: str, credential: dict[str, Any]) -> PasskeyVerdict:
        """Keep the new passkey."""
        ...

    async def rename(self, by: Principal, ref: str, name: str) -> PasskeyVerdict:
        """Rename one of ``by``'s passkeys."""
        ...

    async def remove_options(self, by: Principal, ref: str) -> dict[str, Any]:
        """Options for the step-up that removes one of ``by``'s passkeys."""
        ...

    async def remove(self, by: Principal, ref: str, credential: dict[str, Any] | None) -> PasskeyVerdict:
        """Remove one of ``by``'s passkeys, once a different one signed for it."""
        ...


def _out(found: PasskeyList) -> PasskeysOut:
    return PasskeysOut(
        switches=True,
        passkeys=tuple(
            PasskeyOut(
                ref=p.ref,
                name=p.name,
                added_at=p.added_at,
                last_used_at=p.last_used_at,
                here=p.here,
                site=p.site,
            )
            for p in found.passkeys
        ),
        add_a_second=found.add_a_second,
        most=found.most,
    )


def passkey_routes(app: FastAPI, own: YourPasskeys | None, refuse_foreign: Callable[..., Any]) -> None:
    """The routes for the signed-in person's own passkeys."""

    def ready() -> YourPasskeys:
        if own is None:
            raise HTTPException(status_code=503, detail="passkeys.read_only")
        return own

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="passkeys.store_unavailable") from None
        except PasskeyError as exc:
            raise HTTPException(status_code=409, detail=exc.code) from None

    async def changed(call: Awaitable[PasskeyVerdict]) -> PasskeysOut:
        verdict = await stored(call)
        if verdict is not PasskeyVerdict.DONE:
            raise HTTPException(status_code=409, detail=verdict.value)
        return _out(await stored(ready().listed(acting())))

    guarded = [Depends(refuse_foreign)]

    @app.get("/api/passkeys")
    async def listed() -> PasskeysOut:
        if own is None:
            return PasskeysOut(switches=False, passkeys=(), add_a_second=False, most=MAX_PASSKEYS)
        return _out(await stored(own.listed(acting())))

    @app.post("/api/passkeys/add/step-up-options", dependencies=guarded)
    async def add_step_up_options() -> StepUpOptions:
        return StepUpOptions(options=await stored(ready().add_step_up_options(acting())))

    @app.post("/api/passkeys/add/options", dependencies=guarded)
    async def add_options(signed: SignedIn) -> PasskeyOptionsOut:
        return PasskeyOptionsOut(options=await stored(ready().add_options(acting(), signed.credential)))

    @app.post("/api/passkeys/add", dependencies=guarded)
    async def add(given: NewPasskeyIn) -> PasskeysOut:
        return await changed(ready().add(acting(), given.name, given.credential))

    @app.post("/api/passkeys/{ref}/rename", dependencies=guarded)
    async def rename(ref: Ref, given: NameIn) -> PasskeysOut:
        return await changed(ready().rename(acting(), ref, given.name))

    @app.post("/api/passkeys/{ref}/remove/options", dependencies=guarded)
    async def remove_options(ref: Ref) -> StepUpOptions:
        return StepUpOptions(options=await stored(ready().remove_options(acting(), ref)))

    @app.post("/api/passkeys/{ref}/remove", dependencies=guarded)
    async def remove(ref: Ref, signed: SignedIn) -> PasskeysOut:
        return await changed(ready().remove(acting(), ref, signed.credential))
