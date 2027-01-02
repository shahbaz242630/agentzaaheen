"""A run that leaves work out while it has tool calls left, or gives up on a product it can not find.

Seen live 1 Jan 2027: a reviewer read 1 of 13 proposed changes with 2 of its 6 calls, then wrote that it had
"reached the limit of 6 tool calls"; and a writer declined its own standing job because a web search did not
show the product, which its brief describes. Code knows the number of calls and that there is a brief, so it
says so once (:func:`go_on`, :data:`FROM_BRIEF`), and notes a limit that was not reached on the finding.
"""

from __future__ import annotations

import re

MORE_AT_ONCE = 2  # calls asked for at most: a slow model needs minutes for each
_CALLS = r"(?:tool[- ]calls?|calls? to (?:my |the )?tools?)"
_LIMIT = re.compile(
    rf"\b(?:reach|hit|exceed|exhaust|due to|because of)\w*\b[^.;\n]{{0,40}}\b(?:limit|maximum|quota|budget)\b"
    rf"[^.;\n]{{0,30}}\b{_CALLS}\b"
    rf"|\b(?:reach|hit|exceed|exhaust|due to|because of)\w*\b[^.;\n]{{0,40}}\btool[- ]calls?\s+"
    rf"(?:limit|maximum|quota|budget)\b"
    rf"|\b(?:no more|no further|no remaining|ran out of|run out of|out of|used (?:up )?all(?: of)?)\s+"
    rf"(?:\w+\s+){{0,3}}{_CALLS}\b",
    re.IGNORECASE,
)
_LEFT = re.compile(
    # "I did not read 2 open pull requests"
    r"\b(?:not|n['\u2019]t)\s+(?:review|read|open|check)(?:ed)?\s+(?:the\s+)?\d{1,3}\s+(?:\w+\s+){0,2}\w+s\b|"
    r"\b(?:not|n['\u2019]t|unable to)\s+(?:yet\s+)?(?:been\s+)?(?:able to\s+)?"
    r"(?:review|read|open|check|look)\w*\b"
    r"[^.;\n]{0,40}\b(?:other|others|remaining|rest)\b"
    r"|\b(?:other|others|remaining|rest)\b[^.;\n]{0,60}\b(?:not|n['\u2019]t)\s+(?:yet\s+)?(?:been\s+)?"
    r"(?:review|read|open|check)\w*\b",
    re.IGNORECASE,
)
# "the search results do not contain", "cannot find the product on the public web".
_NOT_FOUND = re.compile(
    r"\b(?:no|not|cannot|unable|n['\u2019]t|without)\b[^.;\n]{0,120}"
    r"\b(?:search(?:es| results?)?|on(?:line| the (?:\w+ )?(?:web|internet)))\b"
    r"|\b(?:search(?:es| results?)?|web|internet)\b[^.;\n]{0,80}\b(?:no|not|n['\u2019]t|nothing|unrelated)\b",
    re.IGNORECASE,
)
FROM_BRIEF = (
    "The product does not have to be found on the web. The project's brief above is its owner's approved "
    "text about it, and that is enough to work from. Others on the web with a name like it are something "
    "else: leave them out. Do the task now from the brief, say of the product only what the brief says, and "
    "give the whole answer."
)

BRIEF_ONLY = "Its web search did not show the product, so what it says of it rests on the project's brief."


def says_limit(text: str) -> bool:
    """Whether ``text`` says that the run's tool calls were used up."""
    return _LIMIT.search(text) is not None


def leaves_out(text: str) -> bool:
    """Whether ``text`` says that others of the same kind were not read."""
    return _LEFT.search(text) is not None


def not_found_on_web(reason: str) -> bool:
    """Whether a decline's reason is that a search did not show the product."""
    return _NOT_FOUND.search(reason) is not None


def go_on(text: str, made: int, most: int) -> str:
    """What a run with calls left is told when its answer leaves work out or names a limit; or ""."""
    wrong, left = says_limit(text), most - made
    if left < 1 or not (wrong or leaves_out(text)):
        return ""
    first = "No limit stopped you. " if wrong else ""
    return (
        f"{first}You made {made} of your {most} tool calls, so {left} can still be made, and your answer "
        f"leaves work out. Use up to {min(left, MORE_AT_ONCE)} of them now on what is still unread, the most "
        "important first. Then give the whole answer again with what you read, and name what is still unread."
    )


def limit_note(text: str, made: int, most: int) -> str:
    """The note on a finding that still says its calls were used up when they were not; or ""."""
    if made >= most or not says_limit(text):
        return ""
    return f"It says that its tool calls were used up. That is not so: it made {made} of {most}."


__all__ = ["BRIEF_ONLY", "FROM_BRIEF", "go_on", "leaves_out", "limit_note", "not_found_on_web", "says_limit"]
