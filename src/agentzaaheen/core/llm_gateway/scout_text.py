"""Model text made safe to keep and show, for the scout's checks."""

from __future__ import annotations

import re

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def plain_text(value: str, limit: int) -> str:
    """Model text made safe to show as plain text: no control characters, trimmed, capped."""
    cleaned = " ".join(_CONTROL.sub(" ", value).split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1].rstrip() + "…"


__all__ = ["plain_text"]
