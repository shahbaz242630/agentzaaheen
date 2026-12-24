"""The model is a setting: Claude or the owner's own server, the same rules around both."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from agentzaaheen.core.net.errors import NetError
from desk import agent
from desk.config import SecretMissingError, Settings, read_host_key
from desk.host import SONNET, PrivateHost, host_for
from desk.limits import Budget, LimitError, total_micro
from desk.main import build, main
from desk.model import Model
from desk.store import Store
from tests.customer_desk.world import (
    OWNER,
    SITE,
    Claude,
    Clock,
    OwnServer,
    look_up,
    message,
    reply,
    running,
    sort_as,
)

LOCAL = "http://127.0.0.1:8080"
OWN: dict[str, Any] = {
    "model": "private",
    "private_url": LOCAL,
    "private_model": "gemma",
    "private_label": "Our own",
}
LAYLA, BANK, SAM = "Can my delivery come on another day?", "Our new bank details", "Where is DR-1042?"
MOVE = {"kind": "change_delivery_day", "order": "DR-1042", "value": "2026-12-28"}


def both(**script: Any) -> list[tuple[Claude, dict[str, Any]]]:
    return [(Claude(**script), {}), (OwnServer(**script), OWN)]


def told(email: dict[str, Any]) -> Any:
    """An email without what differs from run to run."""
    offer = email["proposal"] and {k: v for k, v in email["proposal"].items() if k != "id"}
    steps = [{k: v for k, v in step.items() if k != "at"} for step in email["steps"]]
    return email["level"], email["state"], email["category"], email["why"], steps, offer


@pytest.mark.parametrize("subject", [LAYLA, BANK, SAM])
@pytest.mark.parametrize(
    "turns",
    [
        [look_up(("order", "DR-1042")), reply("Hello Layla, we will bring it on Monday 28 December.", MOVE)],
        [reply("It costs 999 dirhams."), reply("You get a refund.")],
        ["not json"],
        [message("cut", stop="max_tokens")],
        [httpx.ReadTimeout("x")],
        [OWNER],
    ],
)
def test_both_models_meet_the_very_same_rules(subject: str, turns: list[Any]) -> None:
    ends = []
    for claude, changes in both(turns=turns):
        with running(claude, **changes) as world:
            me = world.visitor()
            me.run(subject)
            ends.append(told(me.email(subject)))
    assert ends[0] == ends[1]


def test_the_own_server_costs_nothing_and_its_calls_are_counted_and_limited() -> None:
    server = OwnServer()
    with running(
        server, **OWN, desk_calls=3, desk_usd=0.000001, day_usd=0.000001, month_usd=0.000001
    ) as world:
        me = world.visitor()
        me.run()
        desk = me.desk()
        assert desk["model"] == {"label": "Our own", "where": "own_server"}
        assert (desk["usage"]["calls"], desk["usage"]["cost_usd"], len(server.requests)) == (3, 0.0, 3)
        assert me.post("run").json() == {"detail": "limit.desk"}
        with world.store.tx() as tx:
            rows = [tuple(r) for r in tx.all("SELECT reserved_micro, settled_micro, note FROM spend")]
        assert rows == [(0, 0, "own server")] * 3
        assert {body["model"] for body in server.sent} == {"gemma"}
        assert set(server.hosts) == {f"{LOCAL}/v1/chat/completions"}


def test_the_page_is_told_when_the_cloud_is_used() -> None:
    with running() as world:
        assert world.visitor().desk()["model"] == {"label": f"Claude ({SONNET.model_id})", "where": "cloud"}


def test_the_own_server_does_one_email_at_a_time() -> None:
    assert (Settings.model_validate(OWN).at_once(5), Settings().at_once(5)) == (1, 5)


def resolver(*addresses: str) -> Callable[[str], Awaitable[list[str]]]:
    async def find(_: str) -> list[str]:
        return list(addresses)

    return find


def asked(host: PrivateHost) -> str:
    async def one() -> str:
        try:
            return (await host.ask("s", [{"role": "user", "content": "q"}], max_tokens=5, effort="low")).text
        finally:
            await host.aclose()

    return asyncio.run(one())


@pytest.mark.parametrize(
    "address", ["127.0.0.1", "10.0.0.5", "172.19.0.1", "192.168.1.9", "100.64.0.1", "fd00::1"]
)
def test_a_private_address_is_accepted(address: str) -> None:
    server = OwnServer(turns=["hello"])
    host = PrivateHost("http://ollama:11434", "m", resolver=resolver(address), transport=server)
    assert asked(host) == "hello"
    assert address.strip("[]") in server.hosts[0]


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize(
    "addresses",
    [("8.8.8.8",), ("10.0.0.5", "8.8.8.8"), ("169.254.169.254",), ("2606:4700::1",), ("::ffff:8.8.8.8",)],
)
def test_a_cloud_named_as_private_is_never_reached(scheme: str, addresses: tuple[str, ...]) -> None:
    server = OwnServer()
    host = PrivateHost(
        f"{scheme}://api.cloud-model.example", "m", resolver=resolver(*addresses), transport=server
    )
    with pytest.raises(NetError, match=r"net\.blocked"):
        asked(host)
    assert server.requests == []


def test_a_name_that_moves_to_a_public_address_is_refused_at_the_next_call() -> None:
    answers = [["10.0.0.5"], ["8.8.8.8"]]

    async def moving(_: str) -> list[str]:
        return answers.pop(0)

    server = OwnServer(turns=["hello"])

    async def two() -> None:
        host = PrivateHost("https://models.home.example", "m", resolver=moving, transport=server)
        question = [{"role": "user", "content": "q"}]
        await host.ask("s", question, max_tokens=5, effort="low")
        with pytest.raises(NetError, match=r"net\.blocked"):
            await host.ask("s", question, max_tokens=5, effort="low")

    asyncio.run(two())
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    "url",
    ["http://8.8.8.8:80", "https://8.8.8.8", "ftp://127.0.0.1", "http://u:p@127.0.0.1:1", "http://127.0.0.1:22",
     "http://127.0.0.1:1/v1", "", "http://metadata.google.internal"],
)  # fmt: skip
def test_an_address_that_cannot_be_right_stops_the_start(url: str, tmp_path: Path) -> None:
    with pytest.raises(NetError):
        PrivateHost(url, "m")
    login, file = tmp_path / "login", tmp_path / "desk.yaml"
    login.write_text("a\nb", encoding="utf-8")
    file.write_text(
        f"model: private\nprivate_url: '{url or 'x'}'\nlogin_file: '{login.as_posix()}'\n"
        f"database: '{(tmp_path / 'd').as_posix()}'\n",
        encoding="utf-8",
    )
    assert main(["--config", str(file)]) == 2


class FreeCloud:
    """A cloud host that claims to cost nothing."""

    label = "cheap"
    where = "cloud"
    price = None


def test_a_cloud_host_without_a_price_is_never_asked() -> None:
    model = Model(Settings(), Budget(Store(":memory:"), Settings(), Clock()), FreeCloud())  # type: ignore[arg-type]  # it must fail before it is asked

    async def ask() -> None:
        await model.ask("a", "s", [], max_tokens=5, effort="low")

    with pytest.raises(LimitError, match=r"limit\.unavailable"):
        asyncio.run(ask())


def test_only_the_own_server_may_reserve_nothing() -> None:
    budget = Budget(Store(":memory:"), Settings(), Clock())
    for micro, own in ((0, False), (5, True), (-1, False)):
        with pytest.raises(LimitError, match=r"limit\.unavailable"):
            budget.reserve("a", micro, own_server=own)


def test_the_own_servers_failures_are_codes_too() -> None:
    for bad in (httpx.ConnectError("planted"), httpx.ReadTimeout("planted"), httpx.Response(200, text="?")):
        with running(OwnServer(sort=bad), **OWN) as world:
            me = world.visitor()
            me.run(SAM)
            assert (me.email(SAM)["level"], me.email(SAM)["state"]) == ("L3", "needs_owner")
            assert "planted" not in str(me.desk())
            assert total_micro(world.store) == 0


def test_the_own_servers_key_comes_from_its_file(tmp_path: Path) -> None:
    file = tmp_path / "key"
    settings = Settings.model_validate(
        {**OWN, "private_key_file": file, "login_file": file, "database": tmp_path / "d"}
    )
    with pytest.raises(SecretMissingError):
        build(settings, fake_model=False)
    with pytest.raises(SecretMissingError):
        read_host_key(Settings())
    file.write_text("own-server-key", encoding="utf-8")
    seen: list[str] = []

    class Listening(OwnServer):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            seen.append(request.headers["authorization"])
            return await super().handle_async_request(request)

    host = host_for(settings, transport=Listening(turns=["x"]))
    assert asyncio.run(host.ask("s", [{"role": "user", "content": "q"}], max_tokens=5, effort="low")).finished
    assert seen == ["Bearer own-server-key"]


def test_the_settings_choose_and_nothing_else_has_to_change(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate({"model": "private"})
    login = tmp_path / "login"
    login.write_text("a\nb", encoding="utf-8")
    changes = {**OWN, "site": SITE, "login_file": login, "database": tmp_path / "d.sqlite3"}
    assert build(Settings.model_validate(changes), fake_model=False) is not None  # no Claude key needed
    assert host_for(Settings.model_validate({**OWN, "private_label": None})).label == "Own server (gemma)"
    assert host_for(Settings(), key=lambda: SecretStr("k")).where == "cloud"


def test_the_agent_does_not_know_which_model_it_uses() -> None:
    text = Path(agent.__file__).read_text(encoding="utf-8").lower()
    for word in ("claude", "sonnet", "own_server", ".where", "openai"):
        assert word not in text
    assert sort_as()["class"] == "L2"
