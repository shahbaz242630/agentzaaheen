"""Nothing a test run started goes on without it, and it sees when the command above it is gone.

Real processes, small ones: each only waits. All of them end by themselves after a minute, whatever happens.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from tools import run_owner
from tools.run_owner import Owner

ROOT = Path(__file__).resolve().parents[2]
WAIT = "import time; time.sleep(60)"
# Starts one that waits, tied to itself, says its number, then waits too.
TIED = f"""
import subprocess, sys, time
from tools import run_owner
print(run_owner.tie_children(), flush=True)
tie = None if sys.platform == "win32" else run_owner.end_with_parent
child = subprocess.Popen([sys.executable, "-c", {WAIT!r}], preexec_fn=tie)
print(child.pid, flush=True)
time.sleep(60)
"""


def _start(code: str) -> subprocess.Popen[str]:
    argv = [sys.executable, "-c", code]
    return subprocess.Popen(argv, cwd=ROOT, stdout=subprocess.PIPE, text=True)  # noqa: S603


def _within(seconds: float, true: Callable[[], bool]) -> bool:
    end = time.monotonic() + seconds
    while not true() and time.monotonic() < end:
        time.sleep(0.05)
    return true()


def test_a_killed_run_takes_what_it_started_with_it() -> None:
    with _start(TIED) as run:
        assert run.stdout is not None
        try:
            assert run.stdout.readline().strip() == "True"
            child = int(run.stdout.readline())
            assert run_owner._born(child) is not None
        finally:
            run.kill()  # no clean-up of its own runs
    assert _within(20, lambda: run_owner._born(child) is None)


@pytest.mark.parametrize("code", [0, 3])
def test_the_tie_does_not_change_how_a_run_ends(code: int) -> None:
    ends = f"import sys; from tools import run_owner; run_owner.tie_children(); sys.exit({code})"
    ended = subprocess.run([sys.executable, "-c", ends], cwd=ROOT, check=False)  # noqa: S603
    assert ended.returncode == code


def test_the_owner_is_gone_once_a_command_above_has_ended() -> None:
    with _start(WAIT) as command:
        born = run_owner._born(command.pid)
        assert born is not None
        owner = Owner(((command.pid, born),))
        assert not owner.gone()
        assert Owner(((command.pid, born - 1),)).gone()  # the same number, but another program
        command.kill()
    assert _within(20, owner.gone)
    assert not Owner(()).gone()


def test_this_test_runs_own_commands_are_found_and_still_there() -> None:
    owner = Owner.of(os.getpid())
    assert not owner.gone()
    says = "import os; from tools.run_owner import Owner; print(Owner.of(os.getpid()).above, flush=True)"
    with _start(f"{says}; {WAIT}") as run:
        assert run.stdout is not None
        line = run.stdout.readline()
        run.kill()
    assert f"({os.getpid()}, " in line  # python, started by this python


def _above(
    monkeypatch: pytest.MonkeyPatch, parents: dict[int, tuple[int, str]], born: dict[int, int]
) -> tuple[tuple[int, int], ...]:
    monkeypatch.setattr(run_owner, "_parents", lambda: parents)
    monkeypatch.setattr(run_owner, "_born", born.get)
    return Owner.of(1).above


def test_only_the_commands_are_followed_not_the_window_they_run_in(monkeypatch: pytest.MonkeyPatch) -> None:
    parents = {
        1: (2, "python.exe"),
        2: (3, "uv.exe"),
        3: (4, "SH.EXE"),
        4: (5, "git"),
        5: (6, "python3.12"),
        6: (7, "Terminal.exe"),
        7: (0, "bash"),
    }
    born = {1: 90, 2: 80, 3: 70, 4: 60, 5: 50, 6: 40, 7: 30}
    assert _above(monkeypatch, parents, born) == ((2, 80), (3, 70), (4, 60), (5, 50))


@pytest.mark.parametrize("born", [{1: 90}, {1: 90, 2: 95}, {}], ids=["ended", "number used again", "unknown"])
def test_a_parent_that_is_no_longer_there_is_not_mistaken_for_another(
    monkeypatch: pytest.MonkeyPatch, born: dict[int, int]
) -> None:
    assert _above(monkeypatch, {1: (2, "python"), 2: (0, "bash")}, born) == ()
