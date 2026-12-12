"""Which keys the Claude and OpenAI key controls accept, and the codes they go by (V1-REVIEW item 7)."""

from __future__ import annotations

from uuid import UUID

import pytest
from pydantic import SecretStr

from agentzaaheen.core.policy import ClaudeKeyVerdict, key_problem
from agentzaaheen.core.policy.claude_key import CLAUDE, OPENAI, purpose, verdict_code

HOME = UUID("00000000-0000-4000-8000-0000000000e2")
CLAUDE_KEY = "sk-ant-api03-" + "k" * 40  # built here, never a real key
OPENAI_KEY = "sk-proj-" + "q" * 40  # built here, never a real key


def test_each_kind_takes_its_own_providers_keys_only() -> None:
    assert key_problem(CLAUDE_KEY) is None
    assert key_problem(OPENAI_KEY) == "Claude API keys start with sk-ant-"
    assert key_problem(OPENAI_KEY, OPENAI) is None
    assert key_problem("sk-" + "a" * 40, OPENAI) is None
    assert key_problem(CLAUDE_KEY, OPENAI) == "that is not an OpenAI key"
    assert key_problem("sk-", OPENAI) == "OpenAI API keys start with sk-"
    assert key_problem("", OPENAI) == "it is empty"


@pytest.mark.parametrize("verdict", list(ClaudeKeyVerdict))
def test_the_claude_codes_are_the_enums_own_and_openai_has_its_own(verdict: ClaudeKeyVerdict) -> None:
    assert verdict_code(verdict, CLAUDE) == verdict.value
    assert verdict_code(verdict, OPENAI) == verdict.value.replace("claude_key.", "openai_key.")


def test_a_signature_for_one_kind_fits_no_other() -> None:
    key = SecretStr(OPENAI_KEY)
    assert purpose(HOME, key, CLAUDE) != purpose(HOME, key, OPENAI)
    assert purpose(HOME, key, OPENAI).startswith("step:openai-key:")
