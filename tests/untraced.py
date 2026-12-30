"""Build FastAPI's routes without the coverage tracer: the same routes, in less than half the time.

``create_app`` makes about 280 routes and most API tests make an app of their own. Nearly all of that work is
inside FastAPI and Pydantic, where nothing is measured, yet Python 3.12 still stops at every line of it for
the tracer. Our own code around it stays traced. What is left out can only make coverage lower, never higher,
so this cannot hide an untested line.
"""

from __future__ import annotations

import functools
import sys
from collections.abc import Callable

from fastapi.routing import APIRoute


def untraced[**P, T](call: Callable[P, T]) -> Callable[P, T]:
    """The same call with this thread's tracer (coverage, a debugger) set aside until it returns or fails."""

    @functools.wraps(call)
    def quiet(*args: P.args, **kwargs: P.kwargs) -> T:
        tracer = sys.gettrace()
        if tracer is None:
            return call(*args, **kwargs)
        sys.settrace(None)
        try:
            return call(*args, **kwargs)
        finally:
            sys.settrace(tracer)

    return quiet


def build_routes_untraced() -> None:
    """Every route made from now on is built without the tracer."""
    APIRoute.__init__ = untraced(APIRoute.__init__)  # type: ignore[method-assign]
