"""Which model host does each job, and whether customer data may go to it (ADR-046 slice 2).

Slice 1 recorded the tenant's model hosts (``model_hosts``) and their jobs
(``model_assignments``). From slice 2 those rows decide:

- :func:`resolve` turns the rows into a :class:`ModelRoutes`: the host for
  each job (chat at level 2 and 2b, meaning, search). A removed host does no
  job. A tenant with no live, assigned host gets ``None``, and the caller uses
  :func:`from_model_url`, which is exactly what ``--model-url`` did before
  (kept working this slice; removed in slice 9).
- :func:`data_allowed` is the one answer to "may this kind of data go to this
  host?". Every gate asks it: folder passages with a chat question, the
  agents' ``folder.search``, and our own search (SearXNG). No call site
  decides on its own.

``data_allowed`` fails closed. No host, a ``cloud`` host, a cloud door
(Anthropic, OpenAI), a test that did not pass, or a test older than 7 days:
all say no. A host nobody has tested says no too, with one exception kept for
parity with today: the host the one-time import wrote from ``--model-url``
(actor ``system:model-import``, never signed) counts as private when its row
says ``private``, because that is the trust today's rule gave it. The Test
(slice 3) is what fills in the verdict and its time, so the 7-day rule only
starts to bite once hosts are tested; slice 4 lets the owner mark a host
private, and only after a passed test.

What is sent to a host is its own **upstream model name** (``local`` for the
imported host, so the request bytes are what they were). Logs and records keep
using the host's **label**.

Slice 5: :func:`meaning_model` says which meaning model the meaning host gives
and its size (from the host's last test), so every meaning is kept and searched
with ``<name>@<size>`` and two models' numbers are never compared (threat T6).

Slice 6: the model map's levels run on the hosts the owner chose. Level 2 is
the ``level2`` job, level 3 ``level3`` and level 4 ``level4`` (:data:`LEVEL_JOBS`).
:class:`RowLevels` answers "which host does this level right now?" for the
gateway's ``HostedAsk``, reading the rows **at the moment of the ask**; a level
no host does is "did not run", never another level's host. :func:`level_entry`
says what the gateway weighs: the host's label, whether it is ``cloud`` (any
host customer data may not go to right now, by ``data_allowed``: fails closed)
and its price (the owner's, or the pinned Claude price for the Anthropic door
on a pinned Claude model).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from agentzaaheen.core.llm_gateway import MODELS, ClaudeDoor, ModelEntry, Price
from agentzaaheen.core.llm_gateway.meaning import MeaningModel
from agentzaaheen.core.policy.model_hosts import IMPORTER, JobAddress, first_hosts
from agentzaaheen.core.sdk import ModelLevel, get_logger, say
from agentzaaheen.core.store import (
    Database,
    HostKind,
    HostTrust,
    HostUse,
    ModelHostRow,
    ModelHostRows,
    ModelJob,
    StoreError,
)

HostData = Literal["customer_data", "search_words", "documents"]
"""What would be sent: ``customer_data`` (folder passages, ``folder.search``), ``search_words``, or
``documents`` (the knowledge bank's passages, sent to the meaning host to be read for meaning).

Search words are public-class data in ADR-046, so slice 7 lets any search host have them. Until then
our own search answers only on a private host, as it did only on our own server. Documents are the
tenant's own (product documents, internal ones for its Board), so they need a private host too.
"""
RouteSource = Literal["rows", "model_url"]
PASSED = "model_host.passed"  # the Test's verdict when every step passed (slice 3)
STALE_AFTER = timedelta(days=7)  # a passed test older than this no longer counts
CLOUD_DOORS: frozenset[HostKind] = frozenset({"anthropic", "openai_cloud"})
CHAT_JOB: ModelJob = "level2"
EMBED_JOB: ModelJob = "embed"
SEARCH_JOB: ModelJob = "search"
# The meaning model behind the imported host (our own server's, F12 slice 3): every meaning kept before
# slice 5 was EmbeddingGemma's, at its full size, so that host keeps that name and needs no re-reading.
IMPORTED_MEANING = "embeddinggemma-300m"
IMPORTED_MEANING_SIZE = 768
# The model map's levels and the job that says which host runs each (slice 6). Level 2b is a second chat
# job of the same level (drafts); levels 0 and 1 have no host (plain code, and Laya, not built).
LEVEL_JOBS: Mapping[ModelLevel, ModelJob] = {
    ModelLevel.LOCAL: "level2",
    ModelLevel.SONNET: "level3",
    ModelLevel.OPUS: "level4",
}
# The pinned Claude ids and their prices: the Anthropic door's price when the owner typed none.
_CLAUDE_PRICES: Mapping[str, Price] = {
    entry.model_id: entry.price for entry in MODELS.values() if entry.cloud and entry.price is not None
}


@dataclass(frozen=True)
class ModelHost:
    """One model host as a call needs it: where, the name to send, the trust and which vault slots.

    ``key_ref`` and ``access_ref`` name vault slots (``connector/name``); the caller opens them for each
    call, as before, and never keeps the secret. ``imported`` marks the host written from
    ``--model-url`` (or, with no rows, read straight from it).
    """

    label: str
    kind: HostKind
    base_url: str
    upstream_model: str
    trust: HostTrust
    uses: frozenset[HostUse]
    key_ref: str | None = None
    access_ref: str | None = None
    verdict: str | None = None
    tested_at: datetime | None = None
    answered_model: str | None = field(default=None, compare=False)  # the last test's answer named it
    embed_dims: int | None = field(default=None, compare=False)  # the last test's meaning size
    imported: bool = False
    host_id: UUID | None = field(default=None, compare=False)
    price_in_usd: Decimal | None = field(default=None, compare=False)  # the owner's price, per million
    price_out_usd: Decimal | None = field(default=None, compare=False)

    @property
    def host(self) -> str:
        """The host name alone, for log lines (never a path or a key)."""
        return urlsplit(self.base_url).hostname or ""


@dataclass(frozen=True)
class ModelRoutes:
    """The host for each job that has one, and whether it came from the rows or from ``--model-url``."""

    by_job: Mapping[ModelJob, ModelHost]
    source: RouteSource

    def host_for(self, job: ModelJob) -> ModelHost | None:
        """The host that does ``job``, or ``None`` when no host does it."""
        return self.by_job.get(job)

    @property
    def chat(self) -> ModelHost | None:
        """The chat's host (level 2): the dashboard chat, asked agents and the scout."""
        return self.host_for(CHAT_JOB)

    @property
    def embed(self) -> ModelHost | None:
        """The meaning model's host."""
        return self.host_for(EMBED_JOB)

    @property
    def search(self) -> ModelHost | None:
        """Our own search's host (SearXNG), if any."""
        return self.host_for(SEARCH_JOB)


NO_ROUTES = ModelRoutes({}, "model_url")  # no rows and no --model-url: no model at all


def host_from_row(row: ModelHostRow) -> ModelHost:
    """One stored host as a call (or the Test) needs it."""
    return ModelHost(
        label=row.label,
        kind=row.kind,
        base_url=row.base_url,
        upstream_model=row.upstream_model,
        trust=row.trust,
        uses=row.uses,
        key_ref=row.key_ref,
        access_ref=row.access_ref,
        verdict=row.verdict,
        tested_at=row.tested_at,
        answered_model=row.answered_model,
        embed_dims=row.embed_dims,
        imported=row.changed_by == IMPORTER and row.step_up_at is None,
        host_id=row.host_id,
        price_in_usd=row.price_in_usd,
        price_out_usd=row.price_out_usd,
    )


def resolve(rows: Iterable[ModelHostRow], assignments: Mapping[ModelJob, UUID]) -> ModelRoutes | None:
    """The host for each assigned job from the tenant's rows; ``None`` when no live host does any job.

    A removed host does no job, even if an assignment still points at it.
    """
    live = {row.host_id: host_from_row(row) for row in rows if row.removed_at is None}
    by_job = {job: live[host_id] for job, host_id in assignments.items() if host_id in live}
    return ModelRoutes(by_job, "rows") if by_job else None


async def read_routes(db: Database, tenant_id: UUID) -> ModelRoutes | None:
    """The tenant's routes from its own rows (behind the tenant wall); ``None`` when it has none."""
    rows = ModelHostRows(db.scoped(tenant_id))
    return resolve(await rows.hosts(), await rows.assignments())


def from_model_url(  # noqa: PLR0913  # the address, today's rule, when, the two own addresses, the key
    base_url: str,
    *,
    private: bool,
    search: bool,
    now: datetime,
    embed: JobAddress | None = None,
    searcher: JobAddress | None = None,
    local_key: bool = False,
) -> ModelRoutes:
    """What ``--model-url`` meant before there were rows: the very hosts the one-time import writes.

    ``base_url`` is cleaned (or, when the model client refuses it, kept as given, so building a client
    still refuses it and says why); ``private`` and ``search`` are today's rule's answers. ``embed`` and
    ``searcher`` give meaning and search their own hosts, as the import does (:func:`first_hosts`), and
    ``local_key`` names our server model's key on the model servers at ``127.0.0.1``, as it does too.
    """
    hosts = first_hosts(
        base_url, private=private, search=search, now=now, embed=embed, searcher=searcher, local_key=local_key
    )
    return ModelRoutes({job: host_from_row(row) for row, jobs in hosts for job in jobs}, "model_url")


def data_allowed(host: ModelHost | None, data_class: HostData, *, now: datetime) -> bool:
    """Whether data of ``data_class`` may go to ``host``. Fails closed: anything unsure is no.

    Both classes need a private host this slice (see :data:`HostData`). A private host counts when its
    last test passed within :data:`STALE_AFTER`, or, untested, when it is the imported host (today's
    trust, kept until the Test exists).
    """
    del data_class  # both classes need the same today; slice 7 opens search words to any search host
    if host is None or host.trust != "private" or host.kind in CLOUD_DOORS:
        return False
    if host.tested_at is None:
        return host.verdict is None and host.imported
    return host.verdict == PASSED and now - host.tested_at <= STALE_AFTER


def meaning_model(host: ModelHost | None) -> MeaningModel | None:
    """Which meaning model ``host`` gives, and its size; ``None`` when that is not known (words only).

    The size is the one the host's last test read. The imported host is EmbeddingGemma (every meaning
    kept before was), at 768 until a test says otherwise. Any other host is named by its own label and
    the start of its id: a label can be used again once its host is removed, but an id never is, so a
    new host behind an old label never passes for the old one. A host never tested has no size, so it
    gives no meanings until it is tested.
    """
    if host is None:
        return None
    if host.imported:
        return MeaningModel(IMPORTED_MEANING, host.embed_dims or IMPORTED_MEANING_SIZE)
    if host.host_id is None or host.embed_dims is None:
        return None
    return MeaningModel(f"{host.label[:55]}.{host.host_id.hex[:8]}", host.embed_dims)


def same_host(one: ModelHost, other: ModelHost) -> bool:
    """Whether two views are the very same host: its row (when stored), address and model name."""
    return (one.host_id, one.base_url, one.upstream_model, one.label) == (
        other.host_id,
        other.base_url,
        other.upstream_model,
        other.label,
    )


def allowed_now(  # the host in use, the rows now, the job, the data, when
    used: ModelHost | None,
    routes: ModelRoutes | None,
    job: ModelJob,
    data_class: HostData,
    *,
    now: datetime,
) -> ModelHost | None:
    """``data_allowed`` at the moment of use (ADR-046 slice 4): the host as its row is now, or ``None``.

    ``used`` is the host a call would actually go to (its client was built for it); ``routes`` are the
    tenant's rows read just now (``None``: none, or they could not be read). Yes only when the job is
    still that very host and its row, as it is now, may have ``data_class``: a host whose test went
    stale or was refused, that lost its trust or was replaced, or whose job moved elsewhere closes at
    once, and a fresh pass opens without a restart. Fails closed.
    """
    if used is None or routes is None:
        return None
    current = routes.host_for(job)
    if current is None or not same_host(current, used):
        return None
    return current if data_allowed(current, data_class, now=now) else None


def host_price(host: ModelHost) -> Price | None:
    """What a call to ``host`` costs: the owner's price, else the pinned Claude price for the Anthropic door.

    ``None`` when neither is known: such a host is free only while customer data may go to it (it is the
    customer's own); as a cloud host the gateway refuses it, since the caps could not count it.
    """
    if host.price_in_usd is not None and host.price_out_usd is not None:
        return Price.owner(host.price_in_usd, host.price_out_usd)
    if host.kind == "anthropic":
        return _CLAUDE_PRICES.get(host.upstream_model)
    return None


def level_entry(host: ModelHost, level: ModelLevel, *, now: datetime) -> ModelEntry:
    """What the gateway weighs for ``level`` on ``host``: its label, whether it is cloud now, its price.

    ``cloud`` is the opposite of ``data_allowed`` at this moment: a host whose test went stale, that is
    not private, or is a cloud door, is cloud, so the gateway's customer-data check and the caps apply.
    """
    private = data_allowed(host, "customer_data", now=now)
    return ModelEntry(level, host.label, cloud=not private, price=None if private else host_price(host))


DoorOpener = Callable[[ModelHost], AbstractAsyncContextManager[ClaudeDoor]]
"""Opens a door to one host for one ask (``tools.dashboard_models.door_opener`` in real use)."""


@dataclass(frozen=True)
class LevelHost:
    """One level's host as the gateway asks it (``core.llm_gateway.Hosted``)."""

    entry: ModelEntry
    host: ModelHost
    opener: DoorOpener = field(compare=False, repr=False)

    def door(self) -> AbstractAsyncContextManager[ClaudeDoor]:
        """A door to this host for one ask."""
        return self.opener(self.host)


class RowLevels:
    """Which host does each level, read from the tenant's rows at the moment of each ask (slice 6).

    ``read`` reads the rows now (``None``: no host does any job). A level is done only by a live host
    assigned to its job, used for chat, whose last test passed; anything else, or rows that cannot be
    read, is no host (the run did not run). Never another level's host.
    """

    def __init__(
        self,
        read: Callable[[], Awaitable[ModelRoutes | None]],
        opener: DoorOpener,
        *,
        clock: Callable[[], datetime],
    ) -> None:
        self._read = read
        self._opener = opener
        self._clock = clock
        self._log = get_logger("agentzaaheen.model_hosts")

    async def hosted(self, level: ModelLevel) -> LevelHost | None:
        """The host doing ``level`` right now, or ``None``."""
        job = LEVEL_JOBS.get(level)
        if job is None:
            return None
        try:
            routes = await self._read()
        except StoreError as exc:
            say(self._log, "model_level_unreadable", code=exc.code.value)
            return None
        host = None if routes is None else routes.host_for(job)
        if host is None or "chat" not in host.uses or host.kind == "searxng" or host.verdict != PASSED:
            return None
        entry = level_entry(host, level, now=self._clock())
        say(
            self._log,
            "model_level_resolved",
            model_level=int(level),
            model=host.label,
            host=host.host,
            kind="cloud" if entry.cloud else "private",
        )
        return LevelHost(entry, host, self._opener)
