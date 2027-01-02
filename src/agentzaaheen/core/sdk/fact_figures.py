"""The figures in a fact's quotes that the Board's own version of a result may use (2 Jan 2027).

A quote is someone else's words, so its figures count for nothing: a pull request called "We have 9999
users" must never give a result its 9999. Two kinds of figure stand inside a quote and are safe all the same:

- **What code wrote beside a number.** A card's detail ("of 6.4 GB", "of 50,000 checks; target 99.50%") is
  quoted because some details hold a branch's name. Those made by code have a few fixed shapes, each taken
  only when the **whole** quote has it, beside a number that was read. A branch's name holds no space, and
  the one detail with a branch ends in other words, so nobody can write one of these shapes.
- **A version in a pull request's title** ("from 2.3.1 to 2.3.4"): three or four short numbers with dots. It
  is no amount, share, price or count, whoever wrote it.

Dates and commit ids need nothing here: code says them in its own words, never in a quote.
"""

from __future__ import annotations

import re

from agentzaaheen.core.sdk.fact_sheet import Fact, Quote, QuoteKind

_N = r"\d[\d,]*(?:\.\d+)?"
_SPAN = r"\d+ h \d+ min"
_BY_CODE = re.compile(
    rf"of {_N} (?:services|addresses|GB)"
    rf"|of {_N} checks; target {_N}%"
    rf"|(?:about {_SPAN} )?of {_SPAN}"
    rf"|spent: failures ran at {_N}x the target's allowance \({_SPAN}\)"
    rf"|(?:First subscription or trial|Subscriptions), last {_N} days"
    r"|\d{2} [A-Z][a-z]{2} \d{4} \(UTC\)"  # when the last payment came
)
_VERSION = re.compile(r"(?<![\w.,])v?(\d{1,3}(?:\.\d{1,3}){2,3})(?![\w,]|\.\d)")
_THOUSANDS = re.compile(r"\d{1,3}(?:\.\d{3})+")  # "1.200.000" is a large number in many countries


def quoted_figures(fact: Fact) -> tuple[str, ...]:
    """The pieces of ``fact``'s quotes whose figures may be used: code's own details, and versions."""
    return tuple(piece for quote in fact.quotes for piece in _pieces(fact, quote))


def _pieces(fact: Fact, quote: Quote) -> list[str]:
    if quote.kind is QuoteKind.DETAIL:
        return [quote.text] if fact.value is not None and _BY_CODE.fullmatch(quote.text) else []
    if quote.kind is QuoteKind.TITLE:
        return [v for v in _VERSION.findall(quote.text) if not _THOUSANDS.fullmatch(v)]
    return []


__all__ = ["quoted_figures"]
