"""What makes the test run quick must not change what it measures or how it behaves."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from types import FrameType

import pytest
from fastapi import FastAPI

from tests.full_speed import full_speed
from tests.untraced import untraced


def _tracer(_frame: FrameType, _event: str, _arg: object) -> None:
    return None


@pytest.fixture
def _traced() -> Iterator[None]:
    before = sys.gettrace()
    sys.settrace(_tracer)
    yield
    sys.settrace(before)


@pytest.mark.usefixtures("_traced")
def test_the_tracer_is_set_aside_only_during_the_call() -> None:
    seen: list[object] = []

    def call(answer: str) -> str:
        seen.append(sys.gettrace())
        return answer

    assert untraced(call)("answer") == "answer"
    assert seen == [None]
    assert sys.gettrace() is _tracer


@pytest.mark.usefixtures("_traced")
def test_the_tracer_is_back_after_a_call_that_fails() -> None:
    def call() -> None:
        raise ValueError("no")

    with pytest.raises(ValueError, match="no"):
        untraced(call)()
    assert sys.gettrace() is _tracer


def test_without_a_tracer_nothing_is_set() -> None:
    before = sys.gettrace()
    sys.settrace(None)
    try:
        assert untraced(sys.gettrace)() is None
        assert sys.gettrace() is None
    finally:
        sys.settrace(before)


def test_making_a_route_leaves_the_tracer_as_it_was() -> None:
    before = sys.gettrace()
    app = FastAPI()
    app.get("/x")(lambda: None)
    assert sys.gettrace() is before


def test_windows_takes_the_wish_for_full_speed() -> None:
    assert full_speed() is (sys.platform == "win32")
