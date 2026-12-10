"""The bundle's backup scripts (ADR-047 slice 4), run in bash with a pretend ``docker``.

backup.sh (nightly, locked to a public key, off-box copy, pruning, the plain-English log),
restore.sh (the private key handed in) and test-restore.sh (a throwaway copy that can never touch the
live install). Nothing real runs: the pretend docker writes down every call and answers from settings.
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

FAKE_DOCKER = r"""#!/bin/sh
echo "docker $*" >> "$CALLS"
all="$*"
case "$all" in
"info" | "compose version") exit 0 ;;
"image inspect"*) exit "${IMAGE_EXIT:-0}" ;;
"image tag"* | "image rm"*) exit 0 ;;
"inspect --format {{.RestartCount}}"*) echo 0; exit 0 ;;
"inspect"*) echo healthy; exit 0 ;;
esac
case "$all" in
*" ps -q --status running"*) [ -n "${APP_DOWN:-}" ] || echo abc123 ;;
*" ps -q"*) echo abc123 ;;
*"bundle_ping "*)
	echo "alert ping: pretend ${all##*bundle_ping }" >&2
	exit "${PING_EXIT:-0}" ;;
*"bundle_backup mode"*) echo "${MODE:-key}" ;;
*"pg_dump"*) exit "${DUMP_EXIT:-0}" ;;
*"-p agentzaaheen-restore-test"*"psql"*"schema_migrations"*) echo "${COPY_SCHEMA-55}" ;;
*"psql"*"schema_migrations"*) echo 55 ;;
*" cp app:/backup-work/backup.age "*) for last; do :; done; printf 'sealed' > "$last" ;;
*"bundle_offsite upload"*)
	[ -z "${OFFSITE_SAYS:-}" ] || echo "$OFFSITE_SAYS" >&2
	exit "${OFFSITE_EXIT:-0}" ;;
*"bundle_backup prune-plan"*) cat > "$CALLS.plan"; [ -z "${PRUNE_PLAN:-}" ] || printf '%s\n' "$PRUNE_PLAN" ;;
*"unpack --identity-stdin"*) cat > "$CALLS.key" ;;
*"take-backup"*) cat > /dev/null ;;
esac
exit 0
"""
OLD = [f"agentzaaheen-backup-2026-01-0{day}-033000.age" for day in range(1, 4)]


def write_tool(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    """A copy of the deploy scripts, an installed-looking folder, a backup folder and a pretend docker."""
    for script in ("common.sh", "backup.sh", "restore.sh", "test-restore.sh"):
        shutil.copy(DEPLOY / script, tmp_path / script)
    (tmp_path / "bin").mkdir()
    write_tool(tmp_path / "bin" / "docker", FAKE_DOCKER)
    (tmp_path / ".env").write_text("COMPOSE_PROJECT_NAME=agentzaaheen\n", encoding="utf-8", newline="\n")
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "db_password").write_text("made-up\n", encoding="utf-8")
    (tmp_path / "backups").mkdir()
    return tmp_path


def run(
    bundle: Path, script: str, *args: str, env: dict[str, str] | None = None
) -> tuple[int, str, list[str]]:
    assert BASH is not None
    line = f'PATH="$PWD/bin:/usr/bin:/bin"; CALLS="$PWD/calls"; export CALLS; exec bash ./{script} "$@"'
    done = subprocess.run(  # noqa: S603  # a fixed bash, a fixed script; the args are made up here
        [BASH, "-c", line, "test", *args],
        cwd=bundle,
        env={**os.environ, "AGENTZAAHEEN_HEALTH_WAIT_S": "6", **(env or {})},
        stdin=subprocess.DEVNULL,  # no terminal: as from a timer
        capture_output=True,
        text=True,
        check=False,
    )
    calls_file = bundle / "calls"
    calls = calls_file.read_text(encoding="utf-8").splitlines() if calls_file.exists() else []
    return done.returncode, done.stdout + done.stderr, calls


def log_of(bundle: Path) -> str:
    return (bundle / "backups" / "agentzaaheen-backup.log").read_text(encoding="utf-8")


def saved(bundle: Path) -> list[str]:
    return sorted(p.name for p in (bundle / "backups").glob("agentzaaheen-backup-2*.age"))


# ---- backup.sh --------------------------------------------------------------------------------------


def test_a_nightly_backup_with_a_public_key_needs_no_one_and_says_ok(bundle: Path) -> None:
    says = "offsite: no off-box copy is set up (config/offsite.yaml is not there)"
    code, out, calls = run(bundle, "backup.sh", "backups", env={"OFFSITE_SAYS": says})
    assert code == 0, out
    assert len(saved(bundle)) == 1
    pack = next(c for c in calls if "bundle_backup pack" in c)
    assert " exec -T app " in pack  # no terminal asked for
    assert "--schema 55" in pack
    assert any("bundle_offsite upload " + saved(bundle)[0] in c for c in calls)
    log = log_of(bundle)
    assert "backup ok: saved" in log
    assert "locked to the public key" in log
    assert "Next: nothing to do" in log
    assert "no off-box copy is set up" in log  # the copy's own words are kept too
    assert "FAILED" not in log
    assert not any("prune-plan" in c for c in calls)  # only with --prune


def test_without_a_public_key_and_no_one_to_type_nothing_is_saved_and_the_log_says_why(bundle: Path) -> None:
    code, out, calls = run(bundle, "backup.sh", "backups", env={"MODE": "passphrase"})
    assert code == 1
    assert "no one is here to type a passphrase" in out
    assert not any("pg_dump" in c for c in calls)
    assert saved(bundle) == []
    log = log_of(bundle)
    assert "backup-recipient.txt" in log
    assert "backup FAILED: no new backup was saved" in log
    assert "Next:" in log


def test_a_failed_database_copy_is_a_failed_backup(bundle: Path) -> None:
    code, out, _ = run(bundle, "backup.sh", "backups", env={"DUMP_EXIT": "1"})
    assert code == 1
    assert "the database could not be copied" in out
    assert "backup FAILED" in log_of(bundle)
    assert saved(bundle) == []


def test_a_failed_upload_keeps_the_backup_and_ends_with_an_error(bundle: Path) -> None:
    env = {"OFFSITE_EXIT": "1", "OFFSITE_SAYS": "offsite: off-box copy FAILED: the store answered 403"}
    code, _, _ = run(bundle, "backup.sh", "backups", env=env)
    assert code == 1  # so the timer shows it
    assert len(saved(bundle)) == 1
    log = log_of(bundle)
    assert "backup ok" in log
    assert "the store answered 403" in log
    assert "upload FAILED: the backup is saved in backups" in log
    assert "backup FAILED" not in log


def pings(calls: list[str]) -> list[str]:
    return [c.rsplit(" ", 1)[-1] for c in calls if "tools.bundle_ping" in c]


def test_a_good_backup_tells_the_alert_ping_it_began_and_ended_well(bundle: Path) -> None:
    code, out, calls = run(bundle, "backup.sh", "backups")
    assert code == 0, out
    assert pings(calls) == ["start", "success"]
    started = next(i for i, c in enumerate(calls) if "bundle_ping start" in c)
    assert started < next(i for i, c in enumerate(calls) if "pg_dump" in c)
    assert all(" exec -T app " in c for c in calls if "bundle_ping" in c)  # never needs a terminal
    log = log_of(bundle)
    assert "alert ping: pretend start" in log  # the tool's own words are kept in the log
    assert "alert ping: pretend success" in log


@pytest.mark.parametrize(
    "env",
    [{"DUMP_EXIT": "1"}, {"OFFSITE_EXIT": "1"}, {"MODE": "passphrase"}],
    ids=["no-database-copy", "no-upload", "no-one-to-type"],
)
def test_any_failure_tells_the_alert_ping_it_failed(bundle: Path, env: dict[str, str]) -> None:
    code, _, calls = run(bundle, "backup.sh", "backups", env=env)
    assert code == 1
    assert pings(calls) == ["start", "fail"]
    assert "alert ping: pretend fail" in log_of(bundle)


def test_a_ping_that_fails_does_not_fail_the_backup(bundle: Path) -> None:
    code, out, calls = run(bundle, "backup.sh", "backups", env={"PING_EXIT": "1"})
    assert code == 0, out
    assert pings(calls) == ["start", "success"]
    assert "backup ok" in log_of(bundle)


def test_when_the_app_is_not_running_no_ping_is_tried_and_the_log_says_who_alerts(bundle: Path) -> None:
    code, out, calls = run(bundle, "backup.sh", "backups", env={"APP_DOWN": "1"})
    assert code == 1
    assert "Agent Zaaheen is not running" in out
    assert pings(calls) == []
    assert "Healthchecks alerts you by itself when no 'backup ok' arrives in time" in log_of(bundle)


def test_prune_removes_only_the_backups_the_plan_names(bundle: Path) -> None:
    for name in [*OLD, "notes.txt"]:
        (bundle / "backups" / name).write_text("x", encoding="utf-8")
    plan = "\n".join([OLD[0], OLD[1], "../outside.age", "notes.txt", "agentzaaheen-backup.log"])
    (bundle / "outside.age").write_text("x", encoding="utf-8")
    code, out, _ = run(bundle, "backup.sh", "backups", "--prune", env={"PRUNE_PLAN": plan})
    assert code == 0, out
    left = sorted(p.name for p in (bundle / "backups").iterdir())
    assert OLD[0] not in left
    assert OLD[1] not in left
    assert OLD[2] in left
    assert "notes.txt" in left
    assert (bundle / "outside.age").exists()  # never a path
    listed = (bundle / "calls.plan").read_text(encoding="utf-8").split()
    assert sorted(listed) == sorted([*OLD, *saved(bundle)[-1:]])  # only backups' names are asked about
    assert (
        "pruned: removed 2 old backups from backups, because the rule keeps 7 daily, 4 weekly and 6 monthly:"
        f" {OLD[0]} {OLD[1]}" in log_of(bundle)
    )


def test_prune_with_nothing_to_remove_says_so(bundle: Path) -> None:
    code, _, _ = run(bundle, "backup.sh", "backups", "--prune")
    assert code == 0
    assert "pruned: nothing to remove" in log_of(bundle)


def test_an_unknown_option_is_refused(bundle: Path) -> None:
    code, out, calls = run(bundle, "backup.sh", "backups", "--everything")
    assert code == 1
    assert "unknown option '--everything'" in out
    assert calls == []


# ---- restore.sh -------------------------------------------------------------------------------------


def test_a_restore_with_the_private_key_pipes_it_in_and_needs_no_terminal(bundle: Path) -> None:
    (bundle / "backups" / OLD[0]).write_text("sealed", encoding="utf-8")
    (bundle / "key.txt").write_text("AGE-SECRET-KEY-1MADEUPHERE\n", encoding="utf-8")
    code, out, calls = run(
        bundle, "restore.sh", f"backups/{OLD[0]}", "--identity", "key.txt", env={"AGENTZAAHEEN_YES": "1"}
    )
    assert code == 0, out
    assert (bundle / "calls.key").read_text(encoding="utf-8") == "AGE-SECRET-KEY-1MADEUPHERE\n"
    unpack = next(c for c in calls if "bundle_backup unpack" in c)
    assert " exec -T app " in unpack
    assert "key.txt" not in " ".join(calls)  # the key file's name (and so the file) never reaches docker
    assert "restored" in out


@pytest.mark.parametrize(
    ("args", "why"),
    [
        (["--identity"], "--identity needs the private key file"),
        (["--identity", "no-such-key.txt"], "cannot be read"),
        (["--everything"], "unknown option '--everything'"),
        ([], "run this in a terminal"),
    ],
)
def test_a_restore_that_cannot_open_the_backup_stops_before_anything(
    bundle: Path, args: list[str], why: str
) -> None:
    (bundle / "backups" / OLD[0]).write_text("sealed", encoding="utf-8")
    code, out, calls = run(bundle, "restore.sh", f"backups/{OLD[0]}", *args)
    assert code == 1
    assert why in out
    assert calls == []


# ---- test-restore.sh --------------------------------------------------------------------------------


def test_the_test_restore_works_only_on_a_throwaway_copy_and_removes_it(bundle: Path) -> None:
    for name in OLD:
        (bundle / "backups" / name).write_text("sealed", encoding="utf-8")
    (bundle / "key.txt").write_text("AGE-SECRET-KEY-1MADEUPHERE\n", encoding="utf-8")
    code, out, calls = run(bundle, "test-restore.sh", "backups", "--identity", "key.txt")
    assert code == 0, out
    compose = [c for c in calls if c.startswith("docker compose") and c != "docker compose version"]
    live = [c for c in compose if "-p agentzaaheen-restore-test" not in c]
    # The only call to the live install reads its database version; nothing else goes there.
    assert len(live) == 1
    assert "-p agentzaaheen " in live[0]
    assert "SELECT max(version)" in live[0]
    assert any("down --volumes" in c and "-p agentzaaheen-restore-test" in c for c in compose)
    assert any("take-backup" in c for c in compose)  # restore.sh ran, against the copy
    assert "docker image tag agentzaaheen-app:current agentzaaheen-restore-test-app:current" in calls
    assert calls[-1] == "docker image rm agentzaaheen-restore-test-app:current"
    assert f"testing backups/{OLD[2]}" in out  # the newest backup in the folder
    log = log_of(bundle)
    assert "test restore PASSED" in log
    assert "database is at version 55 (the same as the live install)" in log


@pytest.mark.parametrize(
    ("copy_schema", "why"),
    [
        ("", "the restored database's version could not be read"),
        ("54", "the restored database is at version 54, the live one at 55: it was not brought up to date"),
    ],
)
def test_a_test_restore_whose_database_is_not_right_fails(bundle: Path, copy_schema: str, why: str) -> None:
    (bundle / "backups" / OLD[0]).write_text("sealed", encoding="utf-8")
    (bundle / "key.txt").write_text("AGE-SECRET-KEY-1MADEUPHERE\n", encoding="utf-8")
    env = {"COPY_SCHEMA": copy_schema}
    code, _, _ = run(bundle, "test-restore.sh", "backups", "--identity", "key.txt", env=env)
    assert code == 1
    log = log_of(bundle)
    assert why in log
    assert "test restore FAILED" in log
    assert "removing the throwaway copy" in log


@pytest.mark.parametrize(
    ("args", "env", "why"),
    [
        ([], {}, "say which backup"),
        (["backups"], {}, "there is no backup"),
        (["backups/none.age"], {}, "there is no file"),
        (["{old}"], {"AGENTZAAHEEN_TEST_PORT": "8765"}, "is the live install's"),
        (["{old}"], {"IMAGE_EXIT": "1"}, "Run ./install.sh first"),
    ],
)
def test_a_test_restore_that_cannot_start_touches_nothing(
    bundle: Path, args: list[str], env: dict[str, str], why: str
) -> None:
    old = f"backups/{OLD[0]}"
    if args == ["{old}"]:
        (bundle / old).write_text("sealed", encoding="utf-8")
        args = [old]
    code, out, calls = run(bundle, "test-restore.sh", *args, env=env)
    assert code == 1
    assert why in out
    assert not any(c.startswith("docker compose") and c != "docker compose version" for c in calls)
