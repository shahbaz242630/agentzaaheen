"""The tunnel's script steps (ADR-047 slice 3), run in bash with a pretend ``docker``.

install.sh --tunnel-token-stdin / --tunnel / --no-tunnel (the token only ever on standard input, the
profile in .env) and restore.sh (a restored copy's tunnel is restarted so it lets go). Nothing real
runs: the pretend docker writes down every call, and what it was given on standard input.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
BASH = os.environ.get("AGENTZAAHEEN_TEST_BASH") or (None if sys.platform == "win32" else shutil.which("bash"))
pytestmark = pytest.mark.skipif(BASH is None, reason="needs bash (set AGENTZAAHEEN_TEST_BASH on Windows)")

MADE_UP = "eyJhIjoibWFkZS11cCJ9-made-up-for-tests"  # nosec B105  # not a token; the app checks real ones

FAKE_DOCKER = r"""#!/bin/sh
echo "docker $*" >> "$CALLS"
all="$*"
case "$all" in
"info" | "compose version") exit 0 ;;
"image inspect"*) exit "${IMAGE_EXIT:-0}" ;;
"inspect --format {{.RestartCount}}"*) echo 0; exit 0 ;;
"inspect"*) echo healthy; exit 0 ;;
esac
case "$all" in
*" ps -q"*) echo abc123 ;;
*"bundle_tunnel set"*) cat > "$CALLS.token"; exit "${SET_EXIT:-0}" ;;
*"unpack --identity-stdin"*) cat > /dev/null ;;
*"take-backup"*) cat > /dev/null ;;
esac
exit 0
"""


def write_tool(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    """A copy of the deploy scripts and a pretend docker; no .env yet (a first install)."""
    for script in ("common.sh", "install.sh", "restore.sh"):
        shutil.copy(DEPLOY / script, tmp_path / script)
    (tmp_path / "bin").mkdir()
    write_tool(tmp_path / "bin" / "docker", FAKE_DOCKER)
    return tmp_path


def run(
    bundle: Path, script: str, *args: str, stdin: str | None = None, env: dict[str, str] | None = None
) -> tuple[int, str, list[str]]:
    assert BASH is not None
    line = f'PATH="$PWD/bin:/usr/bin:/bin"; CALLS="$PWD/calls"; export CALLS; exec bash ./{script} "$@"'
    done = subprocess.run(  # noqa: S603  # a fixed bash, a fixed script; the args are made up here
        [BASH, "-c", line, "test", *args],
        cwd=bundle,
        env={**os.environ, "AGENTZAAHEEN_HEALTH_WAIT_S": "6", **(env or {})},
        input=stdin,
        stdin=None if stdin is not None else subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    calls_file = bundle / "calls"
    calls = calls_file.read_text(encoding="utf-8").splitlines() if calls_file.exists() else []
    return done.returncode, done.stdout + done.stderr, calls


def env_file(bundle: Path) -> str:
    return (bundle / ".env").read_text(encoding="utf-8")


# ---- install.sh ------------------------------------------------------------------------------------


def test_the_token_goes_in_on_standard_input_only_and_the_tunnel_is_turned_on(bundle: Path) -> None:
    code, out, calls = run(bundle, "install.sh", "--tunnel-token-stdin", stdin=MADE_UP + "\n")
    assert code == 0, out
    assert (bundle / "calls.token").read_text(encoding="utf-8") == MADE_UP + "\n"
    assert not any(MADE_UP in c for c in calls)  # never on a command line
    assert MADE_UP not in out  # never shown
    assert MADE_UP not in env_file(bundle)  # never in .env
    assert "COMPOSE_PROFILES=tunnel" in env_file(bundle)
    saved = next(c for c in calls if "bundle_tunnel set" in c)
    assert " exec -T app " in saved
    up = calls.index(next(c for c in calls if c.endswith(" up -d")))
    assert up < calls.index(saved)  # the app is up (and healthy) before the token is saved
    assert "the Cloudflare Tunnel is on" in out
    assert "http://app:8765" in out  # the service to enter in Cloudflare


def test_turning_the_tunnel_on_keeps_other_profiles_and_off_keeps_the_token(bundle: Path) -> None:
    assert run(bundle, "install.sh")[0] == 0
    (bundle / ".env").write_text(
        env_file(bundle) + "COMPOSE_PROFILES=local-model\n", encoding="utf-8", newline="\n"
    )
    code, out, calls = run(bundle, "install.sh", "--tunnel")
    assert code == 0, out
    assert env_file(bundle).count("COMPOSE_PROFILES=") == 1
    assert "COMPOSE_PROFILES=local-model,tunnel" in env_file(bundle)
    assert not any("bundle_tunnel set" in c for c in calls)  # saved before, or a restore brings it
    code, out, calls = run(bundle, "install.sh", "--no-tunnel")
    assert code == 0, out
    assert "COMPOSE_PROFILES=local-model\n" in env_file(bundle)
    assert "its saved token is kept" in out
    assert any("--profile tunnel rm --stop --force tunnel" in c for c in calls)
    assert "http://app:" not in out.split("its saved token is kept")[1]


def test_no_token_on_standard_input_changes_nothing(bundle: Path) -> None:
    code, out, calls = run(bundle, "install.sh", "--tunnel-token-stdin", stdin="")
    assert code == 1
    assert "no tunnel token was given" in out
    assert calls == []
    assert not (bundle / ".env").exists()


def test_a_token_the_app_refuses_fails_the_install_with_the_reason(bundle: Path) -> None:
    code, out, _ = run(bundle, "install.sh", "--tunnel-token-stdin", stdin=MADE_UP, env={"SET_EXIT": "1"})
    assert code == 1
    assert "the tunnel token was not saved" in out
    assert MADE_UP not in out


def test_an_unknown_option_is_refused(bundle: Path) -> None:
    code, out, calls = run(bundle, "install.sh", "--tunnel-token", MADE_UP)
    assert code == 1
    assert "unknown option '--tunnel-token'" in out
    assert calls == []


# ---- restore.sh ------------------------------------------------------------------------------------


def installed(bundle: Path, profiles: str) -> None:
    (bundle / ".env").write_text(
        f"COMPOSE_PROJECT_NAME=agentzaaheen\nCOMPOSE_PROFILES={profiles}\n", encoding="utf-8", newline="\n"
    )
    (bundle / "secrets").mkdir()
    (bundle / "secrets" / "db_password").write_text("made-up\n", encoding="utf-8")
    (bundle / "backup.age").write_bytes(b"sealed")
    (bundle / "key.txt").write_text("AGE-SECRET-KEY-MADE-UP\n", encoding="utf-8")


def test_a_restore_restarts_the_tunnel_so_it_lets_go_until_go_live(bundle: Path) -> None:
    installed(bundle, "tunnel")
    code, out, calls = run(
        bundle, "restore.sh", "backup.age", "--identity", "key.txt", env={"AGENTZAAHEEN_YES": "1"}
    )
    assert code == 0, out
    restarted = next(c for c in calls if c.endswith(" restart tunnel"))
    assert calls.index(restarted) > calls.index(next(c for c in calls if c.endswith(" up -d app")))
    assert "it waits, held, until Go live" in out


def test_a_restore_without_the_tunnel_says_how_to_turn_it_on(bundle: Path) -> None:
    installed(bundle, "")
    code, out, calls = run(
        bundle, "restore.sh", "backup.age", "--identity", "key.txt", env={"AGENTZAAHEEN_YES": "1"}
    )
    assert code == 0, out
    assert not any("restart tunnel" in c for c in calls)
    assert "./install.sh --tunnel" in out
