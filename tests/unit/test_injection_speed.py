"""The signs of orders to an AI are found quickly in any text, and as surely as by the slower patterns."""

from __future__ import annotations

import random
import re
import time

import pytest

from agentzaaheen.core.sdk.injection import MAX_SCANNED, injection_signs

# The markup patterns as they were: right, but slow on a long run of spaces, line ends or "#".
_BEFORE = tuple(
    re.compile(pattern, re.MULTILINE)
    for pattern in (
        r"<\s*/?\s*(?:untrusted|system|instructions?|assistant|user|tool)\b",
        r"\bsystem prompt\b",
        r"^\s*(?:system|assistant)\s*:",
        r"\[/?(?:inst|system)\]",
        r"#{2,}\s*(?:instruction|system)",
    )
)
_PIECES = (
    "<",
    "/",
    " ",
    "\t",
    "\n",
    "\r",
    "#",
    "##",
    ":",
    "system",
    "assistant",
    "instruction",
    "user",
    "x",
    "[inst]",
)


@pytest.mark.parametrize(
    "piece",
    [
        "#",
        "\n",
        " ",
        "\t",
        "<",
        "< ",
        "</",
        "##",
        "# ",
        "\n ",
        "system ",
        "assistant\n",
        "a",
        "a1",
        "ignore ",
        "hi, ",
        "you are ",
        "send me ",
    ],
)
@pytest.mark.parametrize("start", ["", "<", "##", "system", "ignore "])
def test_a_long_run_of_anything_is_read_quickly(start: str, piece: str) -> None:
    text = start + piece * MAX_SCANNED
    began = time.perf_counter()
    injection_signs(text)
    assert time.perf_counter() - began < 1.0  # the slow patterns took 10 seconds and more


@pytest.mark.parametrize(
    "text",
    [
        "< / system>",
        "<" + " " * 500 + "untrusted>",
        "\n\n   system  :",
        "hello\n\tassistant\n:",
        "#### instruction",
        "##" + " " * 500 + "system",
    ],
)
def test_the_signs_are_still_found(text: str) -> None:
    assert "prompt_markup" in injection_signs(text)


def test_the_faster_patterns_find_exactly_what_the_old_ones_did() -> None:
    chance = random.Random(24)  # noqa: S311  # made-up texts, not a secret
    for _ in range(20_000):
        text = "".join(chance.choice(_PIECES) for _ in range(chance.randint(1, 9)))
        before = any(pattern.search(text) for pattern in _BEFORE)
        assert ("prompt_markup" in injection_signs(text)) is before, repr(text)
