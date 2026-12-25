"""No text a visitor can send makes a pattern slow: each reads hostile text in a moment.

A pattern that needs the square of the length takes minutes here instead of milliseconds, so the limit is
wide enough and still certain; only the processor's own time counts, not a busy computer's.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import date
from decimal import Decimal

import pytest

from desk import advice, approvals, chat, checks, columns, files, prices, repository, rules, site_match, words
from tests.customer_desk.live_page import L, drafts, yes
from tests.customer_desk.world import running

SECONDS = 1.5
LENGTH = 40_000
UNITS = (
    "a", "9", "a.", "a-", "1,", "1.", "-", "@", ".", " ", "\n",
    "<", "< ", "(", "{", '{"a":', "price ", "prices",
    "dr", "dr-1", "sat ", "sun ", "now ", "already ", "have ", "www.", "a@", "a@a.", "a.com/", "$1", "1 dh",
    "12:3", "1/2/", "3 may", "pay ", "account ", "i now ", "we've ", "#", "=", "é", "\u0627", "5 ",
)  # fmt: skip
READERS: dict[str, Callable[[str], object]] = {
    "plain_text": words.plain_text,
    "days": words.days_named,
    "weekdays": words.weekdays_named,
    "wrong_weekday": lambda text: words.wrong_weekday(text, date(2026, 12, 24)),
    "loose_days": words.loose_days,
    "orders": words.orders_named,
    "numbers": words.numbers_named,
    "prices": words.prices_named,
    "amounts": words.amounts_named,
    "amount": words.amount,
    "links": words.links_named,
    "items": words.item_words,
    "cleaned": words.cleaned,
    "last_object": words.last_object,
    "money": checks._MONEY_GIVEN.search,
    "said_done": checks._SAID_DONE.search,
    "pays": checks._PAYS.search,
    "markup": checks._MARKUP.search,
    "boast": checks.BOAST.search,
    "serious": rules._SERIOUS.search,
    "wish": chat.asks_for_work,
    "claims": chat._CLAIMS.search,
    "chat_markup": chat._MARKUP.search,
    "markers": chat.without_markers,
    "one_price": prices.read,
    "new_price": lambda text: prices.restyled(text[: prices.MAX_CELL], Decimal(5)),
    "price_number": prices._NUMBER.findall,
    "price_spaced": prices._SPACED.search,
    "price_rate": prices._PERCENT.findall,
    "price_former": prices._FORMER.search,
    "vat": prices.vat_of,
    "vat_in_text": prices.vat_said_of_prices,
    "decimal_commas": lambda text: prices.decimal_commas([text] * 2_000),
    "thing": lambda text: site_match.thing(text, text),
    "thing_token": site_match._TOKEN.findall,
    "thing_larger": site_match._LARGER.findall,
    "address_meant": lambda text: site_match.meant(text, text, {"/shop/a": text}, "/shop/"),
    "address_read": lambda text: site_match.resolved("/shop/", text),
    "columns": lambda text: columns.by_rules(
        columns.table_of(
            [(1, [f"{text[:300]} price"] * 90)] + [(n, [text[:300]] * 90) for n in range(60)], frozenset()
        )
    ),
    "percent": prices.percent,
    "currency": prices.currency_in,
    "number_words": site_match._NUMBER_WORDS.findall,
    "no_price": columns._NO_PRICE.search,
    "file_name": files._NAME.fullmatch,
    "address": repository._ADDRESS.fullmatch,
    "path": repository._PATH.fullmatch,
}


@pytest.mark.parametrize("reader", READERS)
def test_no_hostile_text_is_slow(reader: str) -> None:
    for unit in UNITS:
        for text in ((unit * LENGTH)[:LENGTH], "x" + (unit * LENGTH)[:LENGTH] + "!"):
            started = time.process_time()
            READERS[reader](text)
            took = time.process_time() - started
            assert took < SECONDS, f"{reader} took {took:.1f} s on {unit!r}"


def test_the_bounds_let_nothing_through() -> None:
    """What is longer than a bound is still seen, by this reader or by the one for plain numbers."""
    assert words.links_named("a" * 70 + "@evil.com")
    assert words.links_named(".".join("a" * 12) + ".evil.com")
    assert words.links_named("see https://" + "a" * 500)
    assert words.numbers_named("9" * 40)
    assert words.numbers_named("DR-" + "9" * 40)
    assert any("999" in price for price in words.prices_named("1,2,3,4,5,6,999 dirhams"))
    assert words.prices_named("AED 1,200.50 and 48 dirhams") == {"1200.5", "48"}
    assert words.amounts_named("the wholesale price is 38, or 48 each") == {"38", "48"}


# ---- a correction is worked out while the store is held, so nobody else is served meanwhile

STALL = 0.5
PAIRS = (
    ("a\n", "x\n"), ("a a\n", "a b\n"), ("a b c\n", "x y z\n"), ("a. ", "b. "), ("abab ", "baba "),
    ("a", "b"), ("we send it. ", "we sent it! "), ("\u0627 ", "\u0628\n"), ("9 ", "8\n"), ("<", "\n>"),
)  # fmt: skip


def whole(unit: str, length: int = checks.MAX_REPLY) -> str:
    return (unit * length)[:length]


def busy(work: Callable[[], object]) -> float:
    started = time.process_time()
    work()
    return time.process_time() - started


@pytest.mark.parametrize("pair", PAIRS)
def test_approving_the_longest_changed_reply_holds_nobody_up(pair: tuple[str, str]) -> None:
    """On both ways to an edited reply: the page's own, and the engine's."""
    before, after = (whole(unit) for unit in pair)
    with running() as world:
        me = world.visitor()
        mail = me.desk()["emails"][0]["id"]
        for text in (before, after):
            assert me.post(f"{L}emails/{mail}/reply-draft", {"body": text}).status_code in {200, 422}
        found = drafts(me)
        if found:  # some of these are refused before they are kept
            edit = f"{L}email-drafts/{found[0]['id']}/edit"
            took = busy(lambda: me.post(edit, {"body": after}))
            send = f"{L}email-drafts/{drafts(me)[0]['id']}/send"
            given = {"credential": yes(me, f"{send}/options")}
            assert took + busy(lambda: me.post(send, given)) < STALL
        with world.store.tx() as tx:
            desk_id = tx.one("SELECT id FROM desks")["id"]  # type: ignore[index]  # there is one
            row = tx.one("SELECT * FROM emails WHERE desk_id = ? AND id != ?", desk_id, mail)
            assert row is not None
            other = approvals.propose(tx, desk_id, row, body=before, action=None, label=None, facts=[])
        assert busy(lambda: me.post(f"proposals/{other}/edit", {"body": after})) < STALL
        with world.store.tx() as tx:
            offer = tx.one("SELECT digest FROM proposals WHERE id = ?", other)
            assert offer is not None
        path = f"proposals/{other}/approve"
        assert busy(lambda: me.post(path, {"digest": offer["digest"]})) < STALL


@pytest.mark.parametrize("unit", ["a ", "too ", "a. ", "\u0627", '"', "<", "9"])
def test_the_longest_no_holds_nobody_up(unit: str) -> None:
    with running() as world:
        me = world.visitor()
        mail = me.desk()["emails"][0]["id"]
        me.post(f"{L}emails/{mail}/reply-draft", {"body": "Thank you for writing."})
        path = f"{L}email-drafts/{drafts(me)[0]['id']}/reject"
        assert busy(lambda: me.post(path, {"reason": whole(unit, 500)})) < STALL


def test_a_text_of_very_many_sentences_teaches_none_and_a_changed_one_is_not_new() -> None:
    many = "\n".join(f"This is sentence {'x' * n} of ours." for n in range(advice.MAX_COMPARED + 1))
    assert advice._added(many, f"{many}\nWe put a card in it.") == []
    assert advice._added("Hello.", many) == []
    assert advice._added("We send it to you today.", "We send it to you soon. We put a card in it.") == [
        "We put a card in it."
    ]
    assert advice._added("Hello.", "word " * 41) == []  # longer than a lesson may be
