"""The laptop's "Your passkeys" wiring and the recovery start options (ADR-042 slice 3).

The real database is behind ``OwnPasskeys`` in ``tests/integration/test_own_passkeys.py``; here only
that each route's call goes where it should, and that the start options for recovery are checked
before anything starts.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from agentzaaheen.core.policy import OwnPasskey, PasskeyList, PasskeyVerdict, Principal
from tests.fixtures.principals import OWNER
from tools import dashboard
from tools.dashboard_passkeys import LaptopPasskeys
from tools.dashboard_switches import LaptopSwitches

LISTED = PasskeyList(passkeys=(OwnPasskey("r", "Phone", datetime(2026, 12, 1, tzinfo=UTC), None, here=True),),
                     add_a_second=False)  # fmt: skip


class FakeOwn:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    async def listed(self, by: Principal) -> PasskeyList:
        self.calls.append(("listed", (by,)))
        return LISTED

    async def add_step_up_options(self, by: Principal) -> dict[str, Any]:
        self.calls.append(("add_step_up_options", (by,)))
        return {"challenge": "s"}

    async def add_options(self, by: Principal, credential: dict[str, Any] | None) -> dict[str, Any]:
        self.calls.append(("add_options", (by, credential)))
        return {"challenge": "m"}

    async def add(self, by: Principal, name: str, credential: dict[str, Any]) -> PasskeyVerdict:
        self.calls.append(("add", (by, name, credential)))
        return PasskeyVerdict.DONE

    async def rename(self, by: Principal, ref: str, name: str) -> PasskeyVerdict:
        self.calls.append(("rename", (by, ref, name)))
        return PasskeyVerdict.DONE

    async def remove_options(self, by: Principal, ref: str) -> dict[str, Any]:
        self.calls.append(("remove_options", (by, ref)))
        return {"challenge": "r"}

    async def remove(self, by: Principal, ref: str, credential: dict[str, Any] | None) -> PasskeyVerdict:
        self.calls.append(("remove", (by, ref, credential)))
        return PasskeyVerdict.SAME_KEY


class FakeSwitches:
    def __init__(self) -> None:
        self.own = FakeOwn()

    async def own_passkeys(self) -> FakeOwn:
        return self.own


def test_each_route_reaches_the_persons_own_passkeys() -> None:
    fake = FakeSwitches()
    laptop = LaptopPasskeys(cast(LaptopSwitches, fake))

    async def body() -> list[object]:
        return [
            await laptop.listed(OWNER),
            await laptop.add_step_up_options(OWNER),
            await laptop.add_options(OWNER, {"id": "s"}),
            await laptop.add(OWNER, "Phone", {"id": "n"}),
            await laptop.rename(OWNER, "r", "Desk"),
            await laptop.remove_options(OWNER, "r"),
            await laptop.remove(OWNER, "r", None),
        ]

    assert asyncio.run(body()) == [
        LISTED, {"challenge": "s"}, {"challenge": "m"}, PasskeyVerdict.DONE, PasskeyVerdict.DONE,
        {"challenge": "r"}, PasskeyVerdict.SAME_KEY,
    ]  # fmt: skip
    assert [name for name, _ in fake.own.calls] == [
        "listed", "add_step_up_options", "add_options", "add", "rename", "remove_options", "remove"
    ]  # fmt: skip
    assert all(args[0] == OWNER for _, args in fake.own.calls)


@pytest.fixture
def ui(tmp_path: Path) -> Path:
    (tmp_path / "index.html").write_text("<!doctype html>", encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (["--recover-owner"], "--recover-owner needs --switches"),
        (["--enrol-passkey"], "--recover-owner needs --switches"),  # the old name, the same option
        (["--switches", "--keep-other-passkeys"], "--keep-other-passkeys only goes with --recover-owner"),
        (["--switches", "--recover-owner", "not-a-uuid"], "takes an owner's user id"),
    ],
)
def test_recovery_options_that_cannot_work_are_refused_before_anything_starts(
    ui: Path, capsys: pytest.CaptureFixture[str], argv: list[str], said: str
) -> None:
    assert dashboard.main(argv, static_dir=ui, serve=lambda *_: None) == 1
    assert said in capsys.readouterr().out


def test_recovery_takes_nothing_or_an_owners_uuid() -> None:
    parse = dashboard._parser().parse_args
    assert parse([]).recover_owner is None
    assert parse(["--recover-owner"]).recover_owner == ""
    assert parse(["--enrol-passkey"]).recover_owner == ""
    owner = "0f0f0f0f-0000-4000-8000-000000000001"
    assert parse(["--recover-owner", owner, "--keep-other-passkeys"]).recover_owner == owner
    assert dashboard._user_id(owner) is not None
    assert dashboard._user_id("nope") is None
