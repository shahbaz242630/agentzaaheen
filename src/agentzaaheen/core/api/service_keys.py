"""The service keys on the Customize page (ADR-047 slice 5b-1): saved, removed and tested by the owner.

``GET /api/service-keys`` says, for each key (``exa``, ``tavily``,
``healthchecks``, ``traces``), whether one is saved, its last four characters
(to the owner only), when it was saved, whether a server credential was used at
start instead, whether it changed since this start (then it is used from the
next start) and whether it has a test. Saving (``POST /api/service-keys/{setting}``)
and removing (``POST /api/service-keys/{setting}/remove``) answer
``services.needs_passkey`` until the owner's own passkey signs exactly that
change (their ``/options`` routes); ``POST /api/service-keys/{setting}/test``
tries the saved key once where a free, harmless test exists. Every change is
same-origin only. It is the alert keys' routes (``core.api.alert_keys``) for
the service keys.

The body's ``value`` is a ``SecretStr`` with no limits of its own, on purpose:
a refused field would be echoed back in the error. The rules are the policy
layer's (``core.policy.service_keys``), which answers ``services.bad_key``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from fastapi import Depends, FastAPI, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, SecretStr

from agentzaaheen.core.api.agents import StepUpOptions
from agentzaaheen.core.api.principal import acting, current
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal, Role, ServiceKeysStatus, ServiceSetting, ServiceVerdict
from agentzaaheen.core.store import StoreError


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ServiceKeyIn(_View):
    """What the owner typed (checked by the policy layer, never echoed back)."""

    value: SecretStr

    def wanted(self) -> SecretStr:
        """The key as the policy layer takes it (spaces around it dropped)."""
        return SecretStr(self.value.get_secret_value().strip())


class SignedServiceKeyIn(ServiceKeyIn):
    """The key again, with the owner's signed answer once saving has asked for one."""

    credential: dict[str, Any] | None = None


class SignedRemoveIn(_View):
    """The owner's signed answer, once removing has asked for one."""

    credential: dict[str, Any] | None = None


class ServiceKeyOut(_View):
    """One key: never its value, only its last four characters at most (to the owner)."""

    setting: ServiceSetting
    saved: bool
    ends_with: str | None
    saved_at: AwareDatetime | None
    from_credential: bool
    changed: bool
    testable: bool


class ServiceKeysOut(_View):
    """``switches``: they can be changed here (a database); ``vault``: the vault's key was found."""

    switches: bool
    vault: bool
    settings: list[ServiceKeyOut]


class ServiceTestOut(_View):
    """How a test of the saved key ended (``services.test_passed`` or why not)."""

    passed: bool
    verdict: ServiceVerdict


class ServiceKeysApi(Protocol):
    """What the routes need (the dashboard's service keys, over ``ServiceKeysControl``)."""

    async def status(self) -> ServiceKeysStatus:
        """Whether the vault is ready, and each key."""
        ...

    async def options(
        self, setting: ServiceSetting, value: SecretStr | None, *, principal: Principal
    ) -> dict[str, Any]:
        """Options for the owner's passkey to sign saving ``value`` (``None``: removing)."""
        ...

    async def save(
        self,
        setting: ServiceSetting,
        value: SecretStr,
        credential: dict[str, Any] | None,
        *,
        principal: Principal,
    ) -> ServiceVerdict:
        """Seal the key once the owner signed it."""
        ...

    async def remove(
        self, setting: ServiceSetting, credential: dict[str, Any] | None, *, principal: Principal
    ) -> ServiceVerdict:
        """Remove the key once the owner signed it."""
        ...

    async def test(self, setting: ServiceSetting, *, principal: Principal) -> ServiceVerdict:
        """Try the saved key once."""
        ...


def service_key_routes(app: FastAPI, keys: ServiceKeysApi | None, refuse_foreign: Callable[..., Any]) -> None:
    """The service keys' routes; without ``keys`` (no database) the page shows them read-only and empty."""

    def ready() -> ServiceKeysApi:
        if keys is None:
            raise HTTPException(status_code=503, detail="services.read_only")
        return keys

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="services.store_unavailable") from None
        except PasskeyError as exc:
            raise HTTPException(status_code=409, detail=exc.code) from None

    @app.get("/api/service-keys")
    async def status() -> ServiceKeysOut:
        if keys is None:
            return ServiceKeysOut(switches=False, vault=False, settings=[])
        now = await stored(keys.status())
        # Only the owner (or a page with sign-in off) sees any of a saved key.
        asking = current()
        may_see_end = asking is None or asking.tenant_role == Role.OWNER
        shown = [
            ServiceKeyOut(
                setting=s.setting,
                saved=s.saved,
                ends_with=s.ends_with if may_see_end else None,
                saved_at=s.saved_at,
                from_credential=s.from_credential,
                changed=s.changed,
                testable=s.testable,
            )
            for s in now.settings
        ]
        return ServiceKeysOut(switches=True, vault=now.vault, settings=shown)

    @app.post("/api/service-keys/{setting}/options", dependencies=[Depends(refuse_foreign)])
    async def options(setting: ServiceSetting, given: ServiceKeyIn) -> StepUpOptions:
        asked = ready().options(setting, given.wanted(), principal=acting())
        return StepUpOptions(options=await stored(asked))

    @app.post("/api/service-keys/{setting}/remove/options", dependencies=[Depends(refuse_foreign)])
    async def remove_options(setting: ServiceSetting) -> StepUpOptions:
        return StepUpOptions(options=await stored(ready().options(setting, None, principal=acting())))

    @app.post("/api/service-keys/{setting}", dependencies=[Depends(refuse_foreign)])
    async def save(setting: ServiceSetting, given: SignedServiceKeyIn) -> ServiceKeysOut:
        verdict = await stored(ready().save(setting, given.wanted(), given.credential, principal=acting()))
        if verdict is not ServiceVerdict.SAVED:
            raise HTTPException(status_code=409, detail=verdict.value)
        return await status()

    @app.post("/api/service-keys/{setting}/remove", dependencies=[Depends(refuse_foreign)])
    async def remove(setting: ServiceSetting, given: SignedRemoveIn) -> ServiceKeysOut:
        verdict = await stored(ready().remove(setting, given.credential, principal=acting()))
        if verdict is not ServiceVerdict.REMOVED:
            raise HTTPException(status_code=409, detail=verdict.value)
        return await status()

    @app.post("/api/service-keys/{setting}/test", dependencies=[Depends(refuse_foreign)])
    async def test(setting: ServiceSetting) -> ServiceTestOut:
        verdict = await stored(ready().test(setting, principal=acting()))
        if verdict not in {ServiceVerdict.PASSED, ServiceVerdict.FAILED}:
            raise HTTPException(status_code=409, detail=verdict.value)
        return ServiceTestOut(passed=verdict is ServiceVerdict.PASSED, verdict=verdict)


__all__ = ["ServiceKeysApi", "ServiceKeysOut", "service_key_routes"]
