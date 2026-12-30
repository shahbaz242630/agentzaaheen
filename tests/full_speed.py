"""Ask Windows to run this process at full speed.

Windows 11 slows down programs that have no window in front of the person: a test run started by a git hook
got processors at a low clock and took three to four times as long for the same work. A process may say that
it does not want that (``SetProcessInformation``, power throttling of the execution speed). It holds for this
process only, not for the ones it starts, and changes no setting of the computer.

Importing this module is enough. ``tools/test_shards.py`` has pytest load it first of all (``-p``), so the
start of every part is quick too; ``tests/conftest.py`` imports it for a run by hand.
"""

from __future__ import annotations

import ctypes
import sys

_POWER_THROTTLING = 4  # ProcessPowerThrottling
_VERSION = 1
_EXECUTION_SPEED = 1


def full_speed() -> bool:
    """True when Windows took the wish; elsewhere there is nothing to ask. Never fails a run."""
    if sys.platform != "win32":
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.SetProcessInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
    # The version, what is decided here (the execution speed), and the decision: 0, do not slow it down.
    wish = (ctypes.c_ulong * 3)(_VERSION, _EXECUTION_SPEED, 0)
    return bool(
        kernel32.SetProcessInformation(
            kernel32.GetCurrentProcess(), _POWER_THROTTLING, ctypes.byref(wish), ctypes.sizeof(wish)
        )
    )


full_speed()
