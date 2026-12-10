"""The alert keys on the Customize page (ADR-047 slice 2): saved, removed and tested by the owner.

``GET /api/alert-keys`` says, for each setting (``ntfy``, ``healthchecks``,
``checker``), whether a value is saved, its last four characters at most, when
it was saved, whether a server credential was used at start instead, and
whether it changed since this start (then it is used from the next start).
Saving (``POST /api/alert-keys/{setting}``) and removing
(``POST /api/alert-keys/{setting}/remove``) answer ``alerts.needs_passkey``
until the owner's own passkey signs exactly that change (their ``/options``
routes); ``POST /api/alert-keys/{setting}/test`` tries the saved value once.
Every change is same-origin only.

The body's ``value`` is a ``SecretStr`` with generous limits, on purpose: a
refused field would be echoed back in the error. The rules are the policy
layer's (``core.policy.alert_keys``), which answers one ``alerts.bad_*`` code.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from fastapi import Depends, FastAPI, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr

from agentzaaheen.core.api.agents import StepUpOptions
from agentzaaheen.core.api.principal import acting, current
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import AlertKeysStatus, AlertSetting, AlertValue, AlertVerdict, Principal, Role
from agentzaaheen.core.store import StoreError

_MAX_ID = 200  # far above the checker id's own length: the policy layer gives the real reason


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AlertValueIn(_View):
    """What the owner typed (checked by the policy layer, never echoed back)."""

    value: SecretStr
    checker_db: str | None = Field(default=None, max_length=_MAX_ID)

    def wanted(self) -> AlertValue:
        """The value as the policy layer takes it (spaces around it dropped)."""
        cleaned = self.checker_db.strip() if self.checker_db is not None else None
        return AlertValue(SecretStr(self.value.get_secret_value().strip()), cleaned)


class SignedAlertValueIn(AlertValueIn):
    """The value again, with the owner's signed answer once saving has asked for one."""

    credential: dict[str, Any] | None = None


class SignedRemoveIn(_View):
    """The owner's signed answer, once removing has asked for one."""

    credential: dict[str, Any] | None = None


class AlertKeyOut(_View):
    """One setting: never its value, only its last four characters at most."""

    setting: AlertSetting
    saved: bool
    ends_with: str | None
    saved_at: AwareDatetime | None
    from_credential: bool
    changed: bool


class AlertKeysOut(_View):
    """``switches``: they can be changed here (a database); ``vault``: the vault's key was found."""

    switches: bool
    vault: bool
    settings: list[AlertKeyOut]


class AlertTestOut(_View):
    """How a test of the saved value ended (``alerts.test_passed`` or why not)."""

    passed: bool
    verdict: AlertVerdict


class AlertKeysApi(Protocol):
    """What the routes need (the dashboard's alert keys, over ``AlertKeysControl``)."""

    async def status(self) -> AlertKeysStatus:
        """Whether the vault is ready, and each setting."""
        ...

    async def options(
        self, setting: AlertSetting, value: AlertValue | None, *, principal: Principal
    ) -> dict[str, Any]:
        """Options for the owner's passkey to sign saving ``value`` (``None``: removing)."""
        ...

    async def save(
        self,
        setting: AlertSetting,
        value: AlertValue,
        credential: dict[str, Any] | None,
        *,
        principal: Principal,
    ) -> AlertVerdict:
        """Seal the value once the owner signed it."""
        ...

    async def remove(
        self, setting: AlertSetting, credential: dict[str, Any] | None, *, principal: Principal
    ) -> AlertVerdict:
        """Remove the value once the owner signed it."""
        ...

    async def test(self, setting: AlertSetting, *, principal: Principal) -> AlertVerdict:
        """Try the saved value once."""
        ...


def alert_key_routes(app: FastAPI, keys: AlertKeysApi | None, refuse_foreign: Callable[..., Any]) -> None:
    """The alert keys' routes; without ``keys`` (no database) the page shows them read-only and empty."""

    def ready() -> AlertKeysApi:
        if keys is None:
            raise HTTPException(status_code=503, detail="alerts.read_only")
        return keys

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="alerts.store_unavailable") from None
        except PasskeyError as exc:
            raise HTTPException(status_code=409, detail=exc.code) from None

    @app.get("/api/alert-keys")
    async def status() -> AlertKeysOut:
        if keys is None:
            return AlertKeysOut(switches=False, vault=False, settings=[])
        now = await stored(keys.status())
        # The ntfy topic is itself the secret: only the owner (or a page with sign-in off) sees any of it.
        asking = current()
        may_see_end = asking is None or asking.tenant_role == Role.OWNER
        shown = [
            AlertKeyOut(
                setting=s.setting,
                saved=s.saved,
                ends_with=s.ends_with if may_see_end else None,
                saved_at=s.saved_at,
                from_credential=s.from_credential,
                changed=s.changed,
            )
            for s in now.settings
        ]
        return AlertKeysOut(switches=True, vault=now.vault, settings=shown)

    @app.post("/api/alert-keys/{setting}/options", dependencies=[Depends(refuse_foreign)])
    async def options(setting: AlertSetting, given: AlertValueIn) -> StepUpOptions:
        asked = ready().options(setting, given.wanted(), principal=acting())
        return StepUpOptions(options=await stored(asked))

    @app.post("/api/alert-keys/{setting}/remove/options", dependencies=[Depends(refuse_foreign)])
    async def remove_options(setting: AlertSetting) -> StepUpOptions:
        return StepUpOptions(options=await stored(ready().options(setting, None, principal=acting())))

    @app.post("/api/alert-keys/{setting}", dependencies=[Depends(refuse_foreign)])
    async def save(setting: AlertSetting, given: SignedAlertValueIn) -> AlertKeysOut:
        verdict = await stored(ready().save(setting, given.wanted(), given.credential, principal=acting()))
        if verdict is not AlertVerdict.SAVED:
            raise HTTPException(status_code=409, detail=verdict.value)
        return await status()

    @app.post("/api/alert-keys/{setting}/remove", dependencies=[Depends(refuse_foreign)])
    async def remove(setting: AlertSetting, given: SignedRemoveIn) -> AlertKeysOut:
        verdict = await stored(ready().remove(setting, given.credential, principal=acting()))
        if verdict is not AlertVerdict.REMOVED:
            raise HTTPException(status_code=409, detail=verdict.value)
        return await status()

    @app.post("/api/alert-keys/{setting}/test", dependencies=[Depends(refuse_foreign)])
    async def test(setting: AlertSetting) -> AlertTestOut:
        verdict = await stored(ready().test(setting, principal=acting()))
        if verdict not in {AlertVerdict.PASSED, AlertVerdict.FAILED}:
            raise HTTPException(status_code=409, detail=verdict.value)
        return AlertTestOut(passed=verdict is AlertVerdict.PASSED, verdict=verdict)


__all__ = ["AlertKeysApi", "AlertKeysOut", "alert_key_routes"]
