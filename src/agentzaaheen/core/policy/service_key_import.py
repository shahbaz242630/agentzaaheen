"""Seal our server's credential-only keys into the page's own slots, once (ADR-047 slice 5b-1).

Our hand-made server holds seven keys only as systemd credentials: the Exa
and Tavily search keys, the Healthchecks read key, the Grafana write token
(the service keys, :mod:`agentzaaheen.core.policy.service_keys`) and the ntfy
topic, the Healthchecks briefing ping and the checker's D1 read key with its
id (the alert keys, :mod:`agentzaaheen.core.policy.alert_keys`). The
self-host bundle has no systemd credentials, so a move would drop them.
:func:`import_server_keys` seals each one present into **exactly the slot the
page uses** for it, so after the move the page shows it saved and the
dashboard reads it from the vault at start:

- every value is checked by the page's own rule first; one that fails it is
  not sealed, and said;
- a setting whose slot already holds a value (saved on the page, or by an
  earlier run) is left as it is: "already in the vault, ignored". So running
  it twice changes nothing, and a value the owner saved is never replaced;
- everything is written in **one transaction**, with **one audit entry per
  key** (the page's own action, ``settings.alert_key`` or
  ``settings.service_key``, ``change: import``), never with a value. Nothing
  is logged, audited or returned but names and verdicts.

The audit entries' actor is ``system:server-import``. This is the **third and
last** use of that passkey-less actor, accepted by the CEO in ADR-SEC-018 §5
(10 Dec 2026): it bypasses the owner's passkey for these values only because
the very same values are already trusted on this box as root-provided systemd
credentials. Run only by hand, from the service's own credentials
(``tools.import_connector_keys --from-credentials --service-keys``). No further
uses: any other key enters through the page.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import SecretStr

from agentzaaheen.core.policy import alert_keys, service_keys
from agentzaaheen.core.policy.alert_keys import AlertSetting, AlertValue, alert_problem
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.connections import Sealer
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.model_local_key import ENVIRONMENT, SERVER_IMPORTER
from agentzaaheen.core.policy.service_keys import ServiceSetting, service_problem
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Database, SealedRow, SealedSecrets, SlotKey

IMPORT_REASON = "settings.from_server_credential"


class ImportVerdict(StrEnum):
    """How one key's import ended. Safe to log and show."""

    IMPORTED = "settings.imported"
    ALREADY = "settings.already_in_vault"  # left as it is: saved on the page or by an earlier run
    BAD_VALUE = "settings.bad_value"  # the page's own rule refuses it; nothing sealed


@dataclass(frozen=True)
class WantedKey:
    """One credential-only key found on the server: its page setting, where it came from, its values.

    ``values`` are by slot name, in the page's own order (the key first). ``problem`` is the page
    rule's verdict code when the value cannot be that setting; it is then never sealed.
    """

    connector: str
    setting: str
    source: str
    values: Mapping[str, SecretStr]
    problem: str | None

    @property
    def label(self) -> str:
        """``connector:setting``, as the audit's target names it."""
        return f"{self.connector}:{self.setting}"

    def __repr__(self) -> str:
        return f"WantedKey({self.label!r}, source={self.source!r}, problem={self.problem!r})"

    __str__ = __repr__


def alert_wanted(setting: AlertSetting, value: AlertValue, source: str) -> WantedKey:
    """An alert key found among the credentials (the checker's with its id), checked by the page's rule."""
    names = alert_keys.SLOTS[setting]
    values = {names[0]: value.secret}
    if setting is AlertSetting.CHECKER:
        values[alert_keys.CHECKER_DB_SLOT] = SecretStr(value.checker_db or "")
    problem = alert_problem(setting, value)
    return WantedKey(
        alert_keys.CONNECTOR, setting.value, source, values, None if problem is None else problem.value
    )


def service_wanted(setting: ServiceSetting, value: SecretStr, source: str) -> WantedKey:
    """A service key found among the credentials, checked by the page's rule."""
    problem = service_problem(value)
    return WantedKey(
        service_keys.CONNECTOR,
        setting.value,
        source,
        {service_keys.SLOTS[setting]: value},
        None if problem is None else problem.value,
    )


@dataclass(frozen=True)
class ImportedKey:
    """What happened to one key: never its value."""

    label: str
    source: str
    verdict: ImportVerdict
    problem: str | None = None


_ACTIONS = {alert_keys.CONNECTOR: alert_keys.AUDIT_ACTION, service_keys.CONNECTOR: service_keys.AUDIT_ACTION}


async def import_server_keys(  # noqa: PLR0913  # the database, whose, where, what, how to seal, when
    db: Database,
    tenant_id: UUID,
    workspace_id: UUID,
    wanted: Sequence[WantedKey],
    *,
    sealer: Sealer,
    now: datetime,
) -> list[ImportedKey]:
    """Seal every usable key of ``wanted`` whose slots are empty, one audit entry each, in one transaction."""
    log = get_logger("agentzaaheen.services")
    ledger = Ledger(db, tenant_id)
    usable = [key for key in wanted if key.problem is None]
    groups = []
    for key in usable:
        rows: list[SealedRow] = [
            sealer.seal(
                SlotKey(tenant_id, workspace_id, key.connector, name, ENVIRONMENT),
                value,
                expires_at=None,
                access="read_write",  # each reaches or spends at a service: not a key we call read-only
            )
            for name, value in key.values.items()
        ]
        draft = AuditDraft(
            at=now,
            actor=SERVER_IMPORTER,
            action=_ACTIONS[key.connector],
            outcome=AuditOutcome.INFO,
            reason_code=IMPORT_REASON,
            correlation_id=uuid4(),
            project_id=workspace_id,
            target_ref=f"credential:{key.label}",
            details={"change": "import", "source": key.source},
        )
        groups.append((rows, ledger.chained(draft)))
    written = await SealedSecrets(db.scoped(tenant_id, workspace_id)).put_absent(groups) if groups else []
    done = dict(zip((key.label for key in usable), written, strict=True))
    results: list[ImportedKey] = []
    for key in wanted:
        if key.problem is not None:
            result = ImportedKey(key.label, key.source, ImportVerdict.BAD_VALUE, key.problem)
        else:
            result = ImportedKey(
                key.label, key.source, ImportVerdict.IMPORTED if done[key.label] else ImportVerdict.ALREADY
            )
        say(log, "server_key_imported", setting=key.label, verdict=result.verdict.value)
        results.append(result)
    return results
