"""The "Your passkeys" routes over HTTP (ADR-042 slice 3), with a fake behind them.

Every route acts for the signed-in person and passes them on; a change answers the fresh list, or 409
with the refusal's code; nothing works without a database, a session or our own page's header.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.passkeys import YourPasskeys
from agentzaaheen.core.api.session import SessionGate
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import OwnPasskey, PasskeyList, PasskeyVerdict, Principal
from agentzaaheen.core.store import StoreError, StoreErrorCode
from tests.fixtures.principals import OWNER
from tests.unit.test_api_session import NOW, OURS, Clock, FakeSignIns, sign_in

REF = "a2V5LW9uZS1rZXktb25lLWtleS1vbmU"
ADDED = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


class FakePasskeys:
    """Answers like ``OwnPasskeys``; records who asked for what; can refuse or fail on demand."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Principal, tuple[object, ...]]] = []
        self.verdict = PasskeyVerdict.DONE
        self.refuse: str | None = None  # a PasskeyError code the options raise
        self.broken = False

    def _called(self, name: str, by: Principal, *args: object) -> None:
        if self.broken:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        if self.refuse is not None:
            raise PasskeyError(self.refuse)
        self.calls.append((name, by, args))

    async def listed(self, by: Principal) -> PasskeyList:
        if self.broken:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        one = OwnPasskey(REF, "Work laptop", ADDED, None, here=True)
        return PasskeyList(passkeys=(one,), add_a_second=True)

    async def add_step_up_options(self, by: Principal) -> dict[str, Any]:
        self._called("add_step_up_options", by)
        return {"challenge": "step"}

    async def add_options(self, by: Principal, credential: dict[str, Any] | None) -> dict[str, Any]:
        self._called("add_options", by, credential)
        return {"challenge": "make"}

    async def add(self, by: Principal, name: str, credential: dict[str, Any]) -> PasskeyVerdict:
        self._called("add", by, name, credential)
        return self.verdict

    async def rename(self, by: Principal, ref: str, name: str) -> PasskeyVerdict:
        self._called("rename", by, ref, name)
        return self.verdict

    async def remove_options(self, by: Principal, ref: str) -> dict[str, Any]:
        self._called("remove_options", by, ref)
        return {"challenge": "remove"}

    async def remove(self, by: Principal, ref: str, credential: dict[str, Any] | None) -> PasskeyVerdict:
        self._called("remove", by, ref, credential)
        return self.verdict


def client(tmp_path: Path, own: YourPasskeys | None, *, signed_in: bool = True) -> TestClient:
    (tmp_path / "index.html").write_text("<!doctype html><title>Agent Zaaheen</title>", encoding="utf-8")
    app = create_app(
        SamplePortfolio(NOW),
        static_dir=tmp_path,
        session=SessionGate(FakeSignIns(), Clock()),
        own_passkeys=own,
    )
    c = TestClient(app, base_url="http://localhost:8765")
    if signed_in:
        sign_in(c)
    return c


LISTED = {
    "switches": True,
    "passkeys": [
        {
            "ref": REF,
            "name": "Work laptop",
            "added_at": "2026-12-01T09:00:00Z",
            "last_used_at": None,
            "here": True,
            "site": "localhost",
        }
    ],
    "add_a_second": True,
    "most": 10,
}


def test_the_list_is_the_signed_in_persons_own(tmp_path: Path) -> None:
    assert client(tmp_path, FakePasskeys()).get("/api/passkeys").json() == LISTED


def test_without_a_database_the_list_is_empty_and_changes_are_refused(tmp_path: Path) -> None:
    c = client(tmp_path, None)
    assert c.get("/api/passkeys").json() == {
        "switches": False,
        "passkeys": [],
        "add_a_second": False,
        "most": 10,
    }
    refused = c.post("/api/passkeys/add/step-up-options", json={}, headers=OURS)
    assert (refused.status_code, refused.json()) == (503, {"detail": "passkeys.read_only"})


def test_nothing_answers_without_a_session(tmp_path: Path) -> None:
    c = client(tmp_path, FakePasskeys(), signed_in=False)
    assert c.get("/api/passkeys").status_code == 401
    assert c.post("/api/passkeys/add/step-up-options", json={}, headers=OURS).status_code == 401


def test_adding_is_a_step_up_then_the_new_passkey_then_its_name(tmp_path: Path) -> None:
    own = FakePasskeys()
    c = client(tmp_path, own)
    step = c.post("/api/passkeys/add/step-up-options", json={}, headers=OURS)
    assert step.json() == {"options": {"challenge": "step"}}
    make = c.post("/api/passkeys/add/options", json={"credential": {"id": "s"}}, headers=OURS)
    assert make.json() == {"options": {"challenge": "make"}}
    added = c.post("/api/passkeys/add", json={"name": "Phone", "credential": {"id": "n"}}, headers=OURS)
    assert added.json() == LISTED
    assert own.calls == [
        ("add_step_up_options", OWNER, ()),
        ("add_options", OWNER, ({"id": "s"},)),
        ("add", OWNER, ("Phone", {"id": "n"})),
    ]


def test_renaming_and_removing_name_the_passkey_by_its_ref(tmp_path: Path) -> None:
    own = FakePasskeys()
    c = client(tmp_path, own)
    assert c.post(f"/api/passkeys/{REF}/rename", json={"name": "Desk"}, headers=OURS).json() == LISTED
    assert c.post(f"/api/passkeys/{REF}/remove/options", json={}, headers=OURS).json() == {
        "options": {"challenge": "remove"}
    }
    assert (
        c.post(f"/api/passkeys/{REF}/remove", json={"credential": {"id": "o"}}, headers=OURS).json() == LISTED
    )
    assert c.post(f"/api/passkeys/{REF}/remove", json={}, headers=OURS).status_code == 200
    assert [call[0] for call in own.calls] == ["rename", "remove_options", "remove", "remove"]
    assert own.calls[-1][2] == (REF, None)  # no signed answer yet: the policy asks for one


@pytest.mark.parametrize(
    "verdict", [PasskeyVerdict.NEEDS_PASSKEY, PasskeyVerdict.SAME_KEY, PasskeyVerdict.LAST_ONE]
)
def test_a_refused_change_is_409_with_its_code(tmp_path: Path, verdict: PasskeyVerdict) -> None:
    own = FakePasskeys()
    own.verdict = verdict
    answer = client(tmp_path, own).post(f"/api/passkeys/{REF}/remove", json={}, headers=OURS)
    assert (answer.status_code, answer.json()) == (409, {"detail": verdict.value})


def test_refused_options_are_409_and_a_database_failure_503(tmp_path: Path) -> None:
    own = FakePasskeys()
    c = client(tmp_path, own)
    own.refuse = "passkeys.too_many"
    refused = c.post("/api/passkeys/add/step-up-options", json={}, headers=OURS)
    assert (refused.status_code, refused.json()) == (409, {"detail": "passkeys.too_many"})
    own.refuse, own.broken = None, True
    down = c.get("/api/passkeys")
    assert (down.status_code, down.json()) == (503, {"detail": "passkeys.store_unavailable"})


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (f"/api/passkeys/{REF}/rename", {"name": "x" * 201}),  # far too long to even pass on
        (f"/api/passkeys/{REF}/rename", {"name": "Desk", "extra": 1}),
        ("/api/passkeys/not%20a%20ref/rename", {"name": "Desk"}),
        ("/api/passkeys/add", {"name": "Phone"}),  # no new passkey
    ],
)
def test_odd_requests_are_refused_before_anything(tmp_path: Path, path: str, body: dict[str, object]) -> None:
    own = FakePasskeys()
    assert client(tmp_path, own).post(path, json=body, headers=OURS).status_code == 422
    assert own.calls == []


def test_only_our_own_page_may_change_them(tmp_path: Path) -> None:
    own = FakePasskeys()
    c = client(tmp_path, own)
    assert c.post(f"/api/passkeys/{REF}/rename", json={"name": "Desk"}).status_code == 403
    assert own.calls == []
