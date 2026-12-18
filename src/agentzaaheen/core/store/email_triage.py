"""Each email's class on the escalation ladder (migration 0042, ADR-045 slice E3).

The stored emails it reads back carry the name their sender gave (0054), so a reply can greet them by it.

:class:`EmailTriageRows` works in the one workspace of its handle (ADR-039):

- :meth:`~EmailTriageRows.waiting`: the emails of one mailbox not classified yet,
  oldest first and bounded, with what the rules read (and the email's place in
  its thread, counted here).
- :meth:`~EmailTriageRows.save`: one email's class with its audit entries, in one
  transaction; a second class for the same email changes nothing (and writes no
  audit), so a class (and its alert) happens once per email.
- :meth:`~EmailTriageRows.counts`: how many emails of each class since a time:
  counts only, for the Connectors card and the briefing.
- :meth:`~EmailTriageRows.newest`: the newest stored emails with their class,
  for an asked agent's ``email.read`` (its answer is fenced as untrusted).
- Re-triage (0056): :meth:`~EmailTriageRows.retriage_counts` (how many emails the model never
  classified, and how many of them wait for another look), :meth:`~EmailTriageRows.ask_retriage`
  (mark a bounded batch, audited in the same transaction), :meth:`~EmailTriageRows.asked` (one
  mailbox's marked emails, newest first) and :meth:`~EmailTriageRows.save_retriage` (what the other
  look found, or only that it was taken, with its audit entries). The database itself lets a class
  only go up, and only on a row the model never classified.

A class row holds no words of the email. Log lines name only the kind of
record, never an address, a subject or a body.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID, uuid4

import asyncpg

from agentzaaheen.core.store.audit import append_in
from agentzaaheen.core.store.connections import AuditBuild, check_connector
from agentzaaheen.core.store.db import Scoped, require_aware, written

CLASS_NAMES: tuple[str, ...] = ("L0", "L1", "L2", "L3", "L4")
MAX_WAITING = 50
MAX_NEWEST = 20
MAX_RULES = 32
MODEL_OUTCOMES: frozenset[str] = frozenset(
    {"triage.model_answered", "triage.model_unsure", "triage.model_failed", "triage.rules_only"}
)
# The outcomes of an email the model never classified: the only ones that may be looked at again (0056).
UNREAD_BY_MODEL: tuple[str, ...] = ("triage.model_failed", "triage.rules_only")
MAX_ASK = 100  # emails marked for another look per ask (ask again for more)
RULES_ONLY = "rules-only"
_CATEGORY = re.compile(r"^[a-z][a-z_]{0,39}$")
_RULE = re.compile(r"^[a-z][a-z_]{0,31}\.[a-z][a-z_]{0,31}$")
_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")


@dataclass(frozen=True)
class WaitingEmail:
    """One email not classified yet: what the rules read. ``customer-pii`` and untrusted; never logged."""

    id: UUID
    connector: str
    sender: str
    subject: str
    body: str | None
    attachments: int
    spf: str
    dkim: str
    dmarc: str
    auto_submitted: str | None
    list_id: str | None
    precedence: str | None
    thread_position: int
    reply_to: str | None = None  # the Reply-To's first address (0047; None on emails read before it)
    reply_to_flag: str | None = None  # "several" or "unreadable"


@dataclass(frozen=True)
class Classification:
    """One email's class as kept: references, codes and a number only, never its words."""

    message_id: UUID
    mail_class: str
    category: str
    rule_ids: tuple[str, ...]
    model: str
    model_outcome: str
    confidence: float | None
    classified_at: datetime

    def __post_init__(self) -> None:
        require_aware(self.classified_at)
        if self.mail_class not in CLASS_NAMES:
            raise ValueError("a class is one of L0 to L4")
        if not _CATEGORY.fullmatch(self.category):
            raise ValueError("a category is a short lower-case word")
        if len(self.rule_ids) > MAX_RULES or not all(_RULE.fullmatch(r) for r in self.rule_ids):
            raise ValueError(f"rule ids are at most {MAX_RULES} short dotted codes")
        if not _MODEL.fullmatch(self.model) or self.model_outcome not in MODEL_OUTCOMES:
            raise ValueError("a model is a host's label or 'rules-only', with a known outcome code")
        if (self.model == RULES_ONLY) != (self.model_outcome == "triage.rules_only"):
            raise ValueError("'rules-only' is exactly the outcome of no model")
        if self.confidence is not None and not 0.0 <= self.confidence <= 1.0:
            raise ValueError("a confidence is between 0 and 1")


@dataclass(frozen=True)
class StoredEmail:
    """A stored email with its class (``None``: not classified yet), for ``email.read``. Untrusted.

    ``sender_name``: the name the sender gave (0054; ``None`` when none, or blanked with the body).
    """

    id: UUID
    connector: str
    received_at: datetime
    sender: str
    subject: str
    body: str | None
    attachments: int
    mail_class: str | None
    sender_name: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class EmailForReview:
    """One stored email with its class and the rules that fired, for an approver's draft page (ADR-045 E4).

    Untrusted and ``customer-pii``: shown only to that workspace's owners and admins, as plain text.
    """

    id: UUID
    received_at: datetime
    sender: str
    subject: str
    body: str | None
    attachments: int
    mail_class: str | None
    category: str | None
    rule_ids: tuple[str, ...]
    connector: str = ""  # its mailbox, so the page knows whether that mailbox can send (ADR-SEC-002)
    sender_name: str | None = field(default=None, repr=False)  # the name the sender gave (0054)
    # The shared mailbox it came to (0063), so the page knows a reply would go from there (ADR-SEC-002 b).
    mailbox: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class AskedEmail:
    """An email waiting for another look (0056): what the rules read, and its class until now. Untrusted."""

    email: WaitingEmail
    received_at: datetime
    mail_class: str
    category: str
    rule_ids: tuple[str, ...]


@dataclass(frozen=True)
class RetriageCounts:
    """How many emails the model never classified here: not asked about yet, and waiting for a look."""

    unread: int
    asked: int


_ONE = """
SELECT m.id, m.received_at, m.sender, m.subject, m.body, jsonb_array_length(m.attachments) AS attachments,
    m.connector, c.class AS mail_class, c.category, coalesce(c.rule_ids, ARRAY[]::text[]) AS rule_ids,
    m.sender_name, m.mailbox
FROM agentzaaheen.email_messages AS m
LEFT JOIN agentzaaheen.email_classifications AS c
    ON c.tenant_id = m.tenant_id AND c.project_id = m.project_id AND c.message_id = m.id
WHERE m.tenant_id = $1 AND m.project_id = $2 AND m.id = $3
"""
_WAITING = """
SELECT m.id, m.connector, m.sender, m.subject, m.body, jsonb_array_length(m.attachments) AS attachments,
    m.spf, m.dkim, m.dmarc, m.auto_submitted, m.list_id, m.precedence, m.reply_to, m.reply_to_flag,
    (SELECT count(*) FROM agentzaaheen.email_messages AS t
        WHERE t.tenant_id = m.tenant_id AND t.project_id = m.project_id AND t.connector = m.connector
            AND t.provider_thread_id = m.provider_thread_id AND t.received_at <= m.received_at)
        AS thread_position
FROM agentzaaheen.email_messages AS m
WHERE m.tenant_id = $1 AND m.project_id = $2 AND m.connector = $3
    AND NOT EXISTS (SELECT 1 FROM agentzaaheen.email_classifications AS c
        WHERE c.tenant_id = m.tenant_id AND c.project_id = m.project_id AND c.message_id = m.id)
ORDER BY m.received_at, m.id
LIMIT $4
"""
_ADD = """
INSERT INTO agentzaaheen.email_classifications (id, tenant_id, project_id, message_id, class, category,
    rule_ids, model, model_outcome, confidence, classified_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
ON CONFLICT (tenant_id, project_id, message_id) DO NOTHING
RETURNING id
"""
_COUNTS = """
SELECT c.class, count(*) AS n
FROM agentzaaheen.email_classifications AS c
JOIN agentzaaheen.email_messages AS m
    ON m.tenant_id = c.tenant_id AND m.project_id = c.project_id AND m.id = c.message_id
WHERE c.tenant_id = $1 AND c.project_id = $2 AND c.classified_at >= $3
    AND ($4::text IS NULL OR m.connector = $4)
GROUP BY c.class
"""
_NEWEST = """
SELECT m.id, m.connector, m.received_at, m.sender, m.subject, m.body,
    jsonb_array_length(m.attachments) AS attachments, c.class AS mail_class, m.sender_name
FROM agentzaaheen.email_messages AS m
LEFT JOIN agentzaaheen.email_classifications AS c
    ON c.tenant_id = m.tenant_id AND c.project_id = m.project_id AND c.message_id = m.id
WHERE m.tenant_id = $1 AND m.project_id = $2
ORDER BY m.received_at DESC, m.id DESC
LIMIT $3
"""
_RETRIAGE_COUNTS = """
SELECT count(*) FILTER (WHERE retriage_asked_at IS NULL) AS unread,
    count(*) FILTER (WHERE retriage_asked_at IS NOT NULL) AS asked
FROM agentzaaheen.email_classifications
WHERE tenant_id = $1 AND project_id = $2 AND model_outcome = ANY($3::text[])
"""
_ASK = """
UPDATE agentzaaheen.email_classifications SET retriage_asked_at = $3
WHERE tenant_id = $1 AND project_id = $2 AND retriage_asked_at IS NULL AND model_outcome = ANY($4::text[])
    AND id IN (SELECT id FROM agentzaaheen.email_classifications
        WHERE tenant_id = $1 AND project_id = $2 AND retriage_asked_at IS NULL
            AND model_outcome = ANY($4::text[])
        ORDER BY classified_at DESC, id LIMIT $5)
RETURNING id
"""
_ASKED = """
SELECT m.id, m.connector, m.sender, m.subject, m.body, jsonb_array_length(m.attachments) AS attachments,
    m.spf, m.dkim, m.dmarc, m.auto_submitted, m.list_id, m.precedence, m.reply_to, m.reply_to_flag,
    (SELECT count(*) FROM agentzaaheen.email_messages AS t
        WHERE t.tenant_id = m.tenant_id AND t.project_id = m.project_id AND t.connector = m.connector
            AND t.provider_thread_id = m.provider_thread_id AND t.received_at <= m.received_at)
        AS thread_position,
    m.received_at, c.class AS mail_class, c.category, c.rule_ids
FROM agentzaaheen.email_classifications AS c
JOIN agentzaaheen.email_messages AS m
    ON m.tenant_id = c.tenant_id AND m.project_id = c.project_id AND m.id = c.message_id
WHERE c.tenant_id = $1 AND c.project_id = $2 AND m.connector = $3 AND c.retriage_asked_at IS NOT NULL
    AND c.model_outcome = ANY($4::text[])
ORDER BY m.received_at DESC, m.id
LIMIT $5
"""
_RETRIAGED = """
UPDATE agentzaaheen.email_classifications
SET class = $4, category = $5, rule_ids = $6, model = $7, model_outcome = $8, confidence = $9,
    retriage_asked_at = NULL, retriaged_at = $10
WHERE tenant_id = $1 AND project_id = $2 AND message_id = $3 AND retriage_asked_at IS NOT NULL
    AND model_outcome = ANY($11::text[])
RETURNING id
"""
_LOOKED = """
UPDATE agentzaaheen.email_classifications SET retriage_asked_at = NULL, retriaged_at = $4
WHERE tenant_id = $1 AND project_id = $2 AND message_id = $3 AND retriage_asked_at IS NOT NULL
RETURNING id
"""
_ASKED_FIELDS = ("received_at", "mail_class", "category", "rule_ids")


def _limit(limit: int, most: int) -> int:
    if not 1 <= limit <= most:
        raise ValueError(f"ask for 1 to {most} emails")
    return limit


def _waiting(record: asyncpg.Record) -> WaitingEmail:
    return WaitingEmail(**dict(record))


def _stored(record: asyncpg.Record) -> StoredEmail:
    return StoredEmail(**dict(record))


def _asked(record: asyncpg.Record) -> AskedEmail:
    found = dict(record)
    kept = {name: found.pop(name) for name in _ASKED_FIELDS}
    return AskedEmail(
        email=WaitingEmail(**found), received_at=kept["received_at"], mail_class=kept["mail_class"],
        category=kept["category"], rule_ids=tuple(kept["rule_ids"]),
    )  # fmt: skip


class EmailTriageRows:
    """The classes of the emails in the one workspace of its handle (ADR-039)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._key = (scope.tenant_id, scope.require_workspace())

    async def waiting(self, connector: str, limit: int = MAX_WAITING) -> list[WaitingEmail]:
        """Up to ``limit`` emails of ``connector`` with no class yet, oldest first."""
        name, most = check_connector(connector), _limit(limit, MAX_WAITING)
        async with self._scope.connection() as conn:
            return [_waiting(r) for r in await conn.fetch(_WAITING, *self._key, name, most)]

    async def save(self, found: Classification, audits: Sequence[AuditBuild] = ()) -> bool:
        """Keep one email's class and write its audit entries, in one transaction; False if it had one."""
        values = (found.message_id, found.mail_class, found.category, list(found.rule_ids), found.model,
                  found.model_outcome, found.confidence, found.classified_at)  # fmt: skip
        async with self._scope.write("an email's class") as conn:
            if not written(await conn.fetchval(_ADD, uuid4(), *self._key, *values)):
                return False
            for audit in audits:
                await append_in(conn, self._key[0], audit)
        return True

    async def counts(self, since: datetime, connector: str | None = None) -> dict[str, int]:
        """How many emails were given each class since ``since`` (every class named, 0 when none)."""
        require_aware(since)
        name = None if connector is None else check_connector(connector)
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_COUNTS, *self._key, since, name)
        found = {str(r["class"]): int(r["n"]) for r in rows}
        return {c: found.get(c, 0) for c in CLASS_NAMES}

    async def one(self, message_id: UUID) -> EmailForReview | None:
        """One stored email here with its class and rules, or ``None`` (not here, or not at all)."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_ONE, *self._key, message_id)
        if record is None:
            return None
        found = dict(record)
        return EmailForReview(**{**found, "rule_ids": tuple(found["rule_ids"])})

    async def newest(self, limit: int = MAX_NEWEST) -> list[StoredEmail]:
        """The newest ``limit`` stored emails here, with their class, newest first."""
        most = _limit(limit, MAX_NEWEST)
        async with self._scope.connection() as conn:
            return [_stored(r) for r in await conn.fetch(_NEWEST, *self._key, most)]

    async def retriage_counts(self) -> RetriageCounts:
        """How many emails here the model never classified: not asked about yet, and asked about."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_RETRIAGE_COUNTS, *self._key, list(UNREAD_BY_MODEL))
        if record is None:  # pragma: no cover  # an aggregate always answers one row
            return RetriageCounts(0, 0)
        return RetriageCounts(unread=int(record["unread"]), asked=int(record["asked"]))

    async def ask_retriage(
        self, at: datetime, audit: Callable[[int], AuditBuild], limit: int = MAX_ASK
    ) -> int:
        """Mark up to ``limit`` emails the model never classified (newest first); how many, audited at once.

        ``audit`` is handed the count and gives the entry written in the same transaction.
        """
        require_aware(at)
        most = _limit(limit, MAX_ASK)
        async with self._scope.write("an ask to look at emails again") as conn:
            marked = await conn.fetch(_ASK, *self._key, at, list(UNREAD_BY_MODEL), most)
            await append_in(conn, self._key[0], audit(len(marked)))
        return len(marked)

    async def asked(self, connector: str, limit: int) -> list[AskedEmail]:
        """Up to ``limit`` emails of ``connector`` waiting for another look, newest first."""
        name, most = check_connector(connector), _limit(limit, MAX_WAITING)
        async with self._scope.connection() as conn:
            rows = await conn.fetch(_ASKED, *self._key, name, list(UNREAD_BY_MODEL), most)
        return [_asked(r) for r in rows]

    async def save_retriage(
        self,
        message_id: UUID,
        found: Classification | None,
        at: datetime,
        audits: Sequence[AuditBuild] = (),
    ) -> bool:
        """Keep what another look found (``None``: only that it was taken), audited; False if not asked.

        ``found`` replaces the class (the database refuses a lower one); its ``classified_at`` is ignored:
        the first class's time stays, and ``at`` is kept as the time of this look.
        """
        require_aware(at)
        async with self._scope.write("another look at an email's class") as conn:
            if found is None:
                done = await conn.fetchval(_LOOKED, *self._key, message_id, at)
            else:
                done = await conn.fetchval(
                    _RETRIAGED, *self._key, message_id, found.mail_class, found.category,
                    list(found.rule_ids), found.model, found.model_outcome, found.confidence, at,
                    list(UNREAD_BY_MODEL),
                )  # fmt: skip
            if not written(done):
                return False
            for audit in audits:
                await append_in(conn, self._key[0], audit)
        return True


__all__ = [
    "CLASS_NAMES",
    "MAX_ASK",
    "MAX_NEWEST",
    "MAX_WAITING",
    "UNREAD_BY_MODEL",
    "AskedEmail",
    "Classification",
    "EmailForReview",
    "EmailTriageRows",
    "RetriageCounts",
    "StoredEmail",
    "WaitingEmail",
]
