"""A tool call whose own arguments are wrong: nothing was sent, and the agent can put it right.

Until 31 Dec 2026 such a call only said ``source.refused``: an agent searched nine times in a row with a
request the tool does not take, and neither it nor the log was told which rule it broke. A tool now raises
:class:`WrongRequestError`:

- ``rule`` is one of a few fixed codes: the log's word for what was wrong;
- ``advice`` is for the agent: the rule, the limit, the size it sent, and one right example;
- ``sent``, ``chars`` and ``limit`` are counts for the log.

Our own words and counts only: never a value, and never an argument name the model made up.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from enum import StrEnum

from agentzaaheen.core.sdk.revenue import SourceError, SourceErrorCode


class RequestRule(StrEnum):
    """Which rule a tool call's arguments broke. Safe to log, store and show."""

    MISSING = "args.missing"
    WRONG_NAME = "args.wrong_name"
    EXTRA = "args.extra"
    WRONG_TYPE = "args.wrong_type"
    EMPTY = "args.empty"
    TOO_LONG = "args.too_long"
    BAD_CHARACTERS = "args.bad_characters"
    BAD_ADDRESS = "args.bad_address"
    BAD_VALUE = "args.bad_value"
    OUT_OF_RANGE = "args.out_of_range"


class WrongRequestError(SourceError):
    """The call itself was wrong, so nothing ran. Every text in it is ours, never the model's."""

    def __init__(
        self, rule: RequestRule, advice: str, *, sent: int, chars: int | None = None, limit: int | None = None
    ) -> None:
        super().__init__(SourceErrorCode.REFUSED, advice, detail_code=rule.value)
        self.rule = rule
        self.advice = advice
        self.sent = sent  # how many arguments came
        self.chars = chars  # how long the checked text was, when it was text
        self.limit = limit


def only_known(args: Mapping[str, object], allowed: Collection[str], takes: str) -> None:
    """Refuse arguments with a name not in ``allowed``; ``takes``: what the tool takes, for the agent.

    The name itself is never said again: a made-up link for a name must not come back as the tool's words.
    """
    unknown = sum(1 for name in args if name not in allowed)
    if not unknown:
        return
    extra = not allowed or unknown < len(args)
    raise WrongRequestError(
        RequestRule.EXTRA if extra else RequestRule.WRONG_NAME,
        f"Not read: {unknown} argument(s) this tool does not know. {takes}",
        sent=len(args),
    )


def one_text(args: Mapping[str, object], name: str, *, limit: int, example: str) -> str:
    """The one text argument ``name`` a tool takes, without the spaces around it; else why it is wrong.

    Only the spaces around it go: a text that is too long is refused, never cut.
    """
    right = f"Send only {name}, as text of 1 to {limit} characters, like {example}."
    count = len(args)
    if not args:
        raise WrongRequestError(RequestRule.MISSING, f"{name} is missing. {right}", sent=0, limit=limit)
    if name not in args:
        raise WrongRequestError(
            RequestRule.WRONG_NAME,
            f"The argument must be called {name}; you sent {count} under another name. {right}",
            sent=count,
            limit=limit,
        )
    value = args[name]
    chars = len(value.strip()) if isinstance(value, str) else None
    if count > 1:
        raise WrongRequestError(
            RequestRule.EXTRA,
            f"You sent {count} arguments; this tool takes one. {right}",
            sent=count,
            chars=chars,
            limit=limit,
        )
    if not isinstance(value, str):
        raise WrongRequestError(
            RequestRule.WRONG_TYPE,
            f"{name} must be one text in quotes, not a list, a number or anything else. {right}",
            sent=count,
            limit=limit,
        )
    text = value.strip()
    if not text:
        raise WrongRequestError(
            RequestRule.EMPTY, f"{name} is empty. {right}", sent=count, chars=0, limit=limit
        )
    if len(text) > limit:
        raise WrongRequestError(
            RequestRule.TOO_LONG,
            f"{name} is too long: you sent {len(text)} characters and at most {limit} are allowed. {right}",
            sent=count,
            chars=len(text),
            limit=limit,
        )
    return text


__all__ = ["RequestRule", "WrongRequestError", "one_text", "only_known"]
