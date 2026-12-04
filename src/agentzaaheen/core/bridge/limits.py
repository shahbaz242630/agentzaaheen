"""How much the Folder Bridge reads, and what counts as text (ADR-SEC-012).

Every limit is a plain refusal, never a crash: a file over 1 MB is "too big", a
listing stops at 500 entries and says it was cut, a read returns at most 64 KB of
text, and a folder is looked through to 20,000 files and 12 folders deep.

A file is **text** when its first 8 KB is valid UTF-8 with no NUL byte, or starts
with a UTF-8 or UTF-16 byte-order mark. Anything else (pictures, programs, UTF-32)
counts as binary and is not read.
"""

from __future__ import annotations

import codecs
import os

MAX_FILE_BYTES = 1024 * 1024
MAX_READ_BYTES = 64 * 1024
MAX_LISTED = 500
MAX_FILES = 20_000
MAX_FOLDERS = 20_000  # folders one walk looks into: a tree of empty folders cannot run forever
SNIFF_BYTES = 8 * 1024
# Windows attributes of a file kept online only (OneDrive "files on demand"): reading would download it.
ONLINE_ONLY_ATTRIBUTES = 0x1000 | 0x40000 | 0x400000  # OFFLINE, RECALL_ON_OPEN, RECALL_ON_DATA_ACCESS


def text_encoding(head: bytes) -> str | None:
    """How a file starting with ``head`` is read as text, or ``None`` if it is binary."""
    if head.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return None
    if head.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    if b"\x00" in head:
        return None
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head, final=False)  # a cut last character is fine
    except UnicodeDecodeError:
        return None
    return "utf-8"


def online_only(stat: os.stat_result) -> bool:
    """Whether the file is kept online only (reading it would download it)."""
    return bool(getattr(stat, "st_file_attributes", 0) & ONLINE_ONLY_ATTRIBUTES)


def cut_text(text: str, max_bytes: int = MAX_READ_BYTES) -> tuple[str, bool]:
    """``text`` cut to at most ``max_bytes`` of UTF-8 on a whole character, and whether it was cut."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text, False
    return encoded[:max_bytes].decode("utf-8", errors="ignore"), True
