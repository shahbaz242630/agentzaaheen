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
- **The greeting** (Chairman, 9 Dec 2026: "address the client with its name"):
  the tool tells the model to open with the name ``email.read`` gives for the
  sender ("Hi Sarah,"), or "Hello," when it gives none. :func:`greeting_name`
  picks that name in code from the one the sender gave in From: the first
  name when it is clear, else the whole name, and none at all when it does not
  look like a name (digits, symbols, too long), so an outsider's From cannot
  smuggle other words into the prompt that way. The leak check lets the
  recipient's own name through in a reply to them (``core.runner.leak``).

Codes only in logs and audit entries, never an address, a subject or a body.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from urllib.parse import urlsplit

from agentzaaheen.core.sdk import DataClass, RequestRule, ToolLevel, ToolSpec, Trust, WrongRequestError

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
    'Open with a greeting that uses the name email.read gives for the sender ("Hi Sarah,"), or "Hello," '
    "when it gives none. The reply goes only to that email's sender, set by Agent Zaaheen; you cannot "
    "choose an address, copy anyone or attach anything, and links are not allowed. Nothing is sent: a "
    "person decides.",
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
# The greeting's name (:func:`greeting_name`): a few words of letters (any script); a word may join parts with
# an apostrophe, hyphen or dot ("O'Brien", "Anne-Marie", "J.R.") and end in a dot ("Dr."). Nothing else.
MAX_GREETING_CHARS = 60
MAX_GREETING_WORDS = 4
_LAST_FIRST = 2  # "Example, Sarah": two parts around one comma, the family name first
_NAME_MARKS = "'\u2019.-"  # the apostrophe, the typographic one, the dot and the hyphen
_NAME_WORD = re.compile(r"[^\W\d_]+(?:['\u2019.-][^\W\d_]+)*\.?")
_TITLES = frozenset({"mr", "mrs", "ms", "miss", "mx", "dr", "prof", "sir", "madam", "dame", "lord", "lady"})
# Words that say a sender is a team or a company, not a person: greet the whole name ("Hi Acme Support,").
_NOT_A_PERSON = frozenset(
    {
        "team", "support", "service", "services", "sales", "billing", "accounts", "info", "admin", "help",
        "helpdesk", "desk", "office", "customer", "customers", "notifications", "notification", "noreply",
        "inc", "ltd", "llc", "plc", "gmbh", "fze", "fzco", "co", "company", "corp", "group", "hr",
    }
)  # fmt: skip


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


def _cased(word: str) -> str:
    """``word`` as a name is written: one in all capitals or all small letters gets a capital first."""
    return word.title() if word.isupper() or word.islower() else word


def greeting_name(given: str | None) -> str | None:
    """The name a reply greets its recipient by, from the name they gave in From; ``None``: greet "Hello,".

    The first name when it is clear ("Sarah Example" and "Example, Sarah" give "Sarah"); the whole name for a
    title ("Dr Sarah Example"), an initial ("S. Example") or a team or company ("Acme Support"); ``None`` when
    it is not plainly a name: empty, longer than :data:`MAX_GREETING_CHARS` characters or
    :data:`MAX_GREETING_WORDS` words, or holding anything but letters and a name's own marks.
    """
    text = " ".join((given or "").split())
    if not text or len(text) > MAX_GREETING_CHARS:
        return None
    parts = [part.split() for part in text.split(",")]
    if len(parts) > _LAST_FIRST or not all(parts):
        return None
    words = parts[1] + parts[0] if len(parts) == _LAST_FIRST else parts[0]  # "Example, Sarah": Sarah first
    if len(words) > MAX_GREETING_WORDS or not all(_name_word(w) for w in words):
        return None
    first = _cased(words[0])
    title = first.rstrip(".").casefold() in _TITLES
    initial = first.endswith(".") or len(first) == 1  # "S." or "S" is no first name to greet by
    if len(words) == 1:
        name = None if title or initial else first
    elif title or initial or {w.rstrip(".").casefold() for w in words} & _NOT_A_PERSON:
        name = " ".join(_cased(w) for w in text.split())  # the whole name, as they wrote it
    else:
        name = first
    return name if name is None or len(name) <= MAX_GREETING_CHARS else None  # casing can lengthen ("ß")


def _name_word(word: str) -> bool:
    """One word of a name: letters (any script) and a name's own marks only, never a digit of any kind."""
    return _NAME_WORD.fullmatch(word) is not None and all(c.isalpha() or c in _NAME_MARKS for c in word)


def args_problem(args: Mapping[str, object], link_hosts: Collection[str] = ()) -> str | None:
    """The gate's argument check for ``email.draft`` after the email moved into the target: ``{"body"}``."""
    if set(args) != {"body"}:
        return BAD_SHAPE
    return body_problem(args["body"], link_hosts)


def check_args(args: Mapping[str, object], link_hosts: Collection[str] = ()) -> str | None:
    """:func:`args_problem` for an agent's own call: raises ``WrongRequestError`` for what it can put right.

    A link that is not allowed stays a plain refusal: nobody is told how to get one through.
    """
    problem = args_problem(args, link_hosts)
    if problem not in _PUT_RIGHT:
        return problem
    body = args.get("body")
    rule, why = _PUT_RIGHT[problem]
    if problem == BAD_SHAPE:
        rule, why = _shape(args)
    chars = len(body) if isinstance(body, str) else None
    if problem == TOO_LONG:
        why = f"{why} You sent {chars} characters."
    raise WrongRequestError(rule, f"{why} {DRAFT_TAKES}", sent=len(args), chars=chars, limit=MAX_DRAFT_CHARS)


DRAFT_TAKES = (
    f"Send only email and body, the body as plain text of 1 to {MAX_DRAFT_CHARS} characters, like "
    '{"email": "<the email id from email.read>", "body": "Hello, thank you for your message."}.'
)
_PUT_RIGHT: Mapping[str | None, tuple[RequestRule, str]] = {
    BAD_SHAPE: (RequestRule.WRONG_TYPE, "The body must be one text in quotes."),
    EMPTY: (RequestRule.EMPTY, "The body is empty."),
    TOO_LONG: (RequestRule.TOO_LONG, "The body is too long."),
    NOT_PLAIN_TEXT: (RequestRule.BAD_CHARACTERS, "The body holds HTML tags or hidden characters."),
}


def _shape(args: Mapping[str, object]) -> tuple[RequestRule, str]:
    """What is wrong with arguments that are not exactly one text ``body`` (``email`` is out already)."""
    if not args:
        return RequestRule.MISSING, "The body is missing."
    if "body" not in args:
        return RequestRule.WRONG_NAME, "The reply's text must be called body."
    if len(args) > 1:
        return RequestRule.EXTRA, "You sent an argument this tool does not take."
    return _PUT_RIGHT[BAD_SHAPE]


__all__ = [
    "DRAFT_TAKES",
    "EMAIL_DRAFT",
    "EMAIL_DRAFT_SPEC",
    "EMAIL_DRAFT_TOOLS",
    "EMAIL_THREAD",
    "LINK_NOT_ALLOWED",
    "MAX_DRAFT_CHARS",
    "MAX_GREETING_CHARS",
    "MAX_GREETING_WORDS",
    "THREAD_ARG",
    "args_problem",
    "body_problem",
    "check_args",
    "greeting_name",
]
