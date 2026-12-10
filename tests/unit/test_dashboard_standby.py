"""Standby start in the dashboard (ADR-047 slice 1): one gate for what reaches outward or runs on a timer.

- The standby file decides at start; a copy without one is live and its start runs as before.
- In standby the app's start (mail, connected services, summaries, Monitoring, timed jobs) is kept, not
  run; going live removes the file and runs it once, with no restart.
- Approving an email reply is refused in standby (nothing signed, nothing sent); reading is not held.
- The dashboard started with ``--standby-file`` says so, and its page shows the banner's state.

Going live's passkey and audit on a real database: ``tests/integration/test_standby.py``.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from agentzaaheen.core.api.app import REQUEST_HEADER
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal, StandbyVerdict
from agentzaaheen.core.policy.email_send import SAYS, SendCode, SendOutcome, SendsPage
from tests.fixtures.principals import ADMIN, OWNER
from tools import dashboard, laptop_db
from tools.dashboard_standby import LaptopStandby, Standby, StandbySends
from tools.dashboard_switches import LaptopSwitches
from tools.standby_file import FILE_TEXT, put_standby_file

NOW = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
WORKSPACE, ACTION = uuid4(), uuid4()


@pytest.fixture
def marker(tmp_path: Path) -> Path:
    path = tmp_path / "data" / "standby"
    assert put_standby_file(path)
    return path


def started_by(gate: Standby, ran: list[str]) -> Any:  # the app's start, or None
    async def jobs() -> None:
        ran.append("jobs")

    return gate.gate(jobs)


def test_the_standby_file_is_written_once_and_kept(tmp_path: Path) -> None:
    path = tmp_path / "new" / "standby"
    assert put_standby_file(path)
    assert path.read_text(encoding="utf-8") == FILE_TEXT
    path.write_text("kept\n", encoding="utf-8")
    assert not put_standby_file(path)
    assert path.read_text(encoding="utf-8") == "kept\n"


def test_without_the_file_the_copy_is_live_and_its_start_runs(tmp_path: Path) -> None:
    for standby in (Standby(None), Standby(tmp_path / "no-such-file")):
        ran: list[str] = []
        start = started_by(standby, ran)
        assert not standby.on
        assert standby.may_send()
        asyncio.run(start())
        assert ran == ["jobs"]
        asyncio.run(standby.leave())  # already live: nothing more happens
        assert ran == ["jobs"]
    assert Standby(None).gate(None) is None


def test_in_standby_the_start_is_kept_until_going_live_then_run_once(marker: Path) -> None:
    standby = Standby(marker)
    ran: list[str] = []
    start = started_by(standby, ran)
    assert standby.on
    assert not standby.may_send()
    asyncio.run(start())
    assert ran == []  # nothing outward, nothing on a timer
    assert marker.exists()

    async def twice() -> None:
        await asyncio.gather(standby.leave(), standby.leave())

    asyncio.run(twice())
    assert ran == ["jobs"]  # once, however often it is asked
    assert not marker.exists()  # the next start is live too
    assert not standby.on
    assert standby.may_send()


def test_in_standby_with_nothing_to_start_going_live_only_forgets_the_file(marker: Path) -> None:
    standby = Standby(marker)
    assert standby.gate(None) is None
    asyncio.run(standby.leave())
    assert not standby.on
    assert not marker.exists()


def test_a_file_that_cannot_be_removed_still_goes_live_and_says_so(
    marker: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    standby = Standby(marker)
    ran: list[str] = []
    start = started_by(standby, ran)
    asyncio.run(start())

    def refuse(_self: Path, missing_ok: bool = False) -> None:  # Path.unlink's shape
        raise PermissionError("read-only")

    monkeypatch.setattr(Path, "unlink", refuse)
    asyncio.run(standby.leave())
    assert ran == ["jobs"]
    assert not standby.on
    said = capsys.readouterr().err
    assert "standby_file_not_removed" in said
    assert "PermissionError" in said
    assert "standby_left" in said


class FakeSends:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def page(self, workspace_id: UUID, principal: Principal) -> SendsPage:
        self.calls.append("page")
        return SendsPage(may_read=True, senders={}, sends=())

    async def options(self, workspace_id: UUID, action_id: UUID, principal: Principal) -> dict[str, object]:
        self.calls.append("options")
        return {"challenge": "send"}

    async def send(
        self,
        workspace_id: UUID,
        action_id: UUID,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
    ) -> SendOutcome:
        self.calls.append("send")
        return SendOutcome(SendCode.SENT, SAYS[SendCode.SENT], "yes")


def test_in_standby_no_reply_is_signed_or_sent_and_reading_is_not_held(
    marker: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    standby, inner = Standby(marker), FakeSends()
    sends = StandbySends(inner, standby)

    async def body() -> list[object]:
        shown: list[object] = [(await sends.page(WORKSPACE, OWNER)).may_read]
        try:
            await sends.options(WORKSPACE, ACTION, OWNER)
        except PasskeyError as exc:
            shown.append(exc.code)
        held = await sends.send(WORKSPACE, ACTION, {"id": "x"}, principal=OWNER)
        shown += [held.sent, held.code, held.says]
        await standby.leave()
        shown.append(await sends.options(WORKSPACE, ACTION, OWNER))
        shown.append((await sends.send(WORKSPACE, ACTION, {"id": "x"}, principal=OWNER)).sent)
        return shown

    assert asyncio.run(body()) == [
        True,
        "email.standby",
        False,
        SendCode.STANDBY,
        SAYS[SendCode.STANDBY],
        {"challenge": "send"},
        True,
    ]
    assert inner.calls == ["page", "options", "send"]  # nothing reached the sender while in standby
    assert "A message was not sent (email reply), because this copy is in standby." in capsys.readouterr().err


class FakePasskeys:
    def __init__(self) -> None:
        self.asked: list[str] = []

    async def step_up_options(self, purpose: str, principal: Principal) -> dict[str, Any]:
        self.asked.append(purpose)
        return {"challenge": purpose}


class FakeSwitches:
    def __init__(self) -> None:
        self.passkeys = FakePasskeys()
        self.db = SimpleNamespace(scoped=lambda tenant: SimpleNamespace(tenant_id=tenant))

    async def database(self) -> Any:  # a stand-in: nothing here reaches it
        return self.db

    async def passkey_signer(self) -> FakePasskeys:
        return self.passkeys


def test_the_page_hears_standby_and_who_may_go_live(marker: Path) -> None:
    fake = FakeSwitches()
    laptop = LaptopStandby(Standby(marker), cast(LaptopSwitches, fake), lambda: NOW)

    async def body() -> list[object]:
        shown: list[object] = [
            await laptop.status(OWNER),
            await laptop.status(ADMIN),
            await laptop.status(None),  # not known yet (no sign-in here): the try asks again
            await laptop.options(principal=OWNER),
            await laptop.go_live(None, principal=OWNER),
        ]
        try:
            await laptop.options(principal=ADMIN)
        except PasskeyError as exc:
            shown.append(exc.code)
        return shown

    shown = asyncio.run(body())
    assert [(s.standby, s.may_go_live) for s in shown[:3]] == [(True, True), (True, False), (True, True)]  # type: ignore[attr-defined]
    assert shown[3] == {"challenge": f"step:standby:{laptop_db.LAPTOP_TENANT}:live"}
    assert shown[4:] == [StandbyVerdict.NEEDS_PASSKEY, "standby.not_allowed"]


def test_a_live_copy_or_one_without_a_database_cannot_go_live_from_the_page(
    marker: Path, tmp_path: Path
) -> None:
    live = LaptopStandby(Standby(tmp_path / "none"), cast(LaptopSwitches, FakeSwitches()), lambda: NOW)
    alone = LaptopStandby(Standby(marker), None, lambda: NOW)

    async def body() -> list[object]:
        shown: list[object] = [await live.status(OWNER), await alone.status(OWNER)]
        for call in (alone.options(principal=OWNER), alone.go_live({"id": "x"}, principal=OWNER)):
            try:
                await call
            except PasskeyError as exc:
                shown.append(exc.code)
        return shown

    shown = asyncio.run(body())
    assert [(s.standby, s.may_go_live) for s in shown[:2]] == [(False, False), (True, False)]  # type: ignore[attr-defined]
    assert shown[2:] == ["standby.not_allowed", "standby.not_allowed"]


@pytest.fixture
def ui(tmp_path: Path) -> Path:
    (tmp_path / "ui").mkdir()
    (tmp_path / "ui" / "index.html").write_text("<!doctype html>", encoding="utf-8")
    return tmp_path / "ui"


def test_the_dashboard_started_in_standby_says_so_and_its_page_shows_it(
    ui: Path, marker: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    apps: list[Any] = []
    code = dashboard.main(
        ["--standby-file", str(marker)], static_dir=ui, serve=lambda app, _h, _p: apps.append(app)
    )
    assert code == 0
    said = capsys.readouterr()
    assert "IN STANDBY: no mailbox is read, nothing is sent" in said.out
    assert "standby_started" in said.err
    client = TestClient(apps[0], base_url="http://127.0.0.1")
    assert client.get("/api/standby").json() == {"standby": True, "may_go_live": False}
    asked = client.post("/api/standby/live", json={"credential": {"id": "x"}}, headers={REQUEST_HEADER: "1"})
    assert asked.status_code in {401, 409}  # no database here: nobody can sign it
    assert marker.exists()


def test_the_dashboard_without_the_file_is_live(
    ui: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    apps: list[Any] = []
    missing = tmp_path / "none"
    assert (
        dashboard.main(
            ["--standby-file", str(missing)], static_dir=ui, serve=lambda a, _h, _p: apps.append(a)
        )
        == 0
    )
    assert "STANDBY" not in capsys.readouterr().out
    client = TestClient(apps[0], base_url="http://127.0.0.1")
    assert client.get("/api/standby").json() == {"standby": False, "may_go_live": False}
    apps.clear()
    assert dashboard.main([], static_dir=ui, serve=lambda a, _h, _p: apps.append(a)) == 0
    assert TestClient(apps[0], base_url="http://127.0.0.1").get("/api/standby").json()["standby"] is False
