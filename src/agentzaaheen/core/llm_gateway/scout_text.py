"""Model and repository text made safe to keep and show, for the scout and for the brief agents read."""

from __future__ import annotations

# Control characters (tab and new line stay), and the invisible ones that can hide or reorder words:
# zero-width spaces and joiners, direction marks and overrides, the line and paragraph separators, the BOM.
_INVISIBLE = (
    0xAD,
    *range(0x00, 0x09),
    *range(0x0B, 0x20),
    *range(0x7F, 0xA0),
    0x061C,
    0x180E,
    *range(0x200B, 0x2010),
    *range(0x2028, 0x202F),
    *range(0x2060, 0x2070),
    0xFEFF,
    *range(0xE0000, 0xE0080),
)
_STRIP: dict[int, None] = dict.fromkeys(_INVISIBLE)
_BREAKS = dict.fromkeys((*range(0x20), *range(0x7F, 0xA0), 0x2028, 0x2029), " ")  # they part words


def visible(text: str) -> str:
    """``text`` without the characters nobody sees."""
    return text.translate(_STRIP)


def plain_text(value: str, limit: int) -> str:
    """Text made safe to show on one line: nothing invisible, trimmed, capped."""
    cleaned = " ".join(visible(value.translate(_BREAKS)).split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1].rstrip() + "\u2026"


__all__ = ["plain_text", "visible"]
