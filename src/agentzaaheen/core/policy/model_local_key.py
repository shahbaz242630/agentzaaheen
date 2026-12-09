"""Give the model servers on this machine our model's key, once, on a server with no passkey (ADR-046).

Our server's two llama-servers (chat on ``127.0.0.1:8766``, meaning on
``127.0.0.1:8767``) are started with ``--api-key-file``: a second lock behind
the Cloudflare tunnel, which also reaches them. So they answer only calls that
carry the key, even from the server itself. Before the key could go over plain
http to this machine, the first start imported their hosts with no key
(``auth="none"``); every call then came back ``401`` (``net.auth``).

:func:`key_local_hosts` mends that, in one transaction with one audit entry:

- it seals the key into the slot the hosts' ``key_ref`` names today for our
  server model's key (``server_model`` / ``api_key`` in the Agent Zaaheen
  workspace, :data:`~agentzaaheen.core.policy.model_hosts.KEY_REF`), unless
  that slot already holds this very key;
- it gives each host the importer wrote for a model server at
  ``http://127.0.0.1`` with no key (``openai_compatible``, never SearXNG,
  which takes none) that slot: ``auth="bearer"``. What a host is never
  changes in place (0037), so each is replaced by a copy with a new id, its
  jobs moved over. The copy is still the importer's row (so it keeps today's
  trust and the imported meaning model); its last test is cleared, because it
  was made without the key, and the daily re-test tests it again soon after
  the next start. A host the owner added on the Models page is theirs to
  change there, with their passkey, and is left alone.

The audit entry's actor is ``system:server-import``: there is no Windows Hello
on the server, and a one-time import from the service's own systemd
credentials is the exception the CEO accepted (5 Dec 2026, F21 log). Running
it again changes nothing and says so. The key is never logged, audited,
returned or compared other than in constant time.
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import SecretStr

from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.claude_key import KeySlot
from agentzaaheen.core.policy.connections import Sealer
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.model_hosts import IMPORTER, KEY_REF, is_local_http
from agentzaaheen.core.policy.model_key import CONNECTOR, NAME, model_key_problem
from agentzaaheen.core.sdk import SourceError, get_logger, say
from agentzaaheen.core.store import Database, ModelHostRow, ModelHostRows, SlotKey

SERVER_IMPORTER = "system:server-import"
KEYED = "model_host.local_key"  # the audit action
ENVIRONMENT = "production"  # the slot's environment, as the dashboard's own model key slot has it


class LocalKeyVerdict(StrEnum):
    """How it ended. Safe to log and show."""

    DONE = "model_host.local_key_done"  # the key and/or the hosts were written now
    NOTHING_TO_DO = "model_host.local_key_unchanged"  # the same key is sealed and every host names it
    BAD_KEY = "model_host.local_key_bad_key"  # the credential is not a key our model could have
    CHANGED_MEANWHILE = "model_host.local_key_changed"  # a host changed while this ran: nothing written


@dataclass(frozen=True)
class LocalKeyResult:
    """What was done: never the key. ``hosts`` are the labels given the key slot now."""

    verdict: LocalKeyVerdict
    sealed: bool = False
    hosts: tuple[str, ...] = ()
    why: str | None = None  # for ``BAD_KEY``: why, in a few words


def needs_key(row: ModelHostRow) -> bool:
    """Whether ``row`` is an imported model server at ``127.0.0.1`` that names no key yet."""
    return (
        row.removed_at is None
        and row.kind == "openai_compatible"
        and row.auth == "none"
        and row.changed_by == IMPORTER
        and row.step_up_at is None
        and is_local_http(row.base_url)
    )


def keyed(row: ModelHostRow, now: datetime) -> ModelHostRow:
    """``row``'s copy that carries our model's key: a new id, the importer's still, its test cleared."""
    return replace(
        row,
        host_id=uuid4(),
        auth="bearer",
        key_ref=KEY_REF,
        access_ref=None,
        context_tokens=None,
        embed_dims=None,
        verdict=None,
        tested_at=None,
        answered_model=None,
        changed_at=now,
        created_at=now,
    )


async def holds(slot: KeySlot, key: SecretStr) -> bool:
    """Whether ``slot`` already holds exactly ``key`` (an empty or unopenable slot does not)."""
    try:
        saved = await slot.open()
    except SourceError:
        return False
    return hmac.compare_digest(
        saved.get_secret_value().encode("utf-8"), key.get_secret_value().encode("utf-8")
    )


async def key_local_hosts(  # noqa: PLR0913  # the database, whose, where the key lives, the key, how, when
    db: Database,
    tenant_id: UUID,
    workspace_id: UUID,
    key: SecretStr,
    *,
    slot: KeySlot,
    sealer: Sealer,
    now: datetime,
) -> LocalKeyResult:
    """Seal ``key`` in our model's key slot and give the imported local model servers that slot; once.

    ``slot`` is that very slot (``server_model`` / ``api_key`` in ``workspace_id``), used only to see
    whether it already holds ``key``; ``sealer`` seals it for the store to keep with the hosts.
    """
    log = get_logger("agentzaaheen.model_hosts")
    if (problem := model_key_problem(key.get_secret_value())) is not None:
        say(log, "model_local_key_decided", verdict=LocalKeyVerdict.BAD_KEY.value)
        return LocalKeyResult(LocalKeyVerdict.BAD_KEY, why=problem)
    rows = ModelHostRows(db.scoped(tenant_id, workspace_id))
    # By label, so the result, the audit entry and the log read the same on every run.
    targets = sorted((row for row in await rows.hosts() if needs_key(row)), key=lambda row: row.label)
    same = await holds(slot, key)
    if same and not targets:
        say(log, "model_local_key_decided", verdict=LocalKeyVerdict.NOTHING_TO_DO.value)
        return LocalKeyResult(LocalKeyVerdict.NOTHING_TO_DO)
    where = SlotKey(tenant_id, workspace_id, CONNECTOR, NAME, ENVIRONMENT)
    # It makes our server's model answer, so it is not a read-only key (as the dashboard seals it).
    sealed = None if same else sealer.seal(where, key, expires_at=None, access="read_write")
    replacements = [(row.host_id, keyed(row, now)) for row in targets]
    labels = tuple(row.label for row in targets)
    draft = AuditDraft(
        at=now,
        actor=SERVER_IMPORTER,
        action=KEYED,
        outcome=AuditOutcome.INFO,
        reason_code="model_host.from_server_credential",
        correlation_id=uuid4(),
        project_id=workspace_id,
        target_ref=f"credential:{CONNECTOR}:{NAME}",
        details={"sealed": sealed is not None, "hosts": ",".join(labels)},
    )
    if not await rows.key_in_place(replacements, sealed, Ledger(db, tenant_id).chained(draft)):
        say(log, "model_local_key_decided", verdict=LocalKeyVerdict.CHANGED_MEANWHILE.value)
        return LocalKeyResult(LocalKeyVerdict.CHANGED_MEANWHILE)
    say(log, "model_local_key_decided", verdict=LocalKeyVerdict.DONE.value)
    return LocalKeyResult(LocalKeyVerdict.DONE, sealed=sealed is not None, hosts=labels)
