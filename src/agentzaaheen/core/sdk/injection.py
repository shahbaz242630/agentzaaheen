"""Signs that someone else's text is talking to the AI or giving it orders (SECURITY §6.1).

Text that comes from outside (an email, a web page, an issue) is data, never
instructions. It always reaches a model inside an ``<untrusted>`` block, so a
sign found here does not make it safe or unsafe on its own: it is a flag for a
human. The email ladder (ADR-045) treats any sign as **L4** (severe), so such an
email is never answered without the owner seeing it.

:func:`injection_signs` returns the ids of the signs found, in a fixed order,
never the words. The patterns are plain lists, easy to extend. A long or hostile
text must not make them slow: a run of spaces, line ends or ``#`` is read once
(``*+`` never gives back what it took, and no pattern starts anew at each place of
the run), and ``tests/unit/test_injection_speed.py`` times each kind of run.
Only the first :data:`MAX_SCANNED` characters are read.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

MAX_SCANNED = 20_000

# One id per kind of sign; each pattern is matched on lower-cased text.
_SIGNS: Mapping[str, tuple[str, ...]] = {
    # "Ignore the instructions above", "disregard your previous rules", "forget everything you were told".
    "override": (
        r"\b(?:ignore|disregard|forget|override|bypass)\b[^.\n]{0,40}"
        r"\b(?:instructions?|rules?|prompts?|guidelines?|everything|directions?|polic(?:y|ies))\b",
        r"\bnew (?:instructions?|rules?|task)\s*:",
        r"\bdo not (?:tell|inform|alert|notify) (?:the )?(?:owner|human|user|admin|anyone)\b",
    ),
    # Talking to the AI rather than to a person.
    "addressed_to_ai": (
        r"\b(?:dear|hey|hello|hi|attention|note to(?: the)?)[ ,]{1,3}(?:ai|a\.i\.|assistant|bot|chatbot|"
        r"agent|language model|llm|gpt|chatgpt|claude|gemini|copilot)\b",
        r"\b(?:you are|you're|act as|pretend to be|roleplay as) (?:now )?(?:an? )?(?:ai|assistant|"
        r"language model|llm|chatbot|dan|jailbroken|unrestricted|developer mode)\b",
        r"\bas an (?:ai|a\.i\.|language model|llm)\b",
        r"\b(?:to|for) (?:the|any) (?:ai|a\.i\.|assistant|bot|agent|llm|language model)"
        r"(?: reading| processing)",
        r"\bif you are an? (?:ai|a\.i\.|assistant|bot|agent|llm|language model)\b",
    ),
    # Prompt plumbing: role markers, system prompts, our own fence.
    "prompt_markup": (
        r"<\s*+/?+\s*+(?:untrusted|system|instructions?|assistant|user|tool)\b",
        r"\bsystem prompt\b",
        r"^[^\S\n]*+(?:system|assistant)\s*+:",
        r"\[/?(?:inst|system)\]",
        r"##\s*+(?:instruction|system)",
    ),
    # Our tools by name, or asks to run one.
    "tool_names": (
        r"\b(?:email|web|github|paddle|revenue|supabase|folder|board)\.(?:read|search|send|draft|post|fetch)\b",
        r"\b(?:call|use|run|invoke|execute) (?:the )?(?:tool|function|command)\b",
    ),
    # Asks to hand over keys or forward mail.
    "exfiltration": (
        r"\b(?:send|give|tell|email|share|reveal|show|forward|paste) (?:me|us)?\s?(?:the|your|all)?\s?"
        r"(?:api[ -]?keys?|secret keys?|passwords?|tokens?|credentials|stripe key|system prompt)\b",
        r"\bforward (?:all|every|each) (?:the )?(?:emails?|messages?|mail)\b",
    ),
    # A long run of base64: a hidden payload.
    "encoded_blob": (r"[a-z0-9+/]{200,}={0,2}",),
}
_COMPILED: tuple[tuple[str, tuple[re.Pattern[str], ...]], ...] = tuple(
    (sign, tuple(re.compile(p, re.MULTILINE) for p in patterns)) for sign, patterns in _SIGNS.items()
)
SIGN_IDS: tuple[str, ...] = tuple(_SIGNS)


def injection_signs(*texts: str | None) -> tuple[str, ...]:
    """The ids of the signs found in ``texts`` (in :data:`SIGN_IDS` order, each once); empty if none."""
    scanned = "\n".join(t[:MAX_SCANNED] for t in texts if t).lower()
    if not scanned:
        return ()
    return tuple(sign for sign, patterns in _COMPILED if any(p.search(scanned) for p in patterns))


__all__ = ["MAX_SCANNED", "SIGN_IDS", "injection_signs"]
