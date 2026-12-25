"""What a visitor changed on their own desk's samples: small JSON values under a name.

The samples themselves are code and the same for everybody; only the difference is kept, with the desk,
and goes with it.
"""

from __future__ import annotations

import json
from typing import Any

from desk.store import Tx

MAX_CHARS = 20_000


def read(tx: Tx, desk_id: str, name: str) -> Any:  # noqa: ANN401  # JSON
    """The value kept under ``name``; ``None`` when nothing was changed."""
    row = tx.one("SELECT data FROM portal WHERE desk_id = ? AND name = ?", desk_id, name)
    return None if row is None else json.loads(row["data"])


def keep(tx: Tx, desk_id: str, name: str, value: object) -> None:
    """Keep ``value`` under ``name``. Too much is an error of ours: every caller bounds what it keeps."""
    data = json.dumps(value)
    if len(data) > MAX_CHARS:
        raise ValueError(name)
    tx.run("INSERT OR REPLACE INTO portal (desk_id, name, data) VALUES (?, ?, ?)", desk_id, name, data)
