"""The pure parts of calling a custom MCP tool: argument shapes and what a model may see (ADR-SEC-011)."""

from __future__ import annotations

import json

import pytest

from agentzaaheen.core.policy.custom_mcp_calls import MODEL_CHARS, arguments_problem, for_the_model

SHAPE = json.dumps(
    {
        "type": "object",
        "properties": {
            "q": {"type": "string"},
            "n": {"type": ["integer", "null"]},
            "mode": {"type": "string", "enum": ["fast", "full"]},
            "rate": {"type": "number"},
            "tags": {"type": "array"},
            "opts": {"type": "object"},
            "on": {"type": "boolean"},
        },
        "required": ["q"],
        "additionalProperties": False,
    }
)


@pytest.mark.parametrize(
    "arguments",
    [
        {"q": "a"},
        {"q": "a", "n": None},
        {"q": "a", "n": 3, "mode": "fast", "rate": 1.5, "tags": [], "opts": {}, "on": False},
        {"q": "a", "rate": 2},  # an integer is a number
    ],
)
def test_arguments_that_fit(arguments: dict[str, object]) -> None:
    assert arguments_problem(arguments, SHAPE) is None


@pytest.mark.parametrize(
    ("arguments", "why"),
    [
        ({}, "'q' is missing"),
        ({"q": "a", "x": 1}, "'x' is not one of its fields"),
        ({"q": 1}, "'q' is not the right kind of value"),
        ({"q": "a", "n": 1.5}, "'n' is not the right kind of value"),
        ({"q": "a", "n": True}, "'n' is not the right kind of value"),  # a yes/no is not a number
        ({"q": "a", "mode": "slow"}, "'mode' is not the right kind of value"),
        ({"q": "a", "on": "yes"}, "'on' is not the right kind of value"),
    ],
)
def test_arguments_that_do_not_fit_say_why(arguments: dict[str, object], why: str) -> None:
    assert arguments_problem(arguments, SHAPE) == why


def test_unknown_fields_are_fine_when_the_shape_allows_them() -> None:
    assert arguments_problem({"q": "a", "x": 1}, json.dumps({"type": "object", "required": ["q"]})) is None


def test_a_tool_with_no_usable_shape_takes_no_arguments() -> None:
    for shape in ("null", "not json", "[]"):
        assert arguments_problem({}, shape) is None
        assert arguments_problem({"q": "a"}, shape) == "the tool takes no arguments"


def test_a_shape_that_is_not_an_object_is_refused() -> None:
    assert arguments_problem({}, json.dumps({"type": "string"})) == "the tool's input is not an object"


def test_a_short_reply_is_shown_whole() -> None:
    assert for_the_model("Sunny.") == "Sunny."
    text = "x" * MODEL_CHARS
    assert for_the_model(text) == text


def test_a_long_text_reply_is_cut_and_says_so() -> None:
    shown = for_the_model("y" * 50_000)
    assert len(shown) <= MODEL_CHARS
    assert shown.startswith("y" * 100)
    assert "50,000 characters" in shown


def test_a_long_json_reply_is_shown_as_its_shape() -> None:
    data = {"items": [{"id": i, "text": "z" * 500} for i in range(200)], "next": "abc"}
    shown = for_the_model(json.dumps(data))
    assert len(shown) <= MODEL_CHARS
    assert "Its shape" in shown
    shape = json.loads(shown.split("\n", 1)[1])
    assert shape["items"]["items"] == 200
    assert len(shape["items"]["first"]) == 3
    assert shape["next"] == "abc"


def test_deep_json_is_summed_up_not_spelled_out() -> None:
    data = [{"a": {"b": {"c": list(range(5000))}}}] * 3
    shown = for_the_model(json.dumps(data))
    assert "keys}" in shown or "items]" in shown
    assert len(shown) <= MODEL_CHARS
