"""The alert key routes (ADR-047 slice 2): save and remove with the owner's passkey, test, no value sent back.

The rules are ``core.policy.alert_keys``'s (on a real database in ``tests/integration/test_alert_keys.py``);
here only what each route answers, and that a dashboard with no database shows them read-only and empty.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import (
    AlertKeysStatus,
    AlertKeyStatus,
    AlertSetting,
    AlertValue,
    AlertVerdict,
    Principal,
)
from agentzaaheen.core.policy.alert_keys import alert_problem
from agentzaaheen.core.store import StoreError, StoreErrorCode
from tests.fixtures.principals import ADMIN, OWNER, as_owner

NOW = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
OURS = {REQUEST_HEADER: "1"}
TOPIC = "made-up-topic-" + "x" * 10  # built here, never a real topic
SIGNED = {"id": "good"}


class FakeAlertKeys:
    """Saves like the real one: a good value, signed; keeps the values only to prove none is sent back."""

    def __init__(self, *, down: bool = False) -> None:
        self.values: dict[AlertSetting, AlertValue] = {}
        self.down = down
        self.tested: list[AlertSetting] = []

    async def status(self) -> AlertKeysStatus:
        if self.down:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return AlertKeysStatus(
            vault=True,
            settings=tuple(
                AlertKeyStatus(
                    setting=s,
                    saved=s in self.values,
                    ends_with=self.values[s].secret.get_secret_value()[-4:] if s in self.values else None,
                    saved_at=NOW if s in self.values else None,
                    from_credential=s is AlertSetting.HEALTHCHECKS,
                    changed=s in self.values,
                )
                for s in AlertSetting
            ),
        )

    async def options(
        self, setting: AlertSetting, value: AlertValue | None, *, principal: Principal
    ) -> dict[str, Any]:
        if value is not None and (problem := alert_problem(setting, value)) is not None:
            raise PasskeyError(problem.value)
        return {"challenge": "remove" if value is None else setting.value, "by": str(principal.role)}

    async def save(
        self,
        setting: AlertSetting,
        value: AlertValue,
        credential: dict[str, Any] | None,
        *,
        principal: Principal,
    ) -> AlertVerdict:
        if (problem := alert_problem(setting, value)) is not None:
            return problem
        if credential is None:
            return AlertVerdict.NEEDS_PASSKEY
        self.values[setting] = value
        return AlertVerdict.SAVED

    async def remove(
        self, setting: AlertSetting, credential: dict[str, Any] | None, *, principal: Principal
    ) -> AlertVerdict:
        if credential is None:
            return AlertVerdict.NEEDS_PASSKEY
        return AlertVerdict.REMOVED if self.values.pop(setting, None) else AlertVerdict.NOT_SET

    async def test(self, setting: AlertSetting, *, principal: Principal) -> AlertVerdict:
        self.tested.append(setting)
        if setting not in self.values:
            return AlertVerdict.NOT_SET
        return AlertVerdict.PASSED if setting is AlertSetting.NTFY else AlertVerdict.FAILED


def client_for(keys: FakeAlertKeys | None) -> TestClient:
    return TestClient(
        create_app(SamplePortfolio(NOW), owner=as_owner, alert_keys=keys), base_url="http://127.0.0.1"
    )


def post(c: TestClient, path: str, body: object) -> httpx.Response:
    response: httpx.Response = c.post(path, json=body, headers=OURS)
    return response


def test_without_a_database_the_alert_keys_are_read_only_and_empty() -> None:
    c = client_for(None)
    assert c.get("/api/alert-keys").json() == {"switches": False, "vault": False, "settings": []}
    for path, body in (
        ("/api/alert-keys/ntfy", {"value": TOPIC}),
        ("/api/alert-keys/ntfy/options", {"value": TOPIC}),
        ("/api/alert-keys/ntfy/remove", {}),
        ("/api/alert-keys/ntfy/remove/options", {}),
        ("/api/alert-keys/ntfy/test", {}),
    ):
        refused = post(c, path, body)
        assert (refused.status_code, refused.json()["detail"]) == (503, "alerts.read_only")


def test_saving_asks_the_passkey_then_shows_only_the_last_four_characters() -> None:
    fake = FakeAlertKeys()
    c = client_for(fake)
    unsigned = post(c, "/api/alert-keys/ntfy", {"value": f"  {TOPIC} "})
    assert (unsigned.status_code, unsigned.json()["detail"]) == (409, "alerts.needs_passkey")
    asked = post(c, "/api/alert-keys/ntfy/options", {"value": TOPIC})
    assert asked.json() == {"options": {"challenge": "ntfy", "by": "owner"}}
    done = post(c, "/api/alert-keys/ntfy", {"value": f"  {TOPIC} ", "credential": SIGNED})
    assert done.status_code == 200
    (ntfy,) = [s for s in done.json()["settings"] if s["setting"] == "ntfy"]
    assert (ntfy["saved"], ntfy["ends_with"], ntfy["changed"]) == (True, TOPIC[-4:], True)
    assert fake.values[AlertSetting.NTFY].secret.get_secret_value() == TOPIC  # spaces around it dropped
    assert TOPIC not in done.text
    (pinged,) = [s for s in done.json()["settings"] if s["setting"] == "healthchecks"]
    assert pinged["from_credential"] is True


def test_a_bad_value_is_refused_by_its_code_and_never_echoed() -> None:
    c = client_for(FakeAlertKeys())
    for path, body, code in (
        ("/api/alert-keys/ntfy/options", {"value": "short"}, "alerts.bad_topic"),
        ("/api/alert-keys/healthchecks", {"value": "https://example.com/nope"}, "alerts.bad_ping"),
        ("/api/alert-keys/checker", {"value": "k" * 40, "checker_db": "a/b"}, "alerts.bad_checker_db"),
    ):
        refused = post(c, path, body)
        assert (refused.status_code, refused.json()["detail"]) == (409, code)
        assert body["value"] not in refused.text
    unknown = post(c, "/api/alert-keys/sms", {"value": TOPIC})
    assert unknown.status_code == 422
    assert TOPIC not in unknown.text


def test_removing_asks_the_passkey_and_says_when_nothing_was_saved() -> None:
    fake = FakeAlertKeys()
    c = client_for(fake)
    post(c, "/api/alert-keys/ntfy", {"value": TOPIC, "credential": SIGNED})
    assert post(c, "/api/alert-keys/ntfy/remove/options", {}).json() == {
        "options": {"challenge": "remove", "by": "owner"}
    }
    unsigned = post(c, "/api/alert-keys/ntfy/remove", {})
    assert (unsigned.status_code, unsigned.json()["detail"]) == (409, "alerts.needs_passkey")
    done = post(c, "/api/alert-keys/ntfy/remove", {"credential": SIGNED})
    assert done.status_code == 200
    assert not any(s["saved"] for s in done.json()["settings"])
    again = post(c, "/api/alert-keys/ntfy/remove", {"credential": SIGNED})
    assert (again.status_code, again.json()["detail"]) == (409, "alerts.not_set")


def test_a_test_answers_passed_or_failed_and_any_other_end_as_its_code() -> None:
    fake = FakeAlertKeys()
    c = client_for(fake)
    missing = post(c, "/api/alert-keys/ntfy/test", {})
    assert (missing.status_code, missing.json()["detail"]) == (409, "alerts.not_set")
    post(c, "/api/alert-keys/ntfy", {"value": TOPIC, "credential": SIGNED})
    ping = "https://hc-ping.com/" + "0" * 8 + "-0000-4000-8000-" + "0" * 12
    post(c, "/api/alert-keys/healthchecks", {"value": ping, "credential": SIGNED})
    assert post(c, "/api/alert-keys/ntfy/test", {}).json() == {
        "passed": True,
        "verdict": "alerts.test_passed",
    }
    assert post(c, "/api/alert-keys/healthchecks/test", {}).json() == {
        "passed": False,
        "verdict": "alerts.test_failed",
    }
    assert fake.tested == [AlertSetting.NTFY, AlertSetting.NTFY, AlertSetting.HEALTHCHECKS]


def test_a_database_that_does_not_answer_is_a_503() -> None:
    c = client_for(FakeAlertKeys(down=True))
    down = c.get("/api/alert-keys")
    assert (down.status_code, down.json()["detail"]) == (503, "alerts.store_unavailable")


def test_only_the_owner_sees_the_last_characters_of_a_saved_value(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ntfy topic is itself the secret: an admin (signed in) sees that it is saved, never any of it."""
    fake = FakeAlertKeys()
    c = client_for(fake)
    assert post(c, "/api/alert-keys/ntfy", {"value": TOPIC, "credential": SIGNED}).status_code == 200
    monkeypatch.setattr("agentzaaheen.core.api.alert_keys.current", lambda: ADMIN)
    (ntfy,) = [s for s in c.get("/api/alert-keys").json()["settings"] if s["setting"] == "ntfy"]
    assert (ntfy["saved"], ntfy["ends_with"]) == (True, None)
    monkeypatch.setattr("agentzaaheen.core.api.alert_keys.current", lambda: OWNER)
    (mine,) = [s for s in c.get("/api/alert-keys").json()["settings"] if s["setting"] == "ntfy"]
    assert mine["ends_with"] == TOPIC[-4:]
