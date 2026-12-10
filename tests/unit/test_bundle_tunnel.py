"""The bundle's Cloudflare Tunnel (ADR-047 slice 3): the token sealed in the app data, handed over when live.

Nothing talks to Cloudflare: the token below is made up (base64 JSON shaped like a real one, naming no
account and no tunnel), and "the tunnel" is a folder the test looks into.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from agentzaaheen.core.vault import MasterKey
from tools import bundle_start, bundle_tunnel, dashboard
from tools.bundle_tunnel import TunnelError
from tools.dashboard_standby import Standby

MADE_UP = base64.b64encode(
    json.dumps(
        {"a": "made-up-account", "t": "00000000-0000-4000-8000-000000000000", "s": "bWFkZS11cA=="}
    ).encode()
).decode()


def world(tmp_path: Path) -> tuple[Path, Path]:
    """App data with a vault master key, and the tunnel's (empty) in-memory folder."""
    data, run = tmp_path / "data", tmp_path / "run"
    (data / "keys").mkdir(parents=True)
    key_file = data / "keys" / "vault.key"
    key_file.write_text(MasterKey.generate("vault-1").to_file_text(), encoding="ascii")
    if os.name == "posix":
        key_file.chmod(0o600)
    run.mkdir()
    return data, run


@pytest.fixture
def here(tmp_path: Path) -> tuple[Path, Path]:
    return world(tmp_path)


def handed_text(run: Path) -> str:
    return (run / bundle_tunnel.HANDED_NAME).read_text(encoding="utf-8")


def run_step(step: Callable[[], Awaitable[None]] | None) -> None:
    """Run one of the app's start steps to the end, as the dashboard does."""
    assert step is not None

    async def whole() -> None:
        await step()

    asyncio.run(whole())


# ---- the token -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "pasted",
    [
        MADE_UP,
        f"  {MADE_UP}\n",
        f"cloudflared service install {MADE_UP}",
        f"cloudflared tunnel run --token {MADE_UP}",
        MADE_UP.rstrip("="),  # Cloudflare shows it without padding
    ],
)
def test_the_token_is_found_in_what_was_pasted(pasted: str) -> None:
    assert bundle_tunnel.cleaned(pasted).rstrip("=") == MADE_UP.rstrip("=")


@pytest.mark.parametrize(
    "pasted",
    ["", "   ", "not-a-token", base64.b64encode(b'{"a": "x"}').decode(), base64.b64encode(b"[1]").decode()],
)
def test_anything_else_is_refused_without_repeating_it(pasted: str) -> None:
    with pytest.raises(TunnelError) as caught:
        bundle_tunnel.cleaned(pasted)
    if pasted.strip():
        assert pasted.strip() not in str(caught.value)


def test_the_token_is_sealed_never_in_plain_text_and_opens_again(here: tuple[Path, Path]) -> None:
    data, _ = here
    path = bundle_tunnel.save(MADE_UP + "\n", data)
    assert path == data / "config" / "tunnel.sealed"
    assert MADE_UP not in path.read_text(encoding="utf-8")
    assert not path.with_name("tunnel.sealed.new").exists()
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    opened = bundle_tunnel.opened(data)
    assert opened is not None
    assert opened.get_secret_value() == MADE_UP
    assert MADE_UP not in repr(opened)


def test_nothing_saved_opens_as_nothing(here: tuple[Path, Path]) -> None:
    data, _ = here
    assert bundle_tunnel.opened(data) is None
    assert not bundle_tunnel.saved(data)


def test_a_token_sealed_on_another_box_is_refused_with_the_fix(tmp_path: Path) -> None:
    one, _ = world(tmp_path / "one")
    other, _ = world(tmp_path / "other")
    bundle_tunnel.save(MADE_UP, one)
    (other / "config").mkdir()
    (other / "config" / "tunnel.sealed").write_bytes((one / "config" / "tunnel.sealed").read_bytes())
    with pytest.raises(TunnelError, match="could not be opened with this box's vault master key"):
        bundle_tunnel.opened(other)
    (other / "config" / "tunnel.sealed").write_text("not json", encoding="utf-8")
    with pytest.raises(TunnelError, match="--tunnel-token-stdin"):
        bundle_tunnel.opened(other)


def test_no_vault_key_is_said(here: tuple[Path, Path]) -> None:
    data, _ = here
    (data / "keys" / "vault.key").unlink()
    with pytest.raises(TunnelError, match="vault master key could not be used"):
        bundle_tunnel.save(MADE_UP, data)


# ---- handing it over: only a live copy ---------------------------------------------------------------


def test_a_live_copy_hands_the_token_over_readable_by_itself_only(here: tuple[Path, Path]) -> None:
    data, run = here
    bundle_tunnel.save(MADE_UP, data)
    assert bundle_tunnel.hand_over(data, run) is True
    assert handed_text(run) == MADE_UP
    assert bundle_tunnel.handed(run)
    if os.name == "posix":
        assert (run / "connector").stat().st_mode & 0o777 == 0o600


def test_a_copy_in_standby_hands_nothing_and_takes_back_what_was_handed(here: tuple[Path, Path]) -> None:
    data, run = here
    bundle_tunnel.save(MADE_UP, data)
    bundle_tunnel.hand_over(data, run)
    (data / "standby").write_text("standby", encoding="utf-8")
    assert bundle_tunnel.hand_over(data, run) is False
    assert not bundle_tunnel.handed(run)
    # Go live: the dashboard already decided, so the standby file does not hold it back.
    assert bundle_tunnel.hand_over(data, run, mind_standby=False) is True
    assert handed_text(run) == MADE_UP


def test_with_no_token_saved_nothing_is_handed(here: tuple[Path, Path]) -> None:
    data, run = here
    (run / "connector").write_text("left from before", encoding="utf-8")
    assert bundle_tunnel.hand_over(data, run) is False
    assert not bundle_tunnel.handed(run)


def test_without_the_in_memory_folder_it_says_so(here: tuple[Path, Path], tmp_path: Path) -> None:
    data, _ = here
    bundle_tunnel.save(MADE_UP, data)
    with pytest.raises(TunnelError, match="is the tunnel volume mounted"):
        bundle_tunnel.hand_over(data, tmp_path / "not-mounted")


def test_forget_removes_both(here: tuple[Path, Path]) -> None:
    data, run = here
    bundle_tunnel.save(MADE_UP, data)
    bundle_tunnel.hand_over(data, run)
    assert bundle_tunnel.forget(data, run) is True
    assert not bundle_tunnel.saved(data)
    assert not bundle_tunnel.handed(run)
    assert bundle_tunnel.forget(data, run) is False
    assert bundle_tunnel.withdraw(run) is False


def test_the_start_line_says_which_case_and_never_the_token(here: tuple[Path, Path]) -> None:
    data, _ = here
    assert "no Cloudflare Tunnel token is saved" in bundle_tunnel.start_line(data)
    bundle_tunnel.save(MADE_UP, data)
    assert "this copy is live" in bundle_tunnel.start_line(data)
    (data / "standby").write_text("standby", encoding="utf-8")
    held = bundle_tunnel.start_line(data)
    assert "in standby, so the tunnel is held" in held
    assert "docker compose restart tunnel" in held
    assert MADE_UP not in held


def test_the_live_step_hands_over_and_logs_in_plain_words(
    here: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    data, run = here
    bundle_tunnel.save(MADE_UP, data)
    run_step(bundle_tunnel.when_live(data, run))
    assert handed_text(run) == MADE_UP
    said = capsys.readouterr().err
    assert "tunnel_handed" in said
    assert MADE_UP not in said


def test_the_live_step_never_stops_the_page_and_says_why(
    here: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data, _ = here
    run_step(bundle_tunnel.when_live(data, tmp_path / "x"))  # nothing saved: nothing said, nothing done
    assert "tunnel_" not in capsys.readouterr().err
    bundle_tunnel.save(MADE_UP, data)
    run_step(bundle_tunnel.when_live(data, tmp_path / "not-mounted"))
    said = capsys.readouterr().err
    assert "tunnel_not_handed" in said
    assert "TunnelError" in said
    assert MADE_UP not in said


# ---- the commands --------------------------------------------------------------------------------


def command(monkeypatch: pytest.MonkeyPatch, data: Path, run: Path, *argv: str, stdin: str = "") -> int:
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    return bundle_tunnel.main(list(argv), data=data, run=run)


def test_set_seals_and_hands_over_when_live(
    here: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data, run = here
    assert command(monkeypatch, data, run, "set", stdin=MADE_UP + "\n") == 0
    said = capsys.readouterr().err
    assert "sealed with the vault master key" in said
    assert "this copy is live, so the tunnel was handed the token" in said
    assert MADE_UP not in said
    assert handed_text(run) == MADE_UP


def test_set_in_standby_holds_the_tunnel(
    here: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data, run = here
    (data / "standby").write_text("standby", encoding="utf-8")
    assert command(monkeypatch, data, run, "set", stdin=MADE_UP) == 0
    assert "held until the owner presses Go live" in capsys.readouterr().err
    assert not bundle_tunnel.handed(run)


def test_a_wrong_paste_is_refused_and_nothing_saved(
    here: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data, run = here
    assert command(monkeypatch, data, run, "set", stdin="hunter2\n") == 1
    said = capsys.readouterr().err
    assert "not done: that is not a tunnel token" in said
    assert "hunter2" not in said
    assert not bundle_tunnel.saved(data)


def test_status_and_forget(
    here: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data, run = here
    assert command(monkeypatch, data, run, "status") == 0
    assert "token saved: no; this copy in standby: no; handed to the tunnel: no." in capsys.readouterr().err
    command(monkeypatch, data, run, "set", stdin=MADE_UP)
    capsys.readouterr()
    assert command(monkeypatch, data, run, "status") == 0
    assert "token saved: yes; this copy in standby: no; handed to the tunnel: yes." in capsys.readouterr().err
    assert command(monkeypatch, data, run, "forget") == 0
    assert "removed the saved tunnel token" in capsys.readouterr().err
    assert command(monkeypatch, data, run, "forget") == 0
    assert "no tunnel token was saved" in capsys.readouterr().err


# ---- the bundle's start and the dashboard: standby decides -----------------------------------------


def started_bundle(
    data: Path, run: Path, tmp_path: Path, env: dict[str, str] | None = None
) -> dict[str, Any]:
    secret = tmp_path / "db_password"
    secret.write_text("made-up\n", encoding="utf-8")
    seen: dict[str, Any] = {}

    def start(argv: list[str], **kwargs: Any) -> int:
        seen.update(kwargs, argv=argv)
        return 0

    environ = {"AGENTZAAHEEN_PORT": "8765", "AGENTZAAHEEN_PUBLISHED_ON": "127.0.0.1", **(env or {})}
    code = bundle_start.main(
        [],
        environ=environ,
        data=data,
        routes_file=tmp_path / "none",
        secret_file=secret,
        start=start,
        tunnel_run=run,
    )
    assert code == 0
    return seen


def test_every_bundle_start_takes_the_token_back_then_the_live_step_hands_it_over(
    here: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data, run = here
    bundle_tunnel.save(MADE_UP, data)
    (run / "connector").write_text("from before", encoding="utf-8")
    seen = started_bundle(data, run, tmp_path)
    assert not bundle_tunnel.handed(run)  # taken back before the dashboard starts
    assert "a Cloudflare Tunnel token is saved and this copy is live" in capsys.readouterr().out
    asyncio.run(seen["when_live"]())  # what the dashboard runs once the page is up
    assert handed_text(run) == MADE_UP


def test_a_bundle_starting_in_standby_says_the_tunnel_is_held(
    here: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data, run = here
    bundle_tunnel.save(MADE_UP, data)
    (run / "connector").write_text("from before", encoding="utf-8")
    started_bundle(data, run, tmp_path, {"AGENTZAAHEEN_STANDBY": "1"})
    assert not bundle_tunnel.handed(run)
    assert "in standby, so the tunnel is held" in capsys.readouterr().out


def test_standby_keeps_the_live_step_until_go_live(here: tuple[Path, Path]) -> None:
    data, run = here
    bundle_tunnel.save(MADE_UP, data)
    marker = data / "standby"
    marker.write_text("standby", encoding="utf-8")
    standby = Standby(marker)
    ran: list[str] = []

    async def jobs() -> None:
        ran.append("jobs")

    start = standby.gate(dashboard._live_first(bundle_tunnel.when_live(data, run), jobs))
    assert start is not None
    run_step(start)
    assert ran == []
    assert not bundle_tunnel.handed(run)  # in standby: held
    asyncio.run(standby.leave())  # Go live (the owner's passkey was checked before this)
    assert ran == ["jobs"]
    assert handed_text(run) == MADE_UP


def test_the_live_step_alone_or_nothing() -> None:
    assert dashboard._live_first(None, None) is None
    ran: list[str] = []

    async def first() -> None:
        ran.append("first")

    joined = dashboard._live_first(first, None)
    assert joined is not None
    run_step(joined)
    assert ran == ["first"]
