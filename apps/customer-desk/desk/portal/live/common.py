"""What the live business's routes share: its address, bounded bodies, and the owner's yes."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from desk.portal import yes
from desk.portal.samples import LIVE
from desk.store import Tx
from desk.words import cleaned

HERE = f"/api/workspaces/{LIVE}"
type Json = dict[str, Any]
Id = Annotated[str, Field(max_length=64)]


class Body(BaseModel):
    """A bounded body: nothing it does not name is taken."""

    model_config = ConfigDict(extra="forbid")


class Empty(Body):
    """A body with nothing in it."""


class No(Body):
    """A no, and why, if the owner wants to say: the agents learn from it."""

    reason: str | None = Field(default=None, max_length=500)

    @property
    def why(self) -> str | None:
        """The reason in plain characters, or ``None``."""
        return cleaned(self.reason or "").strip() or None


class Credential(Body):
    """The page's answer to the yes dialog."""

    demo: bool = True
    challenge: str = Field(max_length=100)


class Signed(Body):
    """A step that may need the owner's yes; without it the page is told to ask."""

    credential: Credential | None = None


def options(  # noqa: PLR0913  # each names one part of the yes
    tx: Tx, desk_id: str, now: datetime, *, action: str, about: object, says: str
) -> Json:
    """The options for the yes dialog, as the page reads them."""
    return {"options": yes.ask(tx, desk_id, now, action=action, about=about, says=says)}


def signed(  # noqa: PLR0913  # each names one part of the yes
    tx: Tx,
    desk_id: str,
    now: datetime,
    *,
    action: str,
    about: object,
    credential: Credential | None,
    failed: str,
) -> None:
    """Take the yes for exactly this. ``failed``: the page's own code for one that does not fit."""
    given = None if credential is None else credential.model_dump()
    try:
        yes.check(tx, desk_id, now, action=action, about=about, credential=given)
    except HTTPException as exc:
        if exc.detail == "yes.refused":
            raise HTTPException(403, failed) from None
        raise
