"""The ``email.draft`` tool: a reply to one stored email, only ever a proposal (ADR-045 slice E4).

- **A draft, never a send.** ``email.draft`` is a DRAFT tool: the gate turns
  every allowed call into a proposal (an Action row) and nothing leaves. Only a
  person sends it: from E5 (ADR-SEC-002) an owner or admin approves exactly that
  reply with their own passkey and the core's sender (``core.policy.email_send``,
  never a model's tool) runs every rule again and sends it at most once; without
  a sender they copy the text and send it by hand. It is not outbound (drafting
  reaches nobody), so the split-run rule lets a run that read email draft a reply.
- **The target is the email answered** (``email_thread``, the stored email's
  own id). The model names it with the ``email`` argument; the tool loop
  moves it into the gate-checked target before the gate sees the call, so it
  is never part of what is proposed. The gate's target check asks whether
  that email is in **this workspace** (the store's wall).
- **The recipient is resolved by code** from the stored email's sender when
  the proposal is made, and frozen into it (``to``). The model never gives an
  address: an argument other than ``email`` and ``body`` is refused.
- **The body** (:func:`body_problem`): plain text, 1 to :data:`MAX_DRAFT_CHARS`
  characters, no markup, no control characters but new lines and tabs, and no
  link unless its host is on the allowlist (empty by default: any link fails,
  ``email.link_not_allowed``). No CC, BCC or attachments exist in the shape.
- **Who may use it:** an agent whose frozen job card names it **and** to whom
  an owner or admin gave it with their passkey (:mod:`.tool_grants`).

Codes only in logs and audit entries, never an address, a subject or a body.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from urllib.parse import urlsplit

from agentzaaheen.core.sdk import DataClass, ToolLevel, ToolSpec, Trust

EMAIL_DRAFT = "email.draft"
EMAIL_THREAD = "email_thread"  # the target kind: the stored email the draft answers
THREAD_ARG = "email"  # the argument the model names the email with (moved into the target)
MAX_DRAFT_CHARS = 8_000
LINK_NOT_ALLOWED = "email.link_not_allowed"
NOT_PLAIN_TEXT = "email.not_plain_text"
BAD_SHAPE = "email.bad_draft_shape"
EMPTY = "email.empty_draft"
TOO_LONG = "email.draft_too_long"
EMAIL_DRAFT_SPEC = ToolSpec(
    name=EMAIL_DRAFT,
    level=ToolLevel.DRAFT,
    output_data_class=DataClass.CUSTOMER_PII,  # it answers a customer: never to a cloud model
    outbound=False,  # a proposal reaches nobody; a person copies and sends it by hand
    result_trust=Trust.TRUSTED,  # the answer is our own note ("proposed" or "held")
    target_kind=EMAIL_THREAD,
    description='Draft a plain-text reply to one stored email, for a person to check: args {"email": '
    '"<the email id from email.read>", "body": "<the reply, plain text, at most 8000 characters>"}. '
    "The reply goes only to that email's sender, set by Agent Zaaheen; you cannot choose an address, "
    "copy anyone or attach anything, and links are not allowed. Nothing is sent: a person decides.",
)
EMAIL_DRAFT_TOOLS: Mapping[str, ToolSpec] = {EMAIL_DRAFT: EMAIL_DRAFT_SPEC}

_LINK = re.compile(r"(?i)\b(?:https?://|www\.)[^\s<>\"']{1,2000}")
# A bare address with no scheme ("evil.example/x", "pay-here.io"): a name, a dot and a top-level name that
# is any two letters (country codes) or a common generic one. Fails closed: a stray "file.co" is refused
# too, and the agent can write it differently; a file name like "invoice.pdf" is not a top-level name.
_GENERIC_TLDS = (
    "com|net|org|info|biz|io|ai|app|dev|xyz|online|site|shop|store|link|click|top|club|live|life|world"
    "|email|support|help|page|website|tech|cloud|digital|money|pay|finance|bank|gov|edu|mil|int|name|pro"
)
_BARE = re.compile(
    rf"(?i)(?<![@\w.-])(?:[a-z0-9](?:[a-z0-9-]{{0,61}}[a-z0-9])?\.)+(?:[a-z]{{2}}|{_GENERIC_TLDS})\b(?![@\w-])"
)
_MARKUP = re.compile(r"<[A-Za-z/!?]")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _host(link: str) -> str:
    """A link's host, lower case ("" when it has none)."""
    full = link if "://" in link else f"http://{link}"
    try:
        return (urlsplit(full).hostname or "").lower()
    except ValueError:
        return ""


def body_problem(body: object, link_hosts: Collection[str] = ()) -> str | None:
    """Why ``body`` cannot be a draft (a code), or ``None``. ``link_hosts``: hosts a link may name exactly."""
    if not isinstance(body, str):
        return BAD_SHAPE
    if not body.strip():
        return EMPTY
    if len(body) > MAX_DRAFT_CHARS:
        return TOO_LONG
    if _CONTROL.search(body) is not None or _MARKUP.search(body) is not None:
        return NOT_PLAIN_TEXT
    return None if _links_allowed(body, link_hosts) else LINK_NOT_ALLOWED


def _links_allowed(body: str, link_hosts: Collection[str]) -> bool:
    """Whether every link in ``body``, with or without a scheme, names an allowed host exactly."""
    allowed = {h.lower() for h in link_hosts}
    hosts = [_host(link) for link in _LINK.findall(body)]
    hosts += [bare.group(0).lower() for bare in _BARE.finditer(_LINK.sub(" ", body))]
    return all(host and host in allowed for host in hosts)  # the host exactly: never a part of a name


def args_problem(args: Mapping[str, object], link_hosts: Collection[str] = ()) -> str | None:
    """The gate's argument check for ``email.draft`` after the email moved into the target: ``{"body"}``."""
    if set(args) != {"body"}:
        return BAD_SHAPE
    return body_problem(args["body"], link_hosts)


__all__ = [
    "EMAIL_DRAFT",
    "EMAIL_DRAFT_SPEC",
    "EMAIL_DRAFT_TOOLS",
    "EMAIL_THREAD",
    "LINK_NOT_ALLOWED",
    "MAX_DRAFT_CHARS",
    "THREAD_ARG",
    "args_problem",
    "body_problem",
]
