"""The tenant's model hosts: the one-time import of ``--model-url``, and the read-only view (ADR-046 slice 1).

ADR-046 moves the model host out of the code and into the tenant's own rows
(``model_hosts`` and ``model_assignments``, migration 0037). Slice 1 recorded
the address given at start in the new rows, once; from slice 2 those rows
route every call (``core.policy.model_routes``):

- :func:`first_host` says what row today's flags amount to. The caller (the
  dashboard) cleans the address and says whether it is trusted with customer
  data by today's own rule: ``private`` only for our own server through the
  tunnel, or the laptop's own model at ``http://127.0.0.1``. Our server also
  answers web search. Over https the dashboard opens the server model's key
  and Cloudflare's token for every call (while either is unsaved a call stops
  as ``net.auth``), so an https row names both vault slots, saved yet or not.
  A plain-http row (a model on this machine, ``127.0.0.1``) names no Access
  slot, ever: the token only means anything through the tunnel. It names the
  key slot only when the install says its own model needs a key
  (``local_key``: our server's llama-servers answer only calls that carry it;
  loopback never leaves the machine). Nothing is opened, copied or sealed again.
- :func:`import_model_host` writes that row and its jobs (chat at level 2 and
  2b, meaning, and search when our server answers it) with one audit entry,
  actor ``system:model-import``, only while the tenant has no host at all, so
  every later start writes nothing.
- An install whose meaning model and search answer at their own addresses
  (our server: one llama-server for chat, one for meaning, and SearXNG, each
  on its own loopback port) gives those as a :class:`JobAddress` each;
  :func:`first_hosts` then makes one row per address (``local-gemma`` for
  chat, ``local-meaning``, ``local-search``), each doing only its own jobs,
  written together under the same one audit entry. From then on Customize →
  Models is in charge: moving a job to another machine is a change there,
  never in code.
- :class:`ModelHosts` reads them back for the Customize page: the label,
  kind, host name, trust, uses, jobs and the last test. Never an address with
  a path, a key, or the slots' names.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal, get_args
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.policy.model_key import CONNECTOR as KEY_CONNECTOR
from agentzaaheen.core.policy.model_key import NAME as KEY_NAME
from agentzaaheen.core.policy.server_token import CONNECTOR as ACCESS_CONNECTOR
from agentzaaheen.core.policy.server_token import NAME as ACCESS_NAME
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import (
    Database,
    HostKind,
    HostTrust,
    HostUse,
    ModelHostRow,
    ModelHostRows,
    ModelJob,
)

IMPORTER = "system:model-import"
IMPORTED = "model_host.imported"  # the audit action, written once per tenant
IMPORT_LABEL = "local-gemma"  # the label logs and records already use for this model
IMPORT_UPSTREAM = "local"  # what is sent today as the model's name (llama-server ignores it)
MEANING_LABEL = "local-meaning"  # the meaning model at its own address (our server's second llama-server)
SEARCH_LABEL = "local-search"  # SearXNG at its own address
SEARXNG_MODEL = "searxng"  # a search engine has no model: the row still names one (0037)
KEY_REF = f"{KEY_CONNECTOR}/{KEY_NAME}"
ACCESS_REF = f"{ACCESS_CONNECTOR}/{ACCESS_NAME}"
LOOPBACK = "127.0.0.1"  # the one plain-http address the model client accepts (never ``localhost``)
USES: tuple[HostUse, ...] = get_args(HostUse)
JOBS: tuple[ModelJob, ...] = get_args(ModelJob)


def first_host(  # noqa: PLR0913  # the address, today's rule, when, its id, and the local key
    base_url: str,
    *,
    private: bool,
    search: bool,
    now: datetime,
    host_id: UUID | None = None,
    local_key: bool = False,
) -> tuple[ModelHostRow, tuple[ModelJob, ...]]:
    """The host row and jobs today's ``--model-url`` amounts to. ``base_url`` is already cleaned.

    ``private`` and ``search`` are today's rule's answers (our server, or the laptop's own model). Over
    https both of today's vault slots are named (each is opened for each call, as before, saved or not).
    Over plain http the Access token is never named; the key slot is named only with ``local_key`` (the
    install's own model answers only calls with its key) and only for ``127.0.0.1``, which never leaves
    the machine.
    """
    uses: frozenset[HostUse] = frozenset({"chat", "embed", "search"} if search else {"chat", "embed"})
    jobs: tuple[ModelJob, ...] = (
        ("level2", "level2b", "embed", "search") if search else ("level2", "level2b", "embed")
    )
    access = urlsplit(base_url).scheme == "https"
    key = access or (local_key and is_local_http(base_url))
    row = ModelHostRow(
        host_id=host_id or uuid4(),
        label=IMPORT_LABEL,
        kind="openai_compatible",
        base_url=base_url,
        upstream_model=IMPORT_UPSTREAM,
        uses=uses,
        trust="private" if private else "cloud",
        auth="bearer_access" if access else "bearer" if key else "none",
        key_ref=KEY_REF if key else None,
        access_ref=ACCESS_REF if access else None,
        changed_by=IMPORTER,
        changed_at=now,
        created_at=now,
    )
    return row, jobs


def is_local_http(base_url: str) -> bool:
    """Whether ``base_url`` is plain http to this machine (``127.0.0.1``), where a key may go."""
    parts = urlsplit(base_url)
    return parts.scheme == "http" and parts.hostname == LOOPBACK


@dataclass(frozen=True)
class JobAddress:
    """One job's own address at the first start (already cleaned), and today's rule's trust for it."""

    base_url: str
    private: bool


HostSet = list[tuple[ModelHostRow, tuple[ModelJob, ...]]]


def first_hosts(  # noqa: PLR0913  # the chat's address, today's rule, when, the own addresses, the key
    base_url: str,
    *,
    private: bool,
    search: bool,
    now: datetime,
    embed: JobAddress | None = None,
    searcher: JobAddress | None = None,
    local_key: bool = False,
) -> HostSet:
    """The hosts and jobs the first start amounts to: :func:`first_host`, less the jobs given their own.

    With no own address this is exactly :func:`first_host`. ``embed`` moves meaning to its own host
    (``local-meaning``, the same upstream name); ``searcher`` moves search to a SearXNG host
    (``local-search``), whatever ``search`` says. Each own host follows the same slots rule (both over
    https; over plain http the key slot only with ``local_key``), has its own trust, and does only its
    one job. ``local_key`` names the key slot for the model servers only (chat and meaning): SearXNG
    takes no key.
    """
    chat, jobs = first_host(
        base_url, private=private, search=search and searcher is None, now=now, local_key=local_key
    )
    hosts: HostSet = []
    if embed is not None:
        chat, jobs = replace(chat, uses=chat.uses - {"embed"}), tuple(j for j in jobs if j != "embed")
        hosts.append(_own_host(embed, "embed", MEANING_LABEL, IMPORT_UPSTREAM, now, local_key=local_key))
    if searcher is not None:
        hosts.append(_own_host(searcher, "search", SEARCH_LABEL, SEARXNG_MODEL, now, local_key=False))
    return [(chat, jobs), *hosts]


def _own_host(  # noqa: PLR0913  # the address, its job, label and model name, when, and the local key
    address: JobAddress,
    job: Literal["embed", "search"],
    label: str,
    upstream: str,
    now: datetime,
    *,
    local_key: bool,
) -> tuple[ModelHostRow, tuple[ModelJob, ...]]:
    """One job's own imported host: the slots rule of :func:`first_host`, its own label, kind and job."""
    row, _ = first_host(address.base_url, private=address.private, search=False, now=now, local_key=local_key)
    kind: HostKind = "searxng" if job == "search" else "openai_compatible"
    return replace(row, label=label, kind=kind, upstream_model=upstream, uses=frozenset({job})), (job,)


async def import_model_host(  # noqa: PLR0913  # the database, whose, the address, today's rule, when, own ones
    db: Database,
    tenant_id: UUID,
    base_url: str,
    *,
    private: bool,
    search: bool,
    now: datetime,
    embed: JobAddress | None = None,
    searcher: JobAddress | None = None,
    local_key: bool = False,
) -> bool:
    """Write the tenant's first host (or hosts) from today's flags, once; True if written now.

    A tenant that has any host already (an earlier start, or one the owner added) gets nothing, and
    nothing is logged. ``embed`` and ``searcher`` give meaning and search their own hosts
    (:func:`first_hosts`); all are written together, under one audit entry, or none. ``local_key`` names
    our server model's key slot on the model servers at ``127.0.0.1`` (:func:`first_host`).
    """
    hosts = first_hosts(
        base_url, private=private, search=search, now=now, embed=embed, searcher=searcher, local_key=local_key
    )
    row, jobs = hosts[0]
    draft = AuditDraft(
        at=now,
        actor=IMPORTER,
        action=IMPORTED,
        outcome=AuditOutcome.INFO,
        reason_code="model_host.from_model_url",
        correlation_id=uuid4(),
        target_ref=f"model_host:{row.host_id}",
        details={
            "label": row.label,
            "trust": row.trust,
            "uses": ",".join(u for u in USES if u in row.uses),
            "auth": row.auth,
            "jobs": ",".join(jobs),
            # every host written, with its trust and jobs (one entry for the whole first set)
            "hosts": ",".join(f"{host.label}:{host.trust}:{'+'.join(done)}" for host, done in hosts),
        },
    )
    if not await ModelHostRows(db.scoped(tenant_id)).import_set(hosts, Ledger(db, tenant_id).chained(draft)):
        return False
    for host, _ in hosts:
        say(
            get_logger("agentzaaheen.model_hosts"),
            "model_host_imported",
            model=host.label,
            kind=host.trust,
            host=urlsplit(host.base_url).hostname or "",
        )
    return True


@dataclass(frozen=True)
class HostSummary:
    """One host as the Customize page shows it: never a key, a slot's name, a path or a full address.

    From slice 4 the page also shows the last test's warnings, whether customer data may go to the host
    right now (``data_allowed``), whether it is a known cloud (never marked private) and whether it is
    the host imported from ``--model-url``. From slice 6 it shows the owner's price, if the host has one.
    """

    label: str
    kind: HostKind
    host: str
    trust: HostTrust
    uses: tuple[HostUse, ...]
    jobs: tuple[ModelJob, ...]
    context_tokens: int | None
    embed_dims: int | None
    verdict: str | None
    tested_at: datetime | None
    warnings: tuple[str, ...] = ()
    data_allowed: bool = False
    known_cloud: bool = False
    imported: bool = False
    price_in_usd: str | None = None  # the owner's price per million tokens in (slice 6), as kept
    price_out_usd: str | None = None


class ModelHosts:
    """The tenant's model hosts, read only (added by the importer; changed nowhere yet)."""

    def __init__(self, db: Database, tenant_id: UUID) -> None:
        self._rows = ModelHostRows(db.scoped(tenant_id))

    async def read(self) -> list[HostSummary]:
        """Every host that is not removed, oldest first, with the jobs it does."""
        hosts = await self._rows.hosts()
        assigned = await self._rows.assignments()
        return [
            HostSummary(
                label=row.label,
                kind=row.kind,
                host=urlsplit(row.base_url).hostname or "",
                trust=row.trust,
                uses=tuple(u for u in USES if u in row.uses),
                jobs=tuple(j for j in JOBS if assigned.get(j) == row.host_id),
                context_tokens=row.context_tokens,
                embed_dims=row.embed_dims,
                verdict=row.verdict,
                tested_at=row.tested_at,
            )
            for row in hosts
            if row.removed_at is None
        ]
