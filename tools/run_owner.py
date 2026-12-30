"""Tests must not outlive the push that started them.

A stopped ``git push`` leaves what it started running, on Windows as on Linux: killing a shell does not end
the commands below it. The test parts of a stopped push then competed with the next one. Two ties prevent it:

* ``tie_children``: when this process ends, however it ends, everything it started ends with it.
* ``Owner``: the commands above this one (uv, the git hook, git, the shell), noted at the start. Once one of
  them is gone nobody is waiting for the answer any more, and the run should stop itself.

Only processes this run started are ever ended; the ones above it are only looked at.
"""

from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass
from pathlib import Path

# The commands a test run is started through. The first other program above them (a terminal window, an
# editor, GitHub's runner) is where the run's own commands end; it may close or restart as it likes.
COMMANDS = ("python", "pytest", "uv", "git", "sh", "bash", "cmd", "powershell", "pwsh")

# Each system has its own way to ask, and its half can only run there. tests/unit/test_run_owner.py runs both
# halves for real, one on the laptop and one in CI.
if sys.platform == "win32":  # pragma: no cover
    from ctypes import wintypes

    _QUERY = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION
    _SNAPSHOT_PROCESSES = 0x2  # TH32CS_SNAPPROCESS
    _EXTENDED_LIMITS = 9  # JobObjectExtendedLimitInformation
    _KILL_ON_CLOSE = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE

    class _Entry(ctypes.Structure):
        """PROCESSENTRY32W."""

        _fields_ = (
            ("size", wintypes.DWORD),
            ("usage", wintypes.DWORD),
            ("pid", wintypes.DWORD),
            ("heap", ctypes.c_size_t),
            ("module", wintypes.DWORD),
            ("threads", wintypes.DWORD),
            ("parent", wintypes.DWORD),
            ("priority", wintypes.LONG),
            ("flags", wintypes.DWORD),
            ("name", wintypes.WCHAR * 260),
        )

    class _Limits(ctypes.Structure):
        """JOBOBJECT_EXTENDED_LIMIT_INFORMATION; only ``flags`` is used."""

        _fields_ = (
            ("times", ctypes.c_int64 * 2),
            ("flags", wintypes.DWORD),
            ("sizes", ctypes.c_size_t * 2),
            ("processes", wintypes.DWORD),
            ("affinity", ctypes.c_size_t),
            ("classes", wintypes.DWORD * 2),
            ("io", ctypes.c_uint64 * 6),
            ("memory", ctypes.c_size_t * 4),
        )

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    _kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.c_void_p)
    _kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.c_void_p)
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE, *[ctypes.c_void_p] * 4)
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    _kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    )
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)

    def _parents() -> dict[int, tuple[int, str]]:
        """Every process: its parent's number and its program's name."""
        found: dict[int, tuple[int, str]] = {}
        entry = _Entry(size=ctypes.sizeof(_Entry))
        snapshot = _kernel32.CreateToolhelp32Snapshot(_SNAPSHOT_PROCESSES, 0)
        more = _kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            found[entry.pid] = (entry.parent, entry.name)
            more = _kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        _kernel32.CloseHandle(snapshot)
        return found

    def _born(pid: int) -> int | None:
        """When a process started; None when it has ended or is not ours to look at."""
        handle = _kernel32.OpenProcess(_QUERY, False, pid)
        if not handle:
            return None
        born, ended, kernel, user = (ctypes.c_uint64() for _ in range(4))
        read = _kernel32.GetProcessTimes(handle, *map(ctypes.byref, (born, ended, kernel, user)))
        _kernel32.CloseHandle(handle)
        return born.value if read and not ended.value else None

    def tie_children() -> bool:
        """Put this process in a job of its own that ends with it. What it starts from now on is in it too.

        The job's only handle is left open on purpose: Windows closes it when this process ends, killed or
        not, and then ends everything still in the job.
        """
        job = _kernel32.CreateJobObjectW(None, None)
        limits = _Limits(flags=_KILL_ON_CLOSE)
        size = ctypes.sizeof(limits)
        return bool(
            job
            and _kernel32.SetInformationJobObject(job, _EXTENDED_LIMITS, ctypes.byref(limits), size)
            and _kernel32.AssignProcessToJobObject(job, _kernel32.GetCurrentProcess())
        )

    def end_with_parent() -> None:
        """Nothing to do in the child: the parent's job holds it."""

else:  # pragma: no cover
    import signal

    _PARENT_DEATH_SIGNAL = 1  # PR_SET_PDEATHSIG

    def _stat(pid: int) -> tuple[str, list[str]] | None:
        try:
            text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        name, _, rest = text.partition("(")[2].rpartition(")")
        return name, rest.split()

    def _parents() -> dict[int, tuple[int, str]]:
        """Every process: its parent's number and its program's name."""
        pids = [int(path.name) for path in Path("/proc").glob("[0-9]*")]
        return {pid: (int(stat[1][1]), stat[0]) for pid in pids if (stat := _stat(pid)) is not None}

    def _born(pid: int) -> int | None:
        """When a process started; None when it has ended (a zombie has ended too)."""
        stat = _stat(pid)
        return None if stat is None or stat[1][0] in "ZX" else int(stat[1][19])

    def tie_children() -> bool:
        """Nothing to do in the parent: each child asks for itself, with ``end_with_parent``."""
        return True

    def end_with_parent() -> None:
        """Called in a new child before its program starts: the kernel ends it when its parent ends."""
        ctypes.CDLL(None).prctl(_PARENT_DEATH_SIGNAL, signal.SIGKILL)


@dataclass(frozen=True)
class Owner:
    """The commands above this process: each one's number, and when it started (numbers are used again)."""

    above: tuple[tuple[int, int], ...]

    @classmethod
    def of(cls, pid: int) -> Owner:
        """Follow the parents of ``pid`` up through ``COMMANDS``, as far as they are still there."""
        parents, above = _parents(), list[tuple[int, int]]()
        born = _born(pid)
        while born is not None and pid in parents:
            pid = parents[pid][0]
            name = parents.get(pid, (0, ""))[1].lower().removesuffix(".exe")
            started = _born(pid)
            # A "parent" younger than its child is another program that was given an ended one's number.
            if started is None or started > born or not _is_command(name):
                break
            above.append((pid, started))
            born = started
        return cls(tuple(above))

    def gone(self) -> bool:
        """True once any of them has ended."""
        return any(_born(pid) != started for pid, started in self.above)


def _is_command(name: str) -> bool:
    return name in COMMANDS or name.startswith("python")
