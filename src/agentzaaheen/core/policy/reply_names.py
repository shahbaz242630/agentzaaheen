"""Whether an email reply may be checked and let through by the customer-name list (Chairman, 8 Dec 2026).

The customer-name check (G24) holds an email reply draft, and refuses its send,
while there is no name list (``no_name_list``). An **empty** list is no better:
the check can catch nothing. So for email replies only, an empty list counts as
no list, unless the owner has said "we have no customer names" (their own
passkey, :meth:`~agentzaaheen.core.policy.name_check.NameCheck.confirm_no_names`).

:func:`reply_names` is the one place this is decided. The email drafts page
(E4) and the email send (E5) both ask it, fresh each time: a name added a
moment ago counts, and so does a confirmation made a moment ago. Any read that
fails holds the reply (fails closed).

The confirmation is tied to the name key it was given for, and it matters only
while the list is empty. Once the list holds a name, the confirmation is moot:
fingerprints are never deleted while the key lasts, so the list cannot become
empty again without a new key, and a new key needs the owner's word again. So
nothing has to clear it on the fill path (the many places that add names stay
as they are, and no race between a fill and a send can leave it stale).

Model calls, custom tools and agents' findings are **not** decided here: they
keep treating an empty list as a list (the Chairman's decision covers email
replies only).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from agentzaaheen.core.llm_gateway import KnownNames, NameKey, NameSource
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Database, NoNamesRow, NoNamesRows


class ReplyNamesState(StrEnum):
    """Where the name list stands for email replies. Safe to log and show."""

    READY = "ready"  # the list holds names: replies are checked against them
    CONFIRMED_NONE = "confirmed_none"  # the list is empty and the owner confirmed there are no customer names
    OFF = "off"  # no name key yet: replies are held
    EMPTY = "empty"  # the key is on but the list is empty and nobody confirmed it: replies are held
    UNREADABLE = "unreadable"  # the list or the confirmation could not be read just now: replies are held


@dataclass(frozen=True)
class ReplyNames:
    """The answer: the list to check replies with, or ``None`` (``held``) when replies must be held."""

    state: ReplyNamesState
    names: KnownNames | None
    confirmed_at: datetime | None = None

    @property
    def held(self) -> bool:
        """Whether every reply is held (the leak check then finds ``no_name_list``)."""
        return self.names is None


class NoNamesConfirmed(Protocol):
    """The owner's word that there are no customer names, read fresh (:class:`NoNamesRead` in real use)."""

    async def confirmed(self) -> NoNamesRow | None:
        """The confirmation for the key in use now, or ``None``; raises when it cannot be read."""
        ...


class NoNamesRead:
    """Reads the owner's confirmation from the database, counting it only for the name key in use now."""

    def __init__(self, database: Callable[[], Awaitable[Database]], tenant_id: UUID, key: NameKey) -> None:
        self._database = database
        self._tenant = tenant_id
        self._key = key

    async def confirmed(self) -> NoNamesRow | None:
        """The confirmation, if the owner gave it for the key in use now (another key's does not count)."""
        printer = self._key.printer
        if printer is None:
            return None
        row = await NoNamesRows((await self._database()).scoped(self._tenant)).get()
        return row if row is not None and row.key_id == printer.key_id else None


async def reply_names(  # noqa: PLR0911  # one return per state
    source: NameSource | None, confirmed: NoNamesConfirmed | None
) -> ReplyNames:
    """The name list an email reply is checked with now, or why every reply is held (see the module text)."""
    log = get_logger("agentzaaheen.email")
    if source is None:
        return ReplyNames(ReplyNamesState.OFF, None)
    try:
        names = await source.known_names()
    except Exception:  # noqa: BLE001  # whatever failed, without the list every reply is held
        say(log, "leak_names_unreadable")
        return ReplyNames(ReplyNamesState.UNREADABLE, None)
    if names is None:
        return ReplyNames(ReplyNamesState.OFF, None)
    if len(names) > 0:
        return ReplyNames(ReplyNamesState.READY, names)
    if confirmed is None:
        say(log, "reply_names_empty", reason=ReplyNamesState.EMPTY.value)
        return ReplyNames(ReplyNamesState.EMPTY, None)
    try:
        row = await confirmed.confirmed()
    except Exception:  # noqa: BLE001  # the owner's word could not be read: hold, as if never given
        say(log, "reply_names_unconfirmable", reason=ReplyNamesState.UNREADABLE.value)
        return ReplyNames(ReplyNamesState.UNREADABLE, None)
    if row is None:
        say(log, "reply_names_empty", reason=ReplyNamesState.EMPTY.value)
        return ReplyNames(ReplyNamesState.EMPTY, None)
    return ReplyNames(ReplyNamesState.CONFIRMED_NONE, names, row.confirmed_at)


__all__ = [
    "NoNamesConfirmed",
    "NoNamesRead",
    "ReplyNames",
    "ReplyNamesState",
    "reply_names",
]
