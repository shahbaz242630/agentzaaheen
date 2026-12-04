r"""Which paths the Folder Bridge may touch: inside a picked folder, on the real path (ADR-SEC-012).

Two steps, every time:

1. **Before any lookup**, the asked-for path is judged as text: device and
   long-path forms (``\\?\``, ``\\.\``, ``\??\``), network paths, a drive
   or a leading slash (only paths *inside* the folder may be asked for), a ``:``
   (a hidden Windows data stream), reserved device names (``CON``, ``NUL``,
   ``COM1`` ... with any extension), names ending in a dot or a space, ``..``,
   hidden control characters and more than 260 characters are refused.
2. **Then the real path** is found with ``os.path.realpath(strict=True)``, which
   follows symlinks, junctions and other reparse points and turns 8.3 short
   names into long ones. It must sit inside the folder's own real path,
   compared part by part with ``os.path.normcase`` (Windows ignores case), never
   as a plain string prefix (``C:\Work-old`` is not inside ``C:\Work``).

Both steps use ``\`` and ``/`` alike as separators, on every system.
"""

from __future__ import annotations

import os
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path

from agentzaaheen.core.bridge.codes import BridgeCode, Refusal
from agentzaaheen.core.bridge.deny import DenyList

MAX_PATH_CHARS = 260
MAX_DEPTH = 12
_DEVICE_STARTS = ("\\\\?\\", "\\\\.\\", "\\??\\")
_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"COM{n}" for n in "0123456789\u00b9\u00b2\u00b3"}
    | {f"LPT{n}" for n in "0123456789\u00b9\u00b2\u00b3"}
)
_LOOP_ERRNOS = frozenset({40, 62})  # ELOOP on Linux and macOS
_LOOP_WINERRORS = frozenset({1921})  # ERROR_CANT_RESOLVE_FILENAME (a reparse loop)


def _hidden_char(text: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in text)


def _parts(text: str) -> list[str]:
    return [p for p in text.replace("/", "\\").split("\\") if p not in {"", "."}]


def name_code(name: str) -> BridgeCode | None:
    """What is wrong with one path part as a name, or ``None`` if it may be looked up."""
    if _hidden_char(name):
        return BridgeCode.BAD_NAME
    if name == "..":
        return BridgeCode.PARENT_PART
    if ":" in name:
        return BridgeCode.ADS
    if name.endswith((".", " ")):
        return BridgeCode.BAD_NAME
    stem = name.split(".", 1)[0].rstrip(" ").upper()
    if stem in _RESERVED:
        return BridgeCode.RESERVED_NAME
    return None


def relative_code(relative: str) -> BridgeCode | None:  # noqa: PLR0911  # one return per rule
    """What is wrong with a path asked for inside a folder, judged as text before any lookup."""
    if _hidden_char(relative):
        return BridgeCode.BAD_NAME
    if len(relative) > MAX_PATH_CHARS:
        return BridgeCode.TOO_LONG
    text = relative.replace("/", "\\")
    if text.startswith(_DEVICE_STARTS) or text.startswith("\\\\"):
        return BridgeCode.DEVICE_PATH
    if text.startswith("\\") or (len(text) >= 2 and text[1] == ":" and text[0].isalpha()):
        return BridgeCode.NOT_RELATIVE
    parts = _parts(text)
    if len(parts) > MAX_DEPTH:
        return BridgeCode.TOO_DEEP
    for part in parts:
        code = name_code(part)
        if code is not None:
            return code
    return None


def _same_or_inside(root: str, path: str) -> bool:
    """Whether ``path`` is ``root`` or inside it, on whole parts, ignoring case where the system does."""
    root_parts = Path(os.path.normcase(root)).parts
    path_parts = Path(os.path.normcase(path)).parts
    return path_parts[: len(root_parts)] == root_parts


def _realpath(path: str) -> str | Refusal:
    try:
        return os.path.realpath(path, strict=True)
    except FileNotFoundError:
        return Refusal(BridgeCode.NOT_FOUND)
    except OSError as exc:
        if exc.errno in _LOOP_ERRNOS or getattr(exc, "winerror", None) in _LOOP_WINERRORS:
            return Refusal(BridgeCode.LINK_LOOP)
        return Refusal(BridgeCode.UNREADABLE)


def is_drive_root(path: str) -> bool:
    """Whether ``path`` is a whole drive (such as drive C) or the system's root (``/``)."""
    return Path(path).parent == Path(path)


def system_places(env: Mapping[str, str], home: Path) -> tuple[Path, ...]:
    """Folders that may never be connected, nor anything inside them: the system's and programs' own."""
    places = [home / "AppData"]
    for name in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData"):
        if env.get(name):
            places.append(Path(env[name]))
    if os.name == "nt":
        places += [Path("C:\\Windows"), Path("C:\\Program Files"), Path("C:\\ProgramData")]
    else:
        places += [Path(p) for p in ("/etc", "/usr", "/bin", "/sbin", "/boot", "/dev", "/proc", "/sys")]
        places.append(Path("/var"))
    return tuple(places)


def _sensitive(real: str) -> bool:
    """Whether the folder itself, or one it sits in, is blocked (``.ssh``, ``.aws``, ``secrets`` ...)."""
    _drive, rest = os.path.splitdrive(real)
    parts = [p for p in rest.replace("\\", "/").split("/") if p]
    # A made-up child: every real part is then judged as a folder above a file, as the deny-list does.
    return bool(parts) and DenyList().blocked("/".join([*parts, "placeholder.txt"]))


@dataclass(frozen=True)
class FolderRoot:
    """A folder the Chairman picked, as its real path. Make one with :meth:`pick`."""

    path: str

    @classmethod
    def pick(  # noqa: PLR0911  # one return per rule
        cls, raw: str, *, home: Path, refused: Collection[Path]
    ) -> FolderRoot | Refusal:
        """The folder at ``raw`` (a full path), or why it cannot be connected.

        A drive root, the home folder or any folder above it, and ``refused``
        (:func:`system_places`) or anything inside them are refused.
        """
        if _hidden_char(raw):
            return Refusal(BridgeCode.BAD_NAME)
        text = raw.replace("/", "\\") if os.name == "nt" else raw
        if text.startswith(_DEVICE_STARTS) or text.startswith("\\\\"):
            return Refusal(BridgeCode.DEVICE_PATH)
        if not os.path.isabs(raw):
            return Refusal(BridgeCode.NOT_ABSOLUTE)
        _drive, rest = os.path.splitdrive(raw)
        if ":" in rest:
            return Refusal(BridgeCode.ADS)
        if len(raw) > MAX_PATH_CHARS:
            return Refusal(BridgeCode.TOO_LONG)
        real = _realpath(raw)
        if isinstance(real, Refusal):
            return real
        if len(real) > MAX_PATH_CHARS:  # a short path or a junction can lead to a longer real one
            return Refusal(BridgeCode.TOO_LONG)
        if not os.path.isdir(real):
            return Refusal(BridgeCode.NOT_A_FOLDER)
        if _sensitive(real):
            return Refusal(BridgeCode.FOLDER_REFUSED)
        if cls._refused(real, home, refused):
            return Refusal(BridgeCode.FOLDER_REFUSED)
        return cls(real)

    @staticmethod
    def _refused(real: str, home: Path, refused: Collection[Path]) -> bool:
        if is_drive_root(real):
            return True
        home_real = os.path.realpath(home)
        if _same_or_inside(real, home_real):  # the home folder, or a folder holding it
            return True
        return any(_same_or_inside(os.path.realpath(place), real) for place in refused)

    def resolve(self, relative: str) -> str | Refusal:
        """The real path of ``relative`` inside this folder, or why it may not be touched."""
        code = relative_code(relative)
        if code is not None:
            return Refusal(code)
        asked = os.path.join(self.path, *_parts(relative))
        real = _realpath(asked)
        if isinstance(real, Refusal):
            return real
        if not _same_or_inside(self.path, real):
            # The asked-for text stayed inside (step 1), so a link or junction on the way led out.
            return Refusal(BridgeCode.REPARSE_OUTSIDE)
        return real

    def relative_name(self, real: str) -> str:
        """The long name of ``real`` inside this folder, parts joined by ``/`` ("" for the folder)."""
        root_parts = Path(self.path).parts
        return "/".join(Path(real).parts[len(root_parts) :])

    def depth(self, real: str) -> int:
        """How many parts ``real`` sits below this folder."""
        return len(Path(real).parts) - len(Path(self.path).parts)
