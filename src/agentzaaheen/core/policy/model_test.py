"""The model host Test: is this host fit to do its jobs? (ADR-046 slice 3, Decision 4).

One Test, run from the command line now (``tools.model_check``), from the
Models page later (slice 4), and again **daily** for every host. The probe
(``core.net.model_probe``, handed in through :data:`ProbeOpener`) checks the
address before a byte leaves, then the Test asks, as the host's jobs need:

1. ``GET /v1/models``: the names offered. Optional: a host (or a tunnel in
   front of it) that does not list them is "not listed", not a failure; only
   an address refusal, a redirect or an outage there ends the test.
2. The context length: llama.cpp's ``/props``, vLLM's ``max_model_len``, or
   Ollama's ``/api/show``, else "not measured". Optional, like the list. A chat
   host measured under 8,192 tokens is refused; under 16,384 it is warned.
3. Chat hosts: a five-token completion with fixed words; the answer's ``model``
   field is kept (never the text), and a later test warns when it changes.
4. Meaning hosts: one fixed word's meaning; its length is kept (at most 2,000).
5. Search hosts: a test search must answer with a ``results`` list.

Every host has at least one required step (it is used for something). The
verdict is ``model_host.passed`` or ``model_host.refused_<reason>``. A host
that could not be reached (a timeout, no connection, a 5xx or 429) is
reported but **not written**: its last result stands until it is 7 days old
(``data_allowed``), so a short outage never turns a host off, and a long one
does. Every other refusal is written at once.

The owner may start at most 5 tests per 10 minutes per tenant; the daily
re-test is not counted. Log lines carry the host's label and name, our own
codes and the HTTP status: never an address's path, a key, or an answer.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Literal, Protocol
from uuid import UUID

from agentzaaheen.core.policy.model_routes import PASSED, ModelHost, host_from_row
from agentzaaheen.core.sdk import SourceError, elapsed_ms, get_logger, say
from agentzaaheen.core.store import Database, HostFindings, HostKind, ModelHostRows

MIN_CONTEXT = 8_192
WARN_CONTEXT = 16_384
MAX_EMBED_DIMS = 2_000
TESTS_PER_WINDOW = 5
TEST_WINDOW = timedelta(minutes=10)
RETEST_AFTER = timedelta(hours=23)  # the daily re-test, run hourly, tests a host whose test is this old

REFUSED_ADDRESS = "model_host.refused_address"
REFUSED_REDIRECT = "model_host.refused_redirect"
REFUSED_AUTH = "model_host.refused_auth"
REFUSED_UNAVAILABLE = "model_host.refused_unavailable"
REFUSED_STATUS = "model_host.refused_status"
REFUSED_BAD_ANSWER = "model_host.refused_bad_answer"
REFUSED_SMALL_CONTEXT = "model_host.refused_small_context"
REFUSED_EMBED_SIZE = "model_host.refused_embed_size"
REFUSED_KIND = "model_host.refused_kind"
RATE_LIMITED = "model_host.rate_limited"  # not a verdict: nothing was tested
# Not tested here: the Anthropic door speaks its own protocol. The OpenAI door speaks the OpenAI one, so it
# is tested like any OpenAI-compatible host (slice 6).
UNTESTED_KINDS: frozenset[HostKind] = frozenset({"anthropic"})
# Reported, never written: an outage keeps the last result (until it is stale); a cloud door is not tested.
NOT_WRITTEN = frozenset({REFUSED_UNAVAILABLE, REFUSED_KIND})

WARN_CONTEXT_SMALL = "model_host.warn_context_small"
WARN_CONTEXT_NOT_MEASURED = "model_host.warn_context_not_measured"
WARN_MODELS_NOT_LISTED = "model_host.warn_models_not_listed"
WARN_OLLAMA_WINDOW = "model_host.warn_ollama_window"  # set OLLAMA_CONTEXT_LENGTH: its default cuts prompts
WARN_DRIFTED = "model_host.warn_drifted"

Stage = Literal["limit", "address", "models", "context", "completion", "embed", "search", "done"]
ContextSource = Literal["props", "models", "ollama"]
TestSource = Literal["owner", "command", "daily"]

_TRANSIENT_CODES = frozenset({"net.timeout", "net.unavailable", "net.server_error", "net.rate_limited"})
_TOO_MANY = 429
_SERVER_ERRORS = 500
_REDIRECTS = range(300, 400)


class ModelListing(Protocol):
    """What the models list answered (``core.net.model_probe.ModelList``)."""

    @property
    def names(self) -> tuple[str, ...]:
        """The names offered."""
        ...

    def context_for(self, model: str) -> int | None:
        """The context length vLLM gave ``model``, if it said one."""
        ...


class Probe(Protocol):
    """The Test's probe client (``core.net.model_probe.ModelProbe``): only the fixed requests."""

    async def models(self) -> ModelListing:
        """``GET /v1/models``."""
        ...

    async def props_context(self) -> int | None:
        """llama.cpp's context length."""
        ...

    async def ollama_context(self, model: str) -> int | None:
        """Ollama's context length."""
        ...

    async def complete(self, model: str) -> str | None:
        """The tiny completion; the answer's model name."""
        ...

    async def embed_size(self, model: str) -> int:
        """One fixed word's meaning length."""
        ...

    async def search(self) -> int:
        """The test search's result count."""
        ...

    async def aclose(self) -> None:
        """Close the connection pool."""
        ...


ProbeOpener = Callable[[ModelHost], Awaitable[Probe]]
"""Checks the host's address and returns its probe, or raises ``SourceError`` (nothing sent)."""


@dataclass(frozen=True)
class HostTestReport:
    """What one test found. ``verdict`` is ``None`` only when the test was not run (rate limited)."""

    label: str
    host: str
    verdict: str | None
    stage: Stage
    code: str | None = None
    status: int | None = None
    models: tuple[str, ...] = ()
    context_tokens: int | None = None
    context_from: ContextSource | None = None
    embed_dims: int | None = None
    search_results: int | None = None
    answered_model: str | None = None
    warnings: tuple[str, ...] = ()
    tested_at: datetime | None = None

    @property
    def passed(self) -> bool:
        """Whether every step the host's jobs need answered as it should."""
        return self.verdict == PASSED

    @property
    def written(self) -> bool:
        """Whether this result is kept on the host (an outage, a cloud door or no test is not)."""
        return self.verdict is not None and self.verdict not in NOT_WRITTEN and self.tested_at is not None


@dataclass
class _Found:
    """What the steps found so far, carried into whichever report ends the test."""

    models: tuple[str, ...] = ()
    context_tokens: int | None = None
    context_from: ContextSource | None = None
    embed_dims: int | None = None
    search_results: int | None = None
    answered_model: str | None = None
    warnings: list[str] = field(default_factory=list)


class HostTestLimit:
    """At most :data:`TESTS_PER_WINDOW` tests per :data:`TEST_WINDOW` per tenant (in this process)."""

    def __init__(self, *, most: int = TESTS_PER_WINDOW, window: timedelta = TEST_WINDOW) -> None:
        self._most = most
        self._window = window
        self._started: dict[UUID, deque[datetime]] = {}

    def take(self, tenant_id: UUID, now: datetime) -> bool:
        """Count one test for ``tenant_id`` if it is within the limit; False if it is not."""
        started = self._started.setdefault(tenant_id, deque())
        while started and now - started[0] >= self._window:
            started.popleft()
        if len(started) >= self._most:
            return False
        started.append(now)
        return True


def verdict_for(error: SourceError) -> str:
    """The refusal a failed required step amounts to: our own code, from the error's code and status."""
    code, status = error.detail_code, error.status
    if code == "net.blocked":
        return REFUSED_REDIRECT if status in _REDIRECTS else REFUSED_ADDRESS
    if code == "net.auth":
        return REFUSED_AUTH
    if code in _TRANSIENT_CODES:
        return REFUSED_UNAVAILABLE
    if code == "net.client_error":
        busy = status is not None and (status == _TOO_MANY or status >= _SERVER_ERRORS)
        return REFUSED_UNAVAILABLE if busy else REFUSED_STATUS
    return REFUSED_BAD_ANSWER  # net.too_large, net.bad_response, anything else


def _moved(error: SourceError) -> bool:
    """An address refusal (the host moved sides, or now points somewhere refused): never just optional."""
    return error.detail_code == "net.blocked" and error.status is None


class _Ended(Exception):  # noqa: N818  # a step's way out, never seen outside this module
    """A step ended the test with this report."""

    def __init__(self, report: HostTestReport) -> None:
        super().__init__(report.verdict)
        self.report = report


class ModelHostTest:
    """Runs the Test for one host at a time, through probes the caller opens."""

    def __init__(
        self,
        opener: ProbeOpener,
        *,
        clock: Callable[[], datetime],
        limit: HostTestLimit | None = None,
    ) -> None:
        self._open = opener
        self._clock = clock
        self._limit = limit
        self._log = get_logger("agentzaaheen.model_hosts")

    async def run(self, host: ModelHost, *, tenant_id: UUID, source: TestSource) -> HostTestReport:
        """Test ``host``; the report says what it found. Never raises for what the host does."""
        if source != "daily" and self._limit is not None and not self._limit.take(tenant_id, self._clock()):
            return self._refused(
                HostTestReport(host.label, host.host, None, "limit", code=RATE_LIMITED), source
            )
        if host.kind in UNTESTED_KINDS:
            return self._refused(HostTestReport(host.label, host.host, REFUSED_KIND, "address"), source)
        say(self._log, "model_host_test_started", model=host.label, host=host.host, source=source)
        started = time.monotonic()
        found = _Found()
        try:
            probe = await self._open(host)
        except SourceError as exc:
            return self._refused(self._failure(host, "address", exc, found), source)
        try:
            await self._steps(host, probe, found)
        except _Ended as ended:
            return self._refused(ended.report, source)
        finally:
            await probe.aclose()
        if WARN_DRIFTED in found.warnings:
            say(self._log, "model_host_test_drifted", model=host.label, host=host.host)
        say(
            self._log,
            "model_host_test_passed",
            model=host.label,
            host=host.host,
            source=source,
            duration_ms=elapsed_ms(started),
        )
        return self._report(host, PASSED, "done", found)

    async def _steps(self, host: ModelHost, probe: Probe, found: _Found) -> None:
        """Every step the host's jobs need, in order; a failed one raises :class:`_Ended`."""
        model = host.upstream_model
        if host.kind == "searxng":  # a search engine: only the search step
            found.search_results = await self._step(host, "search", found, probe.search())
            return
        listing: ModelListing | None = None
        try:
            listing = await probe.models()
            found.models = listing.names
        except SourceError as exc:
            if _moved(exc) or verdict_for(exc) in (REFUSED_UNAVAILABLE, REFUSED_REDIRECT):
                raise _Ended(self._failure(host, "models", exc, found)) from None
            found.warnings.append(WARN_MODELS_NOT_LISTED)  # a tunnel may show only some paths
        try:
            found.context_tokens, found.context_from = await self._context(probe, model, listing)
        except SourceError as exc:  # only an address refusal reaches here
            raise _Ended(self._failure(host, "context", exc, found)) from None
        if found.context_from == "ollama":
            found.warnings.append(WARN_OLLAMA_WINDOW)
        if "chat" in host.uses:
            self._check_context(host, found)
            found.answered_model = await self._step(host, "completion", found, probe.complete(model))
            if host.answered_model is not None and found.answered_model not in (None, host.answered_model):
                found.warnings.append(WARN_DRIFTED)
        if "embed" in host.uses:
            dims = await self._step(host, "embed", found, probe.embed_size(model))
            if dims > MAX_EMBED_DIMS:  # never kept: the column holds 1 to 2,000
                raise _Ended(self._report(host, REFUSED_EMBED_SIZE, "embed", found))
            found.embed_dims = dims
        if "search" in host.uses:
            found.search_results = await self._step(host, "search", found, probe.search())

    def _check_context(self, host: ModelHost, found: _Found) -> None:
        if found.context_tokens is None:
            found.warnings.append(WARN_CONTEXT_NOT_MEASURED)
        elif found.context_tokens < MIN_CONTEXT:
            raise _Ended(self._report(host, REFUSED_SMALL_CONTEXT, "context", found))
        elif found.context_tokens < WARN_CONTEXT:
            found.warnings.append(WARN_CONTEXT_SMALL)

    async def _step[T](self, host: ModelHost, stage: Stage, found: _Found, asked: Awaitable[T]) -> T:
        """One required step: its answer, or :class:`_Ended` with the refusal it amounts to."""
        try:
            return await asked
        except SourceError as exc:
            raise _Ended(self._failure(host, stage, exc, found)) from None

    async def _context(
        self, probe: Probe, model: str, listing: ModelListing | None
    ) -> tuple[int | None, ContextSource | None]:
        """The context length from llama.cpp, vLLM or Ollama, the first that says one; else not measured.

        Each is optional: any refusal but an address one means "not this kind of server" (or a 404
        through a tunnel that shows only some paths).
        """
        try:
            found = await probe.props_context()
        except SourceError as exc:
            if _moved(exc):
                raise
            found = None
        if found is not None:
            return found, "props"
        found = None if listing is None else listing.context_for(model)
        if found is not None:
            return found, "models"
        try:
            found = await probe.ollama_context(model)
        except SourceError as exc:
            if _moved(exc):
                raise
            found = None
        return (found, "ollama") if found is not None else (None, None)

    def _failure(self, host: ModelHost, stage: Stage, error: SourceError, found: _Found) -> HostTestReport:
        report = self._report(host, verdict_for(error), stage, found)
        return replace(report, code=error.detail_code, status=error.status)

    def _report(self, host: ModelHost, verdict: str, stage: Stage, found: _Found) -> HostTestReport:
        return HostTestReport(
            host.label,
            host.host,
            verdict,
            stage,
            models=found.models,
            context_tokens=found.context_tokens,
            context_from=found.context_from,
            embed_dims=found.embed_dims,
            search_results=found.search_results,
            answered_model=found.answered_model,
            warnings=tuple(found.warnings),
            tested_at=self._clock(),
        )

    def _refused(self, report: HostTestReport, source: TestSource) -> HostTestReport:
        say(
            self._log,
            "model_host_test_refused",
            model=report.label,
            host=report.host,
            source=source,
            reason=report.verdict or report.code,
            stage=report.stage,
            code=report.code,
            http_status=report.status,
        )
        return report


async def record_test(db: Database, tenant_id: UUID, host: ModelHost, report: HostTestReport) -> bool:
    """Keep ``report`` on ``host``'s row if it is a result to keep; True if written.

    Written over the last test's findings, all together (the only columns the app may change). A
    refusal keeps the model name the last passed test read, so the next one can still tell a swap.
    """
    if not report.written or report.verdict is None or report.tested_at is None or host.host_id is None:
        return False
    found = HostFindings(
        verdict=report.verdict,
        tested_at=report.tested_at,
        context_tokens=report.context_tokens,
        embed_dims=report.embed_dims,
        answered_model=report.answered_model if report.passed else host.answered_model,
    )
    return await ModelHostRows(db.scoped(tenant_id)).record_test(host.host_id, found)


def due(host: ModelHost, now: datetime) -> bool:
    """Whether the daily re-test should test ``host`` now: never tested, or tested 23 hours ago or more."""
    if host.kind in UNTESTED_KINDS:
        return False
    return host.tested_at is None or now - host.tested_at >= RETEST_AFTER


async def retest_hosts(db: Database, tenant_id: UUID, test: ModelHostTest, *, now: datetime) -> int:
    """The daily re-test: test every host that is not removed and is due, and keep each result; how many.

    A host that could not be reached is tried again next round and keeps its last result meanwhile.
    """
    rows = await ModelHostRows(db.scoped(tenant_id)).hosts()
    tested = 0
    for row in rows:
        if row.removed_at is not None:
            continue
        host = host_from_row(row)
        if not due(host, now):
            continue
        report = await test.run(host, tenant_id=tenant_id, source="daily")
        await record_test(db, tenant_id, host, report)
        tested += 1
    return tested
