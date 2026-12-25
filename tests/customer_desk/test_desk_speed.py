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

from desk import chat, checks, columns, files, prices, repository, rules, site_match, words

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
