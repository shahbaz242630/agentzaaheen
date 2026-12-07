"""The name key in use now (white label G24): one holder every leak check reads through.

Before a key is made the list is ``None`` (callers fail closed, as with no list); once one is swapped
in, the very next read uses it, with no restart. An empty list is a real answer, not "no list".
"""

from __future__ import annotations

import asyncio

from agentzaaheen.core.llm_gateway import HeldNames, NameKey, prints_of
from tests.fixtures.name_prints import PRINTER


class Rows:
    def __init__(self, prints: set[tuple[str, bytes]]) -> None:
        self.prints = prints
        self.asked: list[str] = []

    async def made_with(self, key_id: str) -> set[tuple[str, bytes]]:
        self.asked.append(key_id)
        return self.prints


def made_up() -> str:
    return "Zqvv" + "ra Plimbett"  # a made-up name, built at run time


def test_no_key_is_no_list_and_the_store_is_not_asked() -> None:
    rows = Rows(set())
    key = NameKey()
    assert not key.on
    assert key.printer is None
    assert asyncio.run(HeldNames(rows, key).known_names()) is None
    assert rows.asked == []


def test_a_key_swapped_in_counts_at_the_next_read() -> None:
    rows = Rows({(p.kind.value, p.print) for p in prints_of([made_up()], PRINTER)})
    key = NameKey()
    held = HeldNames(rows, key)
    key.use(PRINTER)
    names = asyncio.run(held.known_names())
    assert key.on
    assert names is not None
    assert names.found_in(f"Dear {made_up()}, your order")
    assert rows.asked == [PRINTER.key_id]


def test_an_empty_list_is_a_real_answer_not_no_list() -> None:
    names = asyncio.run(HeldNames(Rows(set()), NameKey(PRINTER)).known_names())
    assert names is not None
    assert len(names) == 0
    assert not names.found_in("Nothing to find here")
