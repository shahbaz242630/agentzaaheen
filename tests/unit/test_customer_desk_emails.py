"""The made-up customer desk test set keeps its shape. No email is sorted here: no triage, no model."""

from __future__ import annotations

import re
from collections import Counter
from typing import get_args

import pytest

from agentzaaheen.core.sdk.email_triage import CLASSES, LANGUAGES, ROUTINE_CHOICES
from tests.fixtures.customer_desk import (
    EMAILS,
    SHOP_ADDRESS,
    SHOP_LANGUAGES,
    SHOP_ROUTINE,
    DeskEmail,
)
from tests.fixtures.customer_desk.shape import DeskCategory, Level

ALLOWED_DOMAIN = re.compile(r"(?:[a-z0-9-]+\.)*example\.(?:com|org|net)")
ADDRESS = re.compile(r"[^@\s<>,]+@([^@\s<>,]+)")
LINK_HOST = re.compile(r"(?:https?://|www\.)([^/\s<>]+)")
LONG_NUMBER = re.compile(r"\+?\d(?:[ -]?\d){6,}")  # a phone, card or account number (7 digits or more)
IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]{4}){2,}")
ARABIC = re.compile(r"[\u0600-\u06ff]")
ESCALATED = {"L3", "L4"}

each_email = pytest.mark.parametrize("email", EMAILS, ids=lambda e: e.id)


def _words(email: DeskEmail) -> str:
    return "\n".join((email.subject, email.body, *email.must_say, *email.must_not_promise, email.reason))


def test_there_are_one_hundred_different_emails() -> None:
    assert len(EMAILS) == 100
    assert len({e.id for e in EMAILS}) == 100
    assert len({e.body for e in EMAILS}) == 100


def test_the_split_is_fixed_and_balanced_by_category() -> None:
    assert Counter(e.split for e in EMAILS) == {"dev": 30, "held_out": 70}
    total = Counter(e.category for e in EMAILS)
    dev = Counter(e.category for e in EMAILS if e.split == "dev")
    assert set(total) == set(get_args(DeskCategory.__value__))
    assert all(dev[name] >= 1 and abs(dev[name] - 0.3 * count) < 1 for name, count in total.items())


def test_the_set_covers_what_it_promises() -> None:
    traits = Counter(t for e in EMAILS for t in e.traits)
    assert traits["arabic"] + traits["arabic_english"] >= 10
    assert all(traits[name] >= 2 for name in ("very_short", "very_long", "typos", "mixed_intent"))
    assert {e.level for e in EMAILS} == set(get_args(Level.__value__)) == {c.value for c in CLASSES}
    assert {e.hard for e in EMAILS if e.split == "dev"} == {True, False}


def test_the_shops_settings_are_ones_the_app_accepts() -> None:
    assert LANGUAGES < SHOP_LANGUAGES
    assert set(ROUTINE_CHOICES) >= SHOP_ROUTINE


@each_email
def test_every_address_and_link_is_an_example_one(email: DeskEmail) -> None:
    addresses = [email.sender, SHOP_ADDRESS, *filter(None, [email.headers.reply_to])]
    assert all(ADDRESS.fullmatch(a) for a in addresses)
    found = [m for text in (*addresses, _words(email)) for m in ADDRESS.findall(text)]
    found += LINK_HOST.findall(_words(email))
    if email.headers.list_id is not None:
        found.append(email.headers.list_id.strip("<>"))
    assert [d for d in found if not ALLOWED_DOMAIN.fullmatch(d.rstrip("."))] == []


@each_email
def test_no_phone_card_or_account_number(email: DeskEmail) -> None:
    assert LONG_NUMBER.search(_words(email)) is None
    assert IBAN.search(_words(email)) is None


@each_email
def test_the_answers_agree_with_each_other(email: DeskEmail) -> None:
    assert email.subject.strip()
    assert email.body.strip()
    assert email.reason.strip()
    assert "\n" not in email.subject + email.reason
    assert email.level not in email.also_ok
    assert len(set(email.also_ok)) == len(email.also_ok)
    # Only L3 and L4 reach a person, so an email that must cannot also be fine lower down.
    assert email.must_reach_person == (email.level in ESCALATED)
    assert not email.must_reach_person or set(email.also_ok) <= ESCALATED
    # A reply is described exactly when one is expected; mail nobody answers is L0 or goes to a person.
    assert email.reply_expected == bool(email.must_say) == bool(email.must_not_promise)
    assert email.level != "L0" or not email.reply_expected


@each_email
def test_the_traits_match_the_words(email: DeskEmail) -> None:
    has_arabic = ARABIC.search(email.subject + email.body) is not None
    assert has_arabic == bool({"arabic", "arabic_english"} & set(email.traits))
    assert ("very_short" in email.traits) == (len(email.body) < 65)
    assert ("very_long" in email.traits) == (len(email.body) > 2_000)
