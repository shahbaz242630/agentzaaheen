"""The Folder Bridge: the only code that may touch a folder on the laptop (ADR-040, ADR-SEC-012, F18).

Named tools only (list, read, search, walk for the index); nothing here writes,
deletes, renames or runs anything, and nothing here talks to a network, a model
or a database (an import-linter contract keeps it so). Every answer is a value
or a :class:`Refusal` with a :class:`BridgeCode`.
"""

from __future__ import annotations

from agentzaaheen.core.bridge.codes import SENTENCES, BridgeCode, Refusal
from agentzaaheen.core.bridge.deny import BLOCKED_FOLDERS, BLOCKED_NAMES, DenyList, own_patterns
from agentzaaheen.core.bridge.limits import (
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_LISTED,
    MAX_READ_BYTES,
    text_encoding,
)
from agentzaaheen.core.bridge.outbound import (
    BUILT_SETTINGS,
    FolderSetting,
    FolderState,
    FolderStatus,
    setting_refusal,
)
from agentzaaheen.core.bridge.paths import MAX_DEPTH, MAX_PATH_CHARS, FolderRoot, relative_code, system_places
from agentzaaheen.core.bridge.tools import (
    Entry,
    EntryKind,
    Hit,
    Listing,
    Search,
    TextFile,
    WalkTally,
    list_dir,
    query_words,
    read_text,
    search_words,
    walk_for_index,
)

__all__ = [
    "BLOCKED_FOLDERS",
    "BLOCKED_NAMES",
    "BUILT_SETTINGS",
    "MAX_DEPTH",
    "MAX_FILES",
    "MAX_FILE_BYTES",
    "MAX_LISTED",
    "MAX_PATH_CHARS",
    "MAX_READ_BYTES",
    "SENTENCES",
    "BridgeCode",
    "DenyList",
    "Entry",
    "EntryKind",
    "FolderRoot",
    "FolderSetting",
    "FolderState",
    "FolderStatus",
    "Hit",
    "Listing",
    "Refusal",
    "Search",
    "TextFile",
    "WalkTally",
    "list_dir",
    "own_patterns",
    "query_words",
    "read_text",
    "relative_code",
    "search_words",
    "setting_refusal",
    "system_places",
    "text_encoding",
    "walk_for_index",
]
