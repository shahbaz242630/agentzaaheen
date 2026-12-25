"""What a visitor changed on their own desk's samples: small JSON values under a name.

The samples themselves are code and the same for everybody; only the difference is kept, with the desk,
and goes with it.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import HTTPException

from desk.store import Tx

MAX_BYTES = 60_000  # of one name; every text a route allows fits, whatever its alphabet
MAX_NEW = 55_000  # of one name, with what a visitor adds
FULL = "demo.full"  # the page says it in words (``ui/src/demoWords.ts``)


def read(tx: Tx, desk_id: str, name: str) -> Any:  # noqa: ANN401  # JSON
    """The value kept under ``name``; ``None`` when nothing was changed."""
    row = tx.one("SELECT data FROM portal WHERE desk_id = ? AND name = ?", desk_id, name)
    return None if row is None else json.loads(row["data"])


def _text(value: object) -> str:
    """The value as JSON with its letters as they are: Arabic and emoji take no more room than they need."""
    text = json.dumps(value, ensure_ascii=False)
    try:
        text.encode()
    except UnicodeEncodeError:  # half a sign, which no file can hold as it is
        return json.dumps(value)
    return text


def size(value: object) -> int:
    """The bytes a value takes when it is kept."""
    return len(_text(value).encode())


def keep(tx: Tx, desk_id: str, name: str, value: object, *, new: bool = False) -> None:
    """Keep ``value`` under ``name``. Without room for it: 409 ``demo.full``, and nothing is changed.

    ``new``: something the visitor adds. It is refused a good way before the end, so that what the app notes
    about it later, such as how far a chain is, always finds room.
    """
    data = _text(value)
    if len(data.encode()) > (MAX_NEW if new else MAX_BYTES):
        raise HTTPException(409, FULL)
    tx.run("INSERT OR REPLACE INTO portal (desk_id, name, data) VALUES (?, ?, ?)", desk_id, name, data)
