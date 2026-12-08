"""The Members page's own rules, without a database (ADR-042 slice 4): tokens, purposes, which operation."""

from __future__ import annotations

import hashlib
from uuid import UUID

import pytest

from agentzaaheen.core.policy import Operation
from agentzaaheen.core.policy.members import (
    disable_purpose,
    invite_purpose,
    new_token,
    role_op,
    role_purpose,
    token_hash,
)

PERSON = UUID("0f0f0f0f-0000-4000-8000-0000000000dd")
EVA = UUID("00000000-0000-4000-8000-00000000e0a1")


def test_a_new_token_is_32_random_bytes_and_only_its_hash_is_kept() -> None:
    token, kept = new_token()
    assert len(token) == 43  # base64url, no padding: safe in a link's fragment
    assert token_hash(token) == kept
    assert len(kept) == 32
    assert kept != hashlib.sha256(token.encode()).digest()  # the hash of the bytes, not of the text
    assert new_token()[0] != token


@pytest.mark.parametrize("bad", ["", "short", "A" * 42, "A" * 44, "!" * 43, "A" * 42 + "="])
def test_anything_but_a_token_has_no_hash(bad: str) -> None:
    assert token_hash(bad) is None


def test_each_step_up_names_exactly_one_change() -> None:
    assert invite_purpose("member", None) == "step:invite:member:tenant"
    assert invite_purpose("viewer", EVA) == f"step:invite:viewer:{EVA}"
    assert role_purpose(PERSON, EVA, None) == f"step:role:{PERSON}:{EVA}:none"
    assert role_purpose(PERSON, None, "admin") == f"step:role:{PERSON}:tenant:admin"
    assert disable_purpose(PERSON) == f"step:disable:{PERSON}"


@pytest.mark.parametrize(
    ("current", "wanted", "op"),
    [
        (None, "viewer", Operation.RAISE_ROLE),
        ("viewer", "member", Operation.RAISE_ROLE),
        ("member", "viewer", Operation.LOWER_ROLE),
        ("member", None, Operation.LOWER_ROLE),
        ("member", "admin", Operation.CHANGE_ADMIN),
        ("admin", "member", Operation.CHANGE_ADMIN),
        ("admin", None, Operation.CHANGE_ADMIN),
        ("owner", "admin", Operation.CHANGE_ADMIN),
        (None, "owner", Operation.CHANGE_ADMIN),
    ],
)
def test_which_operation_a_role_change_is(current: str | None, wanted: str | None, op: Operation) -> None:
    assert role_op(current, wanted) is op
