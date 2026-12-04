"""Why the Folder Bridge refused something, as codes and plain-English sentences (ADR-SEC-012).

Every refusal is a :class:`Refusal` carrying one :class:`BridgeCode`. A code names
the kind of refusal only, never the file: it is safe to log and to show anywhere.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum


class BridgeCode(StrEnum):
    """The reasons the bridge says no (ADR-SEC-012 lists the main ones)."""

    OUTSIDE_FOLDER = "bridge.outside_folder"
    REPARSE_OUTSIDE = "bridge.reparse_outside"
    BLOCKED_NAME = "bridge.blocked_name"
    SECRET_IN_FILE = "bridge.secret_in_file"  # noqa: S105  # nosec B105  # a refusal code, not a secret
    ADS = "bridge.ads"
    DEVICE_PATH = "bridge.device_path"
    RESERVED_NAME = "bridge.reserved_name"
    BAD_NAME = "bridge.bad_name"
    PARENT_PART = "bridge.parent_part"
    NOT_RELATIVE = "bridge.not_relative"
    NOT_ABSOLUTE = "bridge.not_absolute"
    TOO_LONG = "bridge.too_long"
    TOO_DEEP = "bridge.too_deep"
    TOO_MANY_FILES = "bridge.too_many_files"
    TOO_BIG = "bridge.too_big"
    BINARY = "bridge.binary"
    ONLINE_ONLY = "bridge.online_only"
    NOT_FOUND = "bridge.not_found"
    NOT_A_FILE = "bridge.not_a_file"
    NOT_A_FOLDER = "bridge.not_a_folder"
    LINK_LOOP = "bridge.link_loop"
    CHANGED_WHILE_READING = "bridge.changed_while_reading"
    UNREADABLE = "bridge.unreadable"
    FOLDER_REFUSED = "bridge.folder_refused"
    MODE_NOT_BUILT = "bridge.mode_not_built"
    BAD_QUERY = "bridge.bad_query"
    FOLDER_MOVED = "bridge.folder_moved"


@dataclass(frozen=True)
class Refusal:
    """The bridge said no, and why (a code, never the file's name or text)."""

    code: BridgeCode


SENTENCES: Mapping[BridgeCode, str] = {
    BridgeCode.OUTSIDE_FOLDER: "The path is outside the folder you picked, so it was not read.",
    BridgeCode.REPARSE_OUTSIDE: (
        "A shortcut or junction inside the folder leads outside it, so it was not followed."
    ),
    BridgeCode.BLOCKED_NAME: "The name looks like a secret, a key or private data, so it is blocked.",
    BridgeCode.SECRET_IN_FILE: (
        "The file holds something that looks like a key, token or password, so it was not read."
    ),
    BridgeCode.ADS: "The path names a hidden part of a file (a Windows data stream), which is never read.",
    BridgeCode.DEVICE_PATH: "The path is a device, long-path or network form, which is never read.",
    BridgeCode.RESERVED_NAME: (
        "The name is one Windows keeps for devices (such as CON or NUL), so it is not read."
    ),
    BridgeCode.BAD_NAME: "The name ends in a dot or a space, or holds a hidden character, so it is not read.",
    BridgeCode.PARENT_PART: "The path tries to step up out of the folder with '..', so it is not read.",
    BridgeCode.NOT_RELATIVE: "Only a path inside the folder may be asked for, not a full path.",
    BridgeCode.NOT_ABSOLUTE: "A folder to connect must be given as a full path, such as C:\\Work\\Project.",
    BridgeCode.TOO_LONG: "The path is longer than 260 characters, so it is not read.",
    BridgeCode.TOO_DEEP: "The path is more than 12 folders deep, so it is not read.",
    BridgeCode.TOO_MANY_FILES: "The folder holds more than 20,000 files; the rest were not looked at.",
    BridgeCode.TOO_BIG: "The file is bigger than 1 MB, so it is not read.",
    BridgeCode.BINARY: "The file is not plain text (a picture, a program or similar), so it is not read.",
    BridgeCode.ONLINE_ONLY: (
        "The file is kept online only (for example in OneDrive), so it is not downloaded."
    ),
    BridgeCode.NOT_FOUND: "There is no such file or folder.",
    BridgeCode.NOT_A_FILE: "That is not a plain file.",
    BridgeCode.NOT_A_FOLDER: "That is not a folder.",
    BridgeCode.LINK_LOOP: "Shortcuts or junctions lead round in a loop, so it was not followed.",
    BridgeCode.CHANGED_WHILE_READING: (
        "The file changed into something else while it was being opened, so it was not read."
    ),
    BridgeCode.UNREADABLE: "Windows would not let the file be read.",
    BridgeCode.FOLDER_REFUSED: (
        "That folder cannot be connected: a whole drive, your home folder or a system folder."
    ),
    BridgeCode.MODE_NOT_BUILT: "That setting is not built yet; only Off and Local only work today.",
    BridgeCode.BAD_QUERY: "The search needs one to ten plain words.",
    BridgeCode.FOLDER_MOVED: (
        "The folder's path now leads somewhere else than the folder you signed for (moved, renamed or "
        "replaced by a shortcut), so it was not read. Disconnect it and connect it again."
    ),
}
