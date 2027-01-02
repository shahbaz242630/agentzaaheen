"""A run that leaves work out while it has tool calls left, or gives up on a product it can not find.

Seen live 1 Jan 2027: a reviewer read 1 of 13 proposed changes with 2 of its 6 calls, then wrote that it had
"reached the limit of 6 tool calls"; and a writer declined its own standing job because a web search did not
show the product, which its brief describes. Code knows the number of calls and that there is a brief, so it
says so once (:func:`go_on`, :data:`FROM_BRIEF`), and notes a limit that was not reached on the finding.
"""

from __future__ import annotations

import re

MORE_AT_ONCE = 2  # calls asked for at most: a slow model needs minutes for each
_NOT = r"(?:\bnot|\bcannot|n['\u2019]t|\bnever|\bunable to)"
_SENTENCE = re.compile(r"(?<=[.;!?])\s+|\n+")
_CALLS = re.compile(r"\btool[- ]calls?\b|\bcalls? to (?:my |the )?tools?\b", re.IGNORECASE)
_USED_UP = re.compile(
    r"\b(?:reach|hit|exceed|exhaust)\w*\b|\b(?:used|using) (?:up|all)\b|\b(?:ran|run|running) out\b"
    r"|\bout of\b|\bno (?:more|further|remaining)\b|\bno tool[- ]calls? (?:are |were )?(?:left|remain)"
    r"|\bused (\d+) of (?:my |the )?\1\b|n(?:o|'|\u2019)t have any (?:more )?tool[- ]calls?"
    r"|\b(?:due to|because of)\b[^.;\n]{0,30}\b(?:limit|maximum|quota|budget)\b",
    re.IGNORECASE,
)
_DENIED = re.compile(
    rf"{_NOT}\s+(?:\w+\s+)?(?:reach|hit|exceed|exhaust|use|run)\w*|\bno\s+(?:\w+\s+)?limit\b", re.IGNORECASE
)
_MINE = re.compile(r"\b(?:i|my|we|our)\b", re.IGNORECASE)
_OTHERS = re.compile(  # somebody else's limit: a product's, a server's, a plan's
    r"\b(?:users?|plan|server|customers?|per (?:day|hour|minute|month)|(?:a|one) day)\b", re.IGNORECASE
)
_THEIRS = re.compile(r"\b(?:its|their)\b", re.IGNORECASE)
_THINGS = (
    r"(?:\w+\s+){0,2}(?:pull requests?|PRs?|changes|pages|files|commits|findings|sources|articles|results"
    r"|links|items|issues|ones)"
)
_DONE = r"(?:reviewed|read|opened|looked at)"
_LEFT = re.compile(
    # "I did not read 2 open pull requests", "I have not reviewed the other 12"
    rf"\b(?:i|we)\b[^.;\n]{{0,20}}{_NOT}\s+(?:yet\s+)?(?:able to\s+)?"
    r"(?:review|read|open|check|look at|get to)\w*\b"
    r"[^.;\n]{0,40}\b(?:others|(?:the )?other (?!field)\w+|remaining|rest|(?<!#)\d{1,3}\s+"
    rf"{_THINGS})\b"
    # "12 were not reviewed", never "#38 was not read": that is one change's own number
    rf"|(?<!#)(?<!PR )(?<!request )\b\d{{1,3}}\s+(?:\w+\s+){{0,3}}(?:were|was)\s+not\s+(?:yet\s+)?{_DONE}\b"
    # "the remaining pages were not opened"
    rf"|\b(?:others?|remaining|rest)\b[^.;\n]{{0,60}}\b(?:(?:were|was)\s+not|(?:have|has)\s+not\s+been)\s+(?:yet\s+)?{_DONE}\b",
    re.IGNORECASE,
)
_SEARCH = r"(?:search(?!\s+(?:console|engine))(?:es)?(?:\s+(?:results?|excerpts?))?)"
_NOT_FOUND = re.compile(
    # "the search results do not contain", "the search returned nothing"
    rf"\b{_SEARCH}\b[^.;\n]{{0,60}}{_NOT}\s+(?:\w+\s+)?(?:contain|show|include|find|return|mention|list|have)\w*\b"
    rf"|\b{_SEARCH}\b[^.;\n]{{0,40}}\b(?:returned|showed|found|gave)\s+(?:only\s+|several\s+)?(?:nothing|no|unrelated)\b"
    # "cannot find the product on the public web"
    rf"|{_NOT}\s+(?:\w+\s+)?(?:find|locate)\b[^.;\n]{{0,120}}"
    r"\b(?:online|(?:on|in)\s+(?:the\s+)?(?:\w+\s+)?(?:web(?!\s*(?:site|page))|internet|search results?))"
    rf"|{_NOT}\s+(?:\w+\s+)?find\s+(?:any\s+|enough\s+)?(?:information|anything)\b",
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
    """Whether ``text`` says that the run's own tool calls were used up."""
    return any(_own_limit(one) for one in _SENTENCE.split(text))


def _own_limit(sentence: str) -> bool:
    if not _CALLS.search(sentence) or not _USED_UP.search(sentence) or _DENIED.search(sentence):
        return False
    if _OTHERS.search(sentence):
        return False
    return _MINE.search(sentence) is not None or not _THEIRS.search(sentence)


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
