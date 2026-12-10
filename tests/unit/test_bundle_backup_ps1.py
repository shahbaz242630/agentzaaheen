"""The bundle's Windows scripts (ADR-047 slice 4), run in PowerShell with a pretend ``docker``.

Every ``deploy/*.ps1`` must parse in Windows PowerShell 5.1 and PowerShell 7 (checked with whichever is
here, on any system). backup.ps1 (the alert ping) and test-restore.ps1 (a throwaway copy that can never
touch the live install) are then run on Windows only: the scripts are for Windows (``secrets\\...``
paths), and the pretend docker is a ``docker.cmd``. Nothing real runs: the pretend docker writes down
every call, with the Compose project the environment names, and answers from settings.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
SHELLS = [found for found in (shutil.which("pwsh"), shutil.which("powershell")) if found]
pytestmark = pytest.mark.skipif(not SHELLS, reason="needs PowerShell (pwsh or powershell)")
on_windows = pytest.mark.skipif(sys.platform != "win32", reason="the .ps1 scripts are run on Windows only")

FAKE_DOCKER = r"""
import os
import sys

args = sys.argv[1:]
words = " ".join(args)
project = args[args.index("-p") + 1] if "-p" in args else os.environ.get("FORCE_PLAIN") or os.environ.get(
    "COMPOSE_PROJECT_NAME", "agentzaaheen"
)
calls = os.environ["CALLS"]
with open(calls, "a", encoding="utf-8") as log:
    log.write(f"docker {words} [project={project}]\n")


def answer(text):
    print(text)
    sys.exit(0)


if words in ("info", "compose version") or words.startswith(("image tag", "image rm")):
    sys.exit(0)
if words.startswith("image inspect"):
    sys.exit(int(os.environ.get("IMAGE_EXIT", "0")))
if words.startswith("inspect --format {{.RestartCount}}"):
    answer("0")
if words.startswith("inspect"):
    answer("healthy")
if " ps -q --status running" in words:
    if os.environ.get("APP_DOWN"):
        sys.exit(0)
    answer(f"id-{project}")
if " ps -q" in words:
    answer(f"id-{project}")
if "bundle_ping" in words:
    print(f"alert ping: pretend {args[-1]}", file=sys.stderr)
    sys.exit(int(os.environ.get("PING_EXIT", "0")))
if "bundle_backup mode" in words:
    answer(os.environ.get("MODE", "key"))
if "pg_dump" in words:
    sys.exit(int(os.environ.get("DUMP_EXIT", "0")))
if "schema_migrations" in words:
    answer(os.environ.get("COPY_SCHEMA", "55") if project.endswith("-restore-test") else "55")
if " cp app:/backup-work/backup.age " in words:
    with open(args[-1], "w", encoding="utf-8") as out:
        out.write("sealed")
    sys.exit(0)
if "bundle_offsite upload" in words:
    print(os.environ.get("OFFSITE_SAYS", "offsite: pretend"), file=sys.stderr)
    sys.exit(int(os.environ.get("OFFSITE_EXIT", "0")))
if "unpack --identity-stdin" in words:
    with open(calls + ".key", "wb") as out:
        out.write(sys.stdin.buffer.read())
if "take-backup" in words:
    sys.stdin.buffer.read()
sys.exit(0)
"""
OLD = [f"agentzaaheen-backup-2026-01-0{day}-033000.age" for day in range(1, 4)]
COPY = "agentzaaheen-restore-test"


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("script", sorted(p.name for p in DEPLOY.glob("*.ps1")))
def test_every_windows_script_parses(shell: str, script: str) -> None:
    check = (
        "$errors = $null; [void][System.Management.Automation.Language.Parser]::ParseFile("
        f"'{DEPLOY / script}', [ref]$null, [ref]$errors); "
        "foreach ($e in $errors) { Write-Output $e.Message }; exit $errors.Count"
    )
    done = subprocess.run(  # noqa: S603  # a fixed shell; the command is made here
        [shell, "-NoProfile", "-NonInteractive", "-Command", check],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.fixture(params=SHELLS, ids=lambda shell: Path(shell).stem)
def shell(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    """A copy of the deploy scripts, an installed-looking folder, a backup folder and a pretend docker."""
    for script in ("common.ps1", "backup.ps1", "restore.ps1", "test-restore.ps1"):
        shutil.copy(DEPLOY / script, tmp_path / script)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "fake_docker.py").write_text(FAKE_DOCKER, encoding="utf-8")
    (tmp_path / "bin" / "docker.cmd").write_text(
        f'@"{sys.executable}" "%~dp0fake_docker.py" %*\r\n', encoding="utf-8"
    )
    (tmp_path / ".env").write_text("COMPOSE_PROJECT_NAME=agentzaaheen\n", encoding="utf-8")
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "db_password").write_text("made-up\n", encoding="utf-8")
    (tmp_path / "backups").mkdir()
    return tmp_path


def run(
    shell: str, bundle: Path, script: str, *args: str, env: dict[str, str] | None = None
) -> tuple[int, str, list[str]]:
    base = {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "AGENTZAAHEEN_"))}
    done = subprocess.run(  # noqa: S603  # a fixed shell, a fixed script; the args are made up here
        [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(bundle / script), *args],
        cwd=bundle,
        env={
            **base,
            "PATH": f"{bundle / 'bin'}{os.pathsep}{base.get('PATH', '')}",
            "CALLS": str(bundle / "calls"),
            "AGENTZAAHEEN_HEALTH_WAIT_S": "6",
            **(env or {}),
        },
        stdin=subprocess.DEVNULL,  # no window: as from a scheduled task
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    calls_file = bundle / "calls"
    calls = calls_file.read_text(encoding="utf-8").splitlines() if calls_file.exists() else []
    return done.returncode, done.stdout + done.stderr, calls


def log_of(bundle: Path) -> str:
    return (bundle / "backups" / "agentzaaheen-backup.log").read_text(encoding="utf-8-sig")


def pings(calls: list[str]) -> list[str]:
    return [c.split("tools.bundle_ping ", 1)[1].split(" ", 1)[0] for c in calls if "tools.bundle_ping" in c]


# ---- backup.ps1: the alert ping ---------------------------------------------------------------------


@on_windows
def test_a_good_backup_tells_the_alert_ping_it_began_and_ended_well(shell: str, bundle: Path) -> None:
    code, out, calls = run(shell, bundle, "backup.ps1", "backups")
    assert code == 0, out
    assert pings(calls) == ["start", "success"]
    started = next(i for i, c in enumerate(calls) if "bundle_ping start" in c)
    assert started < next(i for i, c in enumerate(calls) if "pg_dump" in c)
    log = log_of(bundle)
    assert "backup ok: saved" in log
    assert "alert ping: pretend success" in log  # the tool's own words are kept in the log


@on_windows
@pytest.mark.parametrize(
    "env",
    [{"DUMP_EXIT": "1"}, {"OFFSITE_EXIT": "1"}, {"MODE": "passphrase"}],
    ids=["no-database-copy", "no-upload", "no-one-to-type"],
)
def test_any_failure_tells_the_alert_ping_it_failed(shell: str, bundle: Path, env: dict[str, str]) -> None:
    code, _, calls = run(shell, bundle, "backup.ps1", "backups", env=env)
    assert code == 1
    assert pings(calls) == ["start", "fail"]
    assert "alert ping: pretend fail" in log_of(bundle)


@on_windows
def test_a_ping_that_fails_does_not_fail_the_backup(shell: str, bundle: Path) -> None:
    code, out, calls = run(shell, bundle, "backup.ps1", "backups", env={"PING_EXIT": "1"})
    assert code == 0, out
    assert pings(calls) == ["start", "success"]


@on_windows
def test_when_the_app_is_not_running_no_ping_is_tried_and_the_log_says_who_alerts(
    shell: str, bundle: Path
) -> None:
    code, _, calls = run(shell, bundle, "backup.ps1", "backups", env={"APP_DOWN": "1"})
    assert code == 1
    assert pings(calls) == []
    assert "Healthchecks alerts you by itself when no 'backup ok' arrives in time" in log_of(bundle)


# ---- test-restore.ps1 -------------------------------------------------------------------------------


def with_backups(bundle: Path) -> None:
    for name in OLD:
        (bundle / "backups" / name).write_text("sealed", encoding="utf-8")
    (bundle / "key.txt").write_text("AGE-SECRET-KEY-1MADEUPHERE\n", encoding="utf-8")


@on_windows
def test_the_test_restore_works_only_on_a_throwaway_copy_and_removes_it(shell: str, bundle: Path) -> None:
    with_backups(bundle)
    code, out, calls = run(shell, bundle, "test-restore.ps1", "backups", "-Identity", "key.txt")
    assert code == 0, out
    compose = [
        c for c in calls if c.startswith("docker compose") and not c.startswith("docker compose version")
    ]
    live = [c for c in compose if not c.endswith(f"[project={COPY}]")]
    # The only calls to the live install read its app's id (to tell it apart) and its database version.
    assert [c.split(" [")[0] for c in live] == [
        "docker compose -p agentzaaheen ps -q app",
        "docker compose -p agentzaaheen exec -T db psql -U postgres -d agentzaaheen -tAq -c"
        " SELECT max(version) FROM agentzaaheen.schema_migrations;",
    ]
    assert any("take-backup" in c for c in compose)  # restore.ps1 ran, against the copy
    assert (bundle / "calls.key").read_text(encoding="utf-8") == "AGE-SECRET-KEY-1MADEUPHERE\n"
    assert any(c.startswith(f"docker compose -p {COPY} down --volumes") for c in compose)
    assert any(c.startswith(f"docker image tag agentzaaheen-app:current {COPY}-app:current ") for c in calls)
    assert calls[-1].startswith(f"docker image rm {COPY}-app:current")
    assert OLD[2] in out  # the newest backup in the folder
    log = log_of(bundle)
    assert "test restore PASSED" in log
    assert "database is at version 55 (the same as the live install)" in log


@on_windows
@pytest.mark.parametrize(
    ("copy_schema", "why"),
    [
        ("", "the restored database's version could not be read"),
        ("54", "the restored database is at version 54, the live one at 55: it was not brought up to date"),
    ],
)
def test_a_test_restore_whose_database_is_not_right_fails(
    shell: str, bundle: Path, copy_schema: str, why: str
) -> None:
    with_backups(bundle)
    env = {"COPY_SCHEMA": copy_schema}
    code, _, calls = run(shell, bundle, "test-restore.ps1", "backups", "-Identity", "key.txt", env=env)
    assert code == 1
    log = log_of(bundle)
    assert why in log
    assert "test restore FAILED" in log
    assert "removing the throwaway copy" in log
    assert any(c.startswith(f"docker compose -p {COPY} down --volumes") for c in calls)


@on_windows
def test_a_test_restore_whose_plain_compose_would_reach_the_live_install_restores_nothing(
    shell: str, bundle: Path
) -> None:
    with_backups(bundle)
    env = {"FORCE_PLAIN": "agentzaaheen"}  # as if something forced plain "docker compose" to the live one
    code, _, calls = run(shell, bundle, "test-restore.ps1", "backups", "-Identity", "key.txt", env=env)
    assert code == 1
    assert not any("take-backup" in c or "pg_restore" in c or "DROP DATABASE" in c for c in calls)
    assert "does not reach the throwaway copy" in log_of(bundle)
    assert any(c.startswith(f"docker compose -p {COPY} down --volumes") for c in calls)


@on_windows
@pytest.mark.parametrize(
    ("args", "env", "why"),
    [
        ([], {}, "say which backup"),
        (["backups"], {}, "there is no backup"),
        (["backups/none.age", "-Identity", "key.txt"], {}, "there is no file"),
        (["{old}"], {}, "run this in a terminal window"),
        (["{old}", "-Identity", "nokey.txt"], {}, "there is no private key file"),
        (["{old}", "-Identity", "key.txt"], {"AGENTZAAHEEN_TEST_PORT": "8765"}, "is the live install's"),
        (["{old}", "-Identity", "key.txt"], {"IMAGE_EXIT": "1"}, "Run .\\install.ps1 first"),
    ],
)
def test_a_test_restore_that_cannot_start_touches_nothing(
    shell: str, bundle: Path, args: list[str], env: dict[str, str], why: str
) -> None:
    (bundle / "key.txt").write_text("AGE-SECRET-KEY-1MADEUPHERE\n", encoding="utf-8")
    old = f"backups/{OLD[0]}"
    (bundle / old).write_text("sealed", encoding="utf-8")
    args = [old if a == "{old}" else a for a in args]
    if args == ["backups"]:
        (bundle / old).unlink()
    code, out, calls = run(shell, bundle, "test-restore.ps1", *args, env=env)
    assert code == 1
    assert why in out
    assert not any(
        c.startswith("docker compose") and not c.startswith("docker compose version") for c in calls
    )
