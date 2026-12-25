"""The owner's yes to one risky step, as the dashboard's passkey steps ask for it.

The real app signs a challenge with a passkey. Here a click answers it, and everything else stays the same:
:func:`ask` makes a challenge for exactly one action on one desk, and :func:`check` takes it once, within
five minutes, for that same action and nothing else.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timedelta

from fastapi import HTTPException

from desk.portal import state
from desk.store import Tx

ASKED = "asked"
MINUTES = 5
MOST = 5  # open at once; the oldest goes


def _digest(action: str, about: object) -> str:
    text = json.dumps([action, about], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def ask(  # noqa: PLR0913  # each names one part of the yes
    tx: Tx, desk_id: str, now: datetime, *, action: str, about: object, says: str
) -> dict[str, str]:
    """The options for the page's dialog. ``about``: all that the yes is for, as JSON."""
    challenge = secrets.token_urlsafe(24)
    open_ = [*(state.read(tx, desk_id, ASKED) or []), [challenge, _digest(action, about), now.isoformat()]]
    state.keep(tx, desk_id, ASKED, open_[-MOST:])
    return {"challenge": challenge, "says": says}


def check(  # noqa: PLR0913  # each names one part of the yes
    tx: Tx, desk_id: str, now: datetime, *, action: str, about: object, credential: object
) -> None:
    """Take the yes, once. Without a credential: ``yes.needs_passkey``, which makes the page ask."""
    if credential is None:
        raise HTTPException(403, "yes.needs_passkey")
    given = credential.get("challenge") if isinstance(credential, dict) else None
    open_ = state.read(tx, desk_id, ASKED) or []
    match = next((one for one in open_ if one[0] == given), None)
    if match is None:
        raise HTTPException(403, "yes.refused")
    fresh = now - datetime.fromisoformat(match[2]) <= timedelta(minutes=MINUTES)
    if match[1] != _digest(action, about) or not fresh:
        raise HTTPException(403, "yes.refused")
    state.keep(tx, desk_id, ASKED, [one for one in open_ if one is not match])
