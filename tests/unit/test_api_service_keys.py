"""The service key routes (ADR-047 slice 5b-1): saved and removed with the passkey, tested, never sent back.

The rules are ``core.policy.service_keys``'s (on a real database: ``tests/integration/test_service_keys.py``);
here only what each route answers, and that a dashboard with no database shows them read-only and empty.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import (
    Principal,
    ServiceKeysStatus,
    ServiceKeyStatus,
    ServiceSetting,
    ServiceVerdict,
)
from agentzaaheen.core.policy.service_keys import TESTABLE, service_problem
from agentzaaheen.core.store import StoreError, StoreErrorCode
from tests.fixtures.principals import ADMIN, OWNER, as_owner

NOW = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1"}
KEY = "made-up-search-key-" + "x" * 12  # built here, never a real key
SIGNED = {"id": "good"}


class FakeServiceKeys:
    """Saves like the real one: a good key, signed; keeps the keys only to prove none is sent back."""

    def __init__(self, *, down: bool = False) -> None:
        self.values: dict[ServiceSetting, SecretStr] = {}
        self.down = down
        self.tested: list[ServiceSetting] = []

    async def status(self) -> ServiceKeysStatus:
        if self.down:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return ServiceKeysStatus(
            vault=True,
            settings=tuple(
                ServiceKeyStatus(
                    setting=s,
                    saved=s in self.values,
                    ends_with=self.values[s].get_secret_value()[-4:] if s in self.values else None,
                    saved_at=NOW if s in self.values else None,
                    from_credential=s is ServiceSetting.TAVILY,
                    changed=s in self.values,
                    testable=s in TESTABLE,
                )
                for s in ServiceSetting
            ),
        )

    async def options(
        self, setting: ServiceSetting, value: SecretStr | None, *, principal: Principal
    ) -> dict[str, Any]:
        if value is not None and (problem := service_problem(value)) is not None:
            raise PasskeyError(problem.value)
        return {"challenge": "remove" if value is None else setting.value, "by": str(principal.role)}

    async def save(
        self,
        setting: ServiceSetting,
        value: SecretStr,
        credential: dict[str, Any] | None,
        *,
        principal: Principal,
    ) -> ServiceVerdict:
        if (problem := service_problem(value)) is not None:
            return problem
        if credential is None:
            return ServiceVerdict.NEEDS_PASSKEY
        self.values[setting] = value
        return ServiceVerdict.SAVED

    async def remove(
        self, setting: ServiceSetting, credential: dict[str, Any] | None, *, principal: Principal
    ) -> ServiceVerdict:
        if credential is None:
            return ServiceVerdict.NEEDS_PASSKEY
        return ServiceVerdict.REMOVED if self.values.pop(setting, None) else ServiceVerdict.NOT_SET

    async def test(self, setting: ServiceSetting, *, principal: Principal) -> ServiceVerdict:
        self.tested.append(setting)
        if setting not in TESTABLE:
            return ServiceVerdict.NO_TEST
        if setting not in self.values:
            return ServiceVerdict.NOT_SET
        return (
            ServiceVerdict.PASSED if self.values[setting].get_secret_value() == KEY else ServiceVerdict.FAILED
        )


def client_for(keys: FakeServiceKeys | None) -> TestClient:
    return TestClient(
        create_app(SamplePortfolio(NOW), owner=as_owner, service_keys=keys), base_url="http://127.0.0.1"
    )


def post(c: TestClient, path: str, body: object) -> httpx.Response:
    response: httpx.Response = c.post(path, json=body, headers=OURS)
    return response


def test_without_a_database_the_service_keys_are_read_only_and_empty() -> None:
    c = client_for(None)
    assert c.get("/api/service-keys").json() == {"switches": False, "vault": False, "settings": []}
    for path, body in (
        ("/api/service-keys/exa", {"value": KEY}),
        ("/api/service-keys/exa/options", {"value": KEY}),
        ("/api/service-keys/exa/remove", {}),
        ("/api/service-keys/exa/remove/options", {}),
        ("/api/service-keys/healthchecks/test", {}),
    ):
        refused = post(c, path, body)
        assert (refused.status_code, refused.json()["detail"]) == (503, "services.read_only")


def test_saving_asks_the_passkey_then_shows_only_the_last_four_characters() -> None:
    fake = FakeServiceKeys()
    c = client_for(fake)
    unsigned = post(c, "/api/service-keys/exa", {"value": f"  {KEY} "})
    assert (unsigned.status_code, unsigned.json()["detail"]) == (409, "services.needs_passkey")
    asked = post(c, "/api/service-keys/exa/options", {"value": KEY})
    assert asked.json() == {"options": {"challenge": "exa", "by": "owner"}}
    done = post(c, "/api/service-keys/exa", {"value": f"  {KEY} ", "credential": SIGNED})
    assert done.status_code == 200
    shown = {s["setting"]: s for s in done.json()["settings"]}
    assert (shown["exa"]["saved"], shown["exa"]["ends_with"], shown["exa"]["changed"]) == (
        True,
        KEY[-4:],
        True,
    )
    assert fake.values[ServiceSetting.EXA].get_secret_value() == KEY  # spaces around it dropped
    assert KEY not in done.text
    assert shown["tavily"]["from_credential"] is True
    assert [s for s, row in shown.items() if row["testable"]] == ["healthchecks"]


def test_a_bad_key_is_refused_by_its_code_and_never_echoed() -> None:
    c = client_for(FakeServiceKeys())
    for path in ("/api/service-keys/tavily/options", "/api/service-keys/tavily"):
        refused = post(c, path, {"value": "short key"})
        assert (refused.status_code, refused.json()["detail"]) == (409, "services.bad_key")
        assert "short key" not in refused.text
    unknown = post(c, "/api/service-keys/bing", {"value": KEY})
    assert unknown.status_code == 422
    assert KEY not in unknown.text


def test_removing_asks_the_passkey_and_says_when_nothing_was_saved() -> None:
    fake = FakeServiceKeys()
    c = client_for(fake)
    post(c, "/api/service-keys/traces", {"value": KEY, "credential": SIGNED})
    assert post(c, "/api/service-keys/traces/remove/options", {}).json() == {
        "options": {"challenge": "remove", "by": "owner"}
    }
    unsigned = post(c, "/api/service-keys/traces/remove", {})
    assert (unsigned.status_code, unsigned.json()["detail"]) == (409, "services.needs_passkey")
    done = post(c, "/api/service-keys/traces/remove", {"credential": SIGNED})
    assert done.status_code == 200
    assert not any(s["saved"] for s in done.json()["settings"])
    again = post(c, "/api/service-keys/traces/remove", {"credential": SIGNED})
    assert (again.status_code, again.json()["detail"]) == (409, "services.not_set")


def test_a_test_answers_passed_or_failed_and_any_other_end_as_its_code() -> None:
    fake = FakeServiceKeys()
    c = client_for(fake)
    missing = post(c, "/api/service-keys/healthchecks/test", {})
    assert (missing.status_code, missing.json()["detail"]) == (409, "services.not_set")
    none = post(c, "/api/service-keys/exa/test", {})
    assert (none.status_code, none.json()["detail"]) == (409, "services.no_test")
    post(c, "/api/service-keys/healthchecks", {"value": KEY, "credential": SIGNED})
    assert post(c, "/api/service-keys/healthchecks/test", {}).json() == {
        "passed": True,
        "verdict": "services.test_passed",
    }
    post(c, "/api/service-keys/healthchecks", {"value": "other-" + KEY, "credential": SIGNED})
    assert post(c, "/api/service-keys/healthchecks/test", {}).json() == {
        "passed": False,
        "verdict": "services.test_failed",
    }


def test_a_database_that_does_not_answer_is_a_503() -> None:
    c = client_for(FakeServiceKeys(down=True))
    down = c.get("/api/service-keys")
    assert (down.status_code, down.json()["detail"]) == (503, "services.store_unavailable")


def test_only_the_owner_sees_the_last_characters_of_a_saved_key(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeServiceKeys()
    c = client_for(fake)
    assert post(c, "/api/service-keys/exa", {"value": KEY, "credential": SIGNED}).status_code == 200
    monkeypatch.setattr("agentzaaheen.core.api.service_keys.current", lambda: ADMIN)
    (exa,) = [s for s in c.get("/api/service-keys").json()["settings"] if s["setting"] == "exa"]
    assert (exa["saved"], exa["ends_with"]) == (True, None)
    monkeypatch.setattr("agentzaaheen.core.api.service_keys.current", lambda: OWNER)
    (mine,) = [s for s in c.get("/api/service-keys").json()["settings"] if s["setting"] == "exa"]
    assert mine["ends_with"] == KEY[-4:]
