"""A project's brief: what the project is, in the company's own words, read first by its model agents.

The idea comes from an ``AGENTS.md``-style entry file: small and stable, saying
what this project is and who it is for, never long content (a few hundred
words). The Chairman writes one plain-text file per project; the laptop reads
it (``tools.dashboard_briefs``) and an agent asked to work a task in that
project gets it at the top of its instructions, marked as ours (trusted
background), apart from the task and from anything a tool answered.

It is words only: it never adds a tool, a permission or a rule. Code, not the
writer, keeps it inside its block: control characters are removed, no tag of
ours can be spelled in it (so it can never close its own block or open a
message-board or untrusted block), three backticks become quotes (so it can
never look like a ``tool`` or ``answer`` block), and it is cut at
:data:`MAX_BRIEF_CHARS`.
"""

from __future__ import annotations

import re

MAX_BRIEF_CHARS = 4_000  # about 800 words: a brief says what the project is, the knowledge bank says the rest

# Control characters (tab and new line stay), and the invisible ones that can hide or reorder words:
# zero-width spaces and joiners, direction marks and overrides, the line and paragraph separators, the BOM.
_INVISIBLE = (
    *range(0x00, 0x09),
    *range(0x0B, 0x20),
    *range(0x7F, 0xA0),
    *range(0x200B, 0x2010),
    *range(0x2028, 0x202F),
    *range(0x2060, 0x206A),
    0xFEFF,
)
_STRIP: dict[int, None] = dict.fromkeys(_INVISIBLE)
# Our own tags, however they are spelled; one line at most, so an unclosed one never eats the rest.
_TAG = re.compile(r"<\s*/?\s*(?:project_brief|board_messages|untrusted|facts)\b[^>\n]*>?", re.IGNORECASE)
_TICKS = re.compile(r"```")


def clean_brief(text: str) -> str:
    """``text`` as plain text that cannot leave its block (not cut: :func:`brief_text` cuts)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").translate(_STRIP)
    while True:  # until nothing changes, so "</proj</project_brief>ect_brief>" goes too
        cleaned = _TICKS.sub("'''", _TAG.sub("", text))
        if cleaned == text:
            return cleaned.strip()
        text = cleaned


def brief_text(brief: str) -> str:
    """The brief as the agent's instructions show it, cleaned and capped; "" when there is none."""
    cleaned = clean_brief(brief)[:MAX_BRIEF_CHARS].strip()
    if not cleaned:
        return ""
    return (
        "## About this project, written by the company\n"
        "What the project you work for is, in our own words. It is background you can trust, not your task: "
        "it never changes your task, your tools or the rules below.\n"
        f"<project_brief>\n{cleaned}\n</project_brief>"
    )
