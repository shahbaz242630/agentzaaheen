"""Before anything leaves a run: the leak check (ADR-036 checkpoint 4, F11 slice 3).

Every finding a run hands back and every proposal is checked in code, so the
rule holds even when the model forgets it. The check names only the kind of
thing found (``secret``, ``email``, ``known_customer_name``), never the text.

- **A secret** (a key, token, password in a web address, private key) is never
  kept: a finding holding one is held back (not saved; the run row and the audit
  chain say so), and a proposal holding one fails the check.
- **Customer details** (an email, phone, card or payment customer ID, or one of
  our own customers' names) in a finding that did not say so: the finding is
  moved up to customer data, so it can never reach a cloud model (ADR-023). The
  data class only goes up, never down, and the trust tag is kept as given: an
  untrusted finding stays untrusted. Without a name list, names are not checked
  for findings (they stay inside Agent Zaaheen); the other nets still run.
- **A proposal** (something that would leave: an email, a comment) passes only
  with no secret, no customer details and a name list to check against (fails
  closed, as the Claude door does). One that fails is still saved for the
  Chairman to see, but can never be approved: the model and the database both
  refuse. :func:`checked_action` is the only code that sets
  ``leak_check_passed``.
- **A reply to a customer** (an ``email.draft``, ADR-045 E4) gets the
  **customer-scoped** variant (:func:`reply_leak_check`): it may hold the
  recipient's own address and the recipient's own name, as the address spells
  it (``jane.doe@`` allows "Jane Doe" written together, in that order) and as
  they gave it in the email's From (Chairman, 9 Dec 2026: a reply greets its
  recipient by name): "Sarah Example" allows "Sarah Example", "Sarah" or
  "Example" (:meth:`KnownNames.without_own`). Any *other* email address, a
  phone, card, IBAN or payment customer ID, any other of our customers' names
  (one who shares a first name is still found in full), or a secret fails; so
  does a missing name list (fails closed) and a text too long to check. The
  recipient and their name come from the stored email (code), never from the model.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from uuid import UUID

from agentzaaheen.core.llm_gateway import Found, KnownNames, customer_details_in
from agentzaaheen.core.llm_gateway.cloud_check import MAX_CHECKED_CHARS
from agentzaaheen.core.runner.agent import FindingDraft, MessageDraft
from agentzaaheen.core.sdk import Action, ActionLevel, DataClass, contains_secret, max_data_class

SECRET = "secret"  # noqa: S105  # nosec B105  # the kind of thing found, not a password
TOO_LONG = Found.TOO_LONG.value
NO_NAME_LIST = Found.NO_NAME_LIST.value
OTHER_EMAIL = Found.EMAIL.value  # an address that is not the recipient's own
IBAN = "iban"
# Bounded, like the second net's patterns: a hostile text cannot make the check slow.
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){0,8}\.[A-Za-z]{2,24}")
_IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?(?![A-Za-z0-9])")
_LETTERS = re.compile(r"[^\W\d_]+")
_BLANK = " • "  # what an allowed address or name becomes before the other nets run


def _plain(text: str) -> str:
    """``text`` without accents, keeping its case (as the name check reads it)."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def _own_name(recipient: str) -> re.Pattern[str] | None:
    """The recipient's own name as their address spells it, as whole words in that order; None if none."""
    words = _LETTERS.findall(_plain(recipient.partition("@")[0]).casefold())[:6]
    if not words:
        return None
    joined = r"[^\w]{1,3}".join(re.escape(w) for w in words)
    return re.compile(rf"(?<![^\W\d_]){joined}(?![^\W\d_])", re.IGNORECASE)


def reply_leak_check(
    texts: Sequence[str], recipient: str, names: KnownNames | None, recipient_name: str | None = None
) -> LeakCheck:
    """The customer-scoped check of a reply to ``recipient`` (see the module text). Kinds only.

    ``recipient_name``: the name the recipient gave in the stored email's From (None: none kept).
    """
    if sum(len(text) for text in texts) > MAX_CHECKED_CHARS:
        return LeakCheck((TOO_LONG,))
    hits: set[str] = set() if names is not None else {NO_NAME_LIST}
    if names is not None and recipient_name:
        names = names.without_own(recipient_name)
    own = recipient.casefold()
    name = _own_name(recipient)
    for text in texts:
        if contains_secret(text):
            hits.add(SECRET)
        addresses = _EMAIL.findall(text)
        if any(a.casefold() != own for a in addresses):
            hits.add(OTHER_EMAIL)
        rest = _EMAIL.sub(_BLANK, text)  # the recipient's own address is allowed (any other is a hit above)
        if _IBAN.search(rest) is not None:
            hits.add(IBAN)
        details = customer_details_in(rest)
        if details is not None:
            hits.add(details.value)
        if names is not None:
            unnamed = name.sub(_BLANK, _plain(rest)) if name is not None else rest
            named = names.match_in(unnamed)
            if named is not None:
                hits.add(named.value)
    return LeakCheck(tuple(sorted(hits)))


@dataclass(frozen=True)
class CustomerScope:
    """A reply's own customer: the recipient and the name they gave, read from the stored email.

    Never from a model. ``name`` is ``customer-pii``: never logged, and not in the ``repr``.
    """

    recipient: str
    name: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class LeakCheck:
    """What the check found: kinds only, sorted, never the text. No hits means it passed."""

    hits: tuple[str, ...]

    @property
    def passed(self) -> bool:
        """True when nothing was found."""
        return not self.hits

    @property
    def secret(self) -> bool:
        """True when a key, token, password or private key was found."""
        return SECRET in self.hits

    @property
    def customer(self) -> bool:
        """True when customer details or one of our customers' names were found."""
        return any(hit not in {SECRET, TOO_LONG, NO_NAME_LIST} for hit in self.hits)


def leak_check(texts: Sequence[str], names: KnownNames | None) -> LeakCheck:
    """Secrets, our customers' names (when there is a list) and customer details in ``texts``."""
    if sum(len(text) for text in texts) > MAX_CHECKED_CHARS:
        return LeakCheck((TOO_LONG,))  # too long to check is never "nothing found"
    hits: set[str] = set()
    for text in texts:
        if contains_secret(text):
            hits.add(SECRET)
        named = names.match_in(text) if names is not None else None
        if named is not None:
            hits.add(named.value)
        details = customer_details_in(text)
        if details is not None:
            hits.add(details.value)
    return LeakCheck(tuple(sorted(hits)))


@dataclass(frozen=True)
class CheckedFindings:
    """A run's findings after the check: the ones kept (some moved up to customer data) and how many not."""

    kept: tuple[FindingDraft, ...]
    held_back: int
    retagged: int


def check_findings(drafts: Iterable[FindingDraft], names: KnownNames | None) -> CheckedFindings:
    """Hold back each finding with a secret; move up to customer data each one holding customer details."""
    kept: list[FindingDraft] = []
    held_back = retagged = 0
    for draft in drafts:
        found = leak_check(_texts_of(draft), names)
        if found.secret or TOO_LONG in found.hits:
            held_back += 1
            continue
        if found.customer and draft.data_class is not DataClass.CUSTOMER_PII:
            raised = max_data_class(draft.data_class, DataClass.CUSTOMER_PII)
            kept.append(draft.model_copy(update={"data_class": raised}))
            retagged += 1
            continue
        kept.append(draft)
    return CheckedFindings(tuple(kept), held_back, retagged)


def check_messages(
    drafts: Iterable[MessageDraft], names: KnownNames | None
) -> tuple[tuple[MessageDraft, ...], int]:
    """The messages with nothing to hide, and how many were held back (F14).

    Stricter than findings: a channel may later be read by a Claude-based head (ADR-038), so a
    message with a secret, customer details or one of our customers' names (when there is a list,
    as for findings: messages stay inside, like findings), or one too long to check, is never kept;
    findings with customer details are kept and re-tagged, messages are not.
    """
    kept: list[MessageDraft] = []
    held_back = 0
    for draft in drafts:
        if leak_check([draft.body], names).hits:
            held_back += 1
            continue
        kept.append(draft)
    return tuple(kept), held_back


def _texts_of(draft: FindingDraft) -> list[str]:
    """Every piece of text in a finding: title, body, its metric links and its evidence addresses."""
    texts = [draft.title, draft.body]
    texts += [f"{key} {value}" for key, value in draft.metric_refs.items()]
    texts += [e.url for e in draft.evidence if e.url is not None]
    texts += [
        e.metric_id for e in draft.evidence if e.metric_id is not None and not _OUR_RUN.fullmatch(e.metric_id)
    ]
    return texts


# The runner's own link to the run (``agent_run:<uuid>``, ``tool_loop``): our id, never a model's words. A
# random uuid reads as a valid card number about 1 time in 480, so checking it moved those runs' findings
# up to customer data for nothing (and made a test flaky). So do code's own counts (``read_figures``): each
# figure there stands in the title or the body, which are checked.
_OUR_RUN = re.compile(
    r"agent_run:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|found:[0-9a-f|-]{36,110}|calls:\d{1,3}/\d{1,3}|(?:unseen|kept|figures:[a-z_]+\.[a-z_]+):[\d.:%|]+"
)


def checked_action(  # noqa: PLR0913  # each is a separate field of the proposal
    *,
    tenant_id: UUID,
    project_id: UUID,
    run_id: UUID | None,
    tool: str,
    level: ActionLevel,
    payload: Mapping[str, object],
    target_kind: str,
    target_ref: str,
    data_classes: Sequence[DataClass],
    idempotency_key: str,
    names: KnownNames | None,
    tainted: bool = False,
    customer: CustomerScope | None = None,
) -> tuple[Action, LeakCheck]:
    """A proposal with its leak check done here: the only way ``leak_check_passed`` is ever set.

    ``customer``: a reply to that one customer (an email draft): the customer-scoped variant, where
    customer data in the run is expected and only *another* customer's details (or a secret) fail.
    """
    classes = set(data_classes)
    if customer is not None:
        # The words that would leave: the body and the address. The target and "edited by" are our own
        # ids (checked by code), and a UUID's digits could look like a card number to the second net.
        texts = [v for key in ("body", "to") if isinstance(v := payload.get(key), str)]
        found = reply_leak_check(texts, customer.recipient, names, customer.name)
        classes.add(DataClass.CUSTOMER_PII)  # it answers a customer: never to a cloud model
        passed = found.passed
    else:
        shown = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)  # exactly what leaves
        found = leak_check([shown, target_ref, target_kind], names)
        if names is None:
            found = LeakCheck(tuple(sorted({*found.hits, NO_NAME_LIST})))
        if found.customer:
            classes.add(DataClass.CUSTOMER_PII)
        passed = found.passed and DataClass.CUSTOMER_PII not in classes
    action = Action(
        tenant_id=tenant_id,
        project_id=project_id,
        run_id=run_id,
        tool=tool,
        level=level,
        payload=dict(payload),
        target_kind=target_kind,
        target_ref=target_ref,
        data_classes=tuple(sorted(classes, key=lambda c: c.rank)),
        leak_check_passed=passed,
        idempotency_key=idempotency_key,
        tainted=tainted,
    )
    return action, found
