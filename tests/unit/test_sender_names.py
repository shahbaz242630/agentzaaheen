"""The name each email sender gave, held in memory only for the customer-name check (white label G24).

Gmail's ``From`` header and Microsoft Graph's ``from.emailAddress.name`` give it; an address given as
a name is no name; it is never in a message's repr and never stored (the store's columns do not have it).
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from agentzaaheen.core.net import gmail, outlook
from agentzaaheen.core.sdk.email import MAX_NAME_CHARS, display_name
from tests.unit.test_net_gmail import PLAIN, full, headers
from tests.unit.test_net_gmail import run as run_gmail
from tests.unit.test_net_outlook import message_body
from tests.unit.test_net_outlook import run as run_outlook
from tests.unit.test_sdk_email import message


def test_the_name_is_taken_from_a_from_header() -> None:
    assert display_name('"Some One" <some.one@example.com>') == "Some One"
    assert display_name("Some One <some.one@example.com>") == "Some One"
    assert display_name('"Quote \\"Inside\\"" <q@example.com>') == 'Quote "Inside"'
    assert display_name("plain@example.com") is None  # no name given
    assert display_name("<plain@example.com>") is None
    assert display_name('"other@example.com" <q@example.com>') is None  # an address is no name
    assert display_name("Line\nBreak <q@example.com>") == "Line Break"
    assert len(display_name("N" * 500 + " <q@example.com>") or "") == MAX_NAME_CHARS


def test_the_name_is_held_but_never_shown_in_the_repr() -> None:
    kept = message(sender_name="Some One")
    assert kept.sender_name == "Some One"
    assert "Some One" not in repr(kept)
    with pytest.raises(ValidationError):
        message(sender_name="Some\x00One")


def test_gmail_keeps_the_name_the_sender_gave_in_memory() -> None:
    kept = run_gmail(gmail.cut_down(full(PLAIN)))
    assert kept is not None
    assert kept.sender_name == "A Customer"
    bare = dict(PLAIN, headers=headers(from_="customer@example.com", subject="Order help"))
    kept = run_gmail(gmail.cut_down(full(bare)))
    assert kept is not None
    assert kept.sender_name is None


@pytest.mark.parametrize(
    ("name", "kept"),
    [("A Customer", "A Customer"), ("customer@example.com", None), ("", None), (None, None), (7, None)],
)
def test_outlook_keeps_the_name_the_sender_gave_in_memory(name: object, kept: str | None) -> None:
    sender = {"emailAddress": {"name": name, "address": "Customer@Example.com"}}
    found = run_outlook(outlook.cut_down(message_body(**{"from": sender})))
    assert found is not None
    assert found.sender_name == kept
