"""A passkey's name and how a change names it (ADR-042 slice 3); the database side is in integration."""

from __future__ import annotations

from uuid import UUID

import pytest

from agentzaaheen.core.auth import Challenges
from agentzaaheen.core.policy.own_passkeys import (
    MAX_NAME_CHARS,
    add_purpose,
    cleaned_name,
    remove_purpose,
    short_hash,
)
from tests.unit.test_auth_passkeys import Clock


@pytest.mark.parametrize(
    ("name", "kept"),
    [
        (" Work laptop ", "Work laptop"),
        ("x" * MAX_NAME_CHARS, "x" * MAX_NAME_CHARS),
        ("Téléphone de Zoë", "Téléphone de Zoë"),
        ("x" * (MAX_NAME_CHARS + 1), None),
        ("   ", None),
        ("", None),
        ("tab\there", None),  # a control character
        ("\u200bhidden", None),  # a format character, invisible
        (chr(0x202E) + "evil", None),  # turns the text around (spoofing)
    ],
)
def test_a_name_is_trimmed_or_refused(name: str, kept: str | None) -> None:
    assert cleaned_name(name) == kept


def test_the_purposes_fit_the_challenge_rules_and_name_no_credential_id() -> None:
    person = UUID("0f0f0f0f-0000-4000-8000-00000000000a")
    challenges = Challenges(Clock())
    for purpose in (add_purpose(person), remove_purpose(b"k" * 32)):
        challenges.issue(purpose)  # refused if it broke the purpose rules
    assert remove_purpose(b"k" * 32) == f"step:passkey:remove:{short_hash(b'k' * 32)}"
    assert len(short_hash(b"k" * 32)) == 16
    assert short_hash(b"k" * 32) != short_hash(b"j" * 32)
