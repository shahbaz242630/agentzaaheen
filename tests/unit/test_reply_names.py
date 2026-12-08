"""Whether an email reply may go by the customer-name list (Chairman, 8 Dec 2026): one place decides.

With no list, an empty list the owner has not confirmed, or any read that fails, every reply is held
(``names`` is ``None``, so the leak check finds ``no_name_list``). A list with names, or an empty one the
owner confirmed for the key in use, lets the check run. Each answer is read fresh.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from agentzaaheen.core.llm_gateway import FixedNames, KnownNames, NameKey
from agentzaaheen.core.policy import reply_names as module
from agentzaaheen.core.policy.reply_names import NoNamesRead, ReplyNamesState, reply_names
from agentzaaheen.core.runner.leak import NO_NAME_LIST, reply_leak_check
from agentzaaheen.core.store import NoNamesRow, Scoped
from agentzaaheen.core.vault import MasterKey, NamePrinter

NOW = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
PRINTER = NamePrinter(MasterKey("names-test", bytes(range(32))))
OWNER_ACTOR = f"user:{uuid4()}"


def made_up() -> str:
    """A made-up customer name, built at run time."""
    return "Qzv" + "ix Brannoque"


class Confirmed:
    """The owner's word, as the store would give it; ``broken`` raises like a database that went away."""

    def __init__(self, row: NoNamesRow | None = None, *, broken: bool = False) -> None:
        self.row = row
        self.broken = broken
        self.reads = 0

    async def confirmed(self) -> NoNamesRow | None:
        self.reads += 1
        if self.broken:
            raise OSError("the database went away")
        return self.row


class Broken:
    async def known_names(self) -> KnownNames:
        raise OSError("the database went away")


class Off:
    async def known_names(self) -> KnownNames | None:
        return None


def judged(source: object, confirmed: Confirmed | None) -> module.ReplyNames:
    return asyncio.run(reply_names(source, confirmed))  # type: ignore[arg-type]


def test_a_list_with_names_is_used_and_the_owners_word_is_not_even_read() -> None:
    word = Confirmed(NoNamesRow(PRINTER.key_id, OWNER_ACTOR, NOW))
    found = judged(FixedNames(KnownNames.of([made_up()], PRINTER)), word)
    assert found.state is ReplyNamesState.READY
    assert not found.held
    assert word.reads == 0
    assert found.names is not None
    assert reply_leak_check([f"Hi {made_up()}"], "someone@example.com", found.names).hits


@pytest.mark.parametrize("source", [None, Off()])
def test_no_list_holds_every_reply(source: object) -> None:
    found = judged(source, Confirmed(NoNamesRow(PRINTER.key_id, OWNER_ACTOR, NOW)))
    assert (found.state, found.held) == (ReplyNamesState.OFF, True)


def test_an_empty_list_holds_every_reply_until_the_owner_confirms() -> None:
    empty = FixedNames(KnownNames.empty())
    for word in (None, Confirmed()):
        found = judged(empty, word)
        assert (found.state, found.held) == (ReplyNamesState.EMPTY, True)
        # Held exactly as with no list: the leak check names no_name_list.
        assert NO_NAME_LIST in reply_leak_check(["Thanks!"], "someone@example.com", found.names).hits

    found = judged(empty, Confirmed(NoNamesRow(PRINTER.key_id, OWNER_ACTOR, NOW)))
    assert (found.state, found.held, found.confirmed_at) == (ReplyNamesState.CONFIRMED_NONE, False, NOW)
    assert found.names is not None
    assert not reply_leak_check(["Thanks!"], "someone@example.com", found.names).hits


def test_any_read_that_fails_holds_every_reply() -> None:
    found = judged(Broken(), Confirmed(NoNamesRow(PRINTER.key_id, OWNER_ACTOR, NOW)))
    assert (found.state, found.held) == (ReplyNamesState.UNREADABLE, True)
    found = judged(FixedNames(KnownNames.empty()), Confirmed(broken=True))
    assert (found.state, found.held) == (ReplyNamesState.UNREADABLE, True)


def test_each_answer_is_read_fresh() -> None:
    word = Confirmed()
    empty = FixedNames(KnownNames.empty())
    assert judged(empty, word).held
    word.row = NoNamesRow(PRINTER.key_id, OWNER_ACTOR, NOW)  # confirmed a moment ago
    assert not judged(empty, word).held
    assert word.reads == 2


class _Rows:
    row: NoNamesRow | None = None

    def __init__(self, scope: Scoped) -> None:
        del scope

    async def get(self) -> NoNamesRow | None:
        return _Rows.row


class _Db:
    def scoped(self, tenant_id: UUID, workspace_id: UUID | None = None) -> Scoped:
        return Scoped(self, tenant_id, workspace_id)  # type: ignore[arg-type]  # never connects


def test_the_owners_word_counts_only_for_the_key_in_use(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "NoNamesRows", _Rows)

    async def database() -> _Db:
        return _Db()

    key = NameKey()
    read = NoNamesRead(database, uuid4(), key)  # type: ignore[arg-type]
    _Rows.row = NoNamesRow(PRINTER.key_id, OWNER_ACTOR, NOW)
    assert asyncio.run(read.confirmed()) is None  # no key yet: nothing to count it for
    key.use(PRINTER)
    assert asyncio.run(read.confirmed()) == _Rows.row
    _Rows.row = NoNamesRow("an-older-key", OWNER_ACTOR, NOW)
    assert asyncio.run(read.confirmed()) is None
    _Rows.row = None
    assert asyncio.run(read.confirmed()) is None
