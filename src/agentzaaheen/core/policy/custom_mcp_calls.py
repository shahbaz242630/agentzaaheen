"""Calling a tool on an approved custom MCP server: every rule checked first (ADR-SEC-011, F20 slice 3a).

:class:`McpCaller` is the only way a custom server's tool is called. An agent
reaches it only through its run's tool door and the gate, and only for a tool
the Chairman gave it (:mod:`~agentzaaheen.core.policy.agent_mcp_tools`, slice
3b-1b). Each call is checked in this order, and the first failure wins (a plain
code, written down):

1. The server is **approved** (not requested, changed or removed), and the
   tool is one it lists that the Chairman ticked **"only reads"**. An acting
   tool is never called by a run: it becomes a proposal, and only
   :meth:`McpCaller.send_approved` sends one, after the Chairman approved
   that exact proposal with Windows Hello (slice 3b-2a), every rule below again.
2. **Limits:** at most :data:`MAX_CALLS_PER_RUN` calls per run and
   :data:`MAX_CALLS_PER_DAY` per server per day (UTC); a server that failed
   :data:`PAUSE_AFTER_FAILURES` times in a row waits :data:`PAUSE_FOR`.
   Counts that cannot be read refuse the call.
3. **What goes out:** plain data of at most 8 KB, with no secret, and nothing
   the customer-data check finds (our customers' names, emails, phones, card
   numbers, payment IDs). Without a name list nothing goes (fails closed).
4. **Before a run's first call to a server**, its tool list is fetched again
   and compared with the approved fingerprint. A different list switches the
   server off at once (``changed``, the same statement as the hourly check)
   and the call is refused.
5. The arguments fit the tool's own input shape (from that fresh, approved
   listing): required fields present, no unknown fields when it allows none,
   simple types and enums. Only the top level is checked.
6. The server's key, if saved, is opened for this one call.

What comes back is someone else's text: :func:`for_the_model` cuts anything
over :data:`MODEL_CHARS` (JSON is shown as its shape) before a model may see
it, and the caller must still wrap it as untrusted. The arguments, the key
and the reply are never logged or audited: only sizes, a hash of what was
sent, the outcome and the time.

Every call is kept as a record (migration 0022) and the limits are read from
those records, so a restart forgets nothing. Two runs calling at the very same
moment could each pass a limit by one: the limits are a brake, not a vault.
Only the run's first-call check (the fresh tool shapes) is kept in memory.
"""

from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from enum import StrEnum
from typing import Protocol
from uuid import UUID, uuid4

from pydantic import SecretStr

from agentzaaheen.core.llm_gateway import KnownNames, NameSource, customer_details_in
from agentzaaheen.core.policy.audit import AuditDraft, AuditOutcome
from agentzaaheen.core.policy.custom_mcp import LISTED, KeySlots
from agentzaaheen.core.policy.ledger import Ledger
from agentzaaheen.core.sdk import SourceError, contains_secret, get_logger, say
from agentzaaheen.core.store import (
    CustomMcpRow,
    CustomMcpRows,
    Database,
    McpCallRecord,
    McpCallRows,
    McpTest,
    McpToolRow,
    StoreError,
)

MAX_CALLS_PER_RUN = 10
MAX_CALLS_PER_DAY = 200
PAUSE_AFTER_FAILURES = 5
PAUSE_FOR = timedelta(hours=1)
MAX_OUT_BYTES = 8 * 1024
MODEL_CHARS = 8000
CALLER = "system:mcp-caller"
_MISSING_KEY = "credential.missing"
_KEPT_RUNS = 500  # runs whose first-call check is remembered


class McpCallVerdict(StrEnum):
    """How one call ended. Safe to log, audit and show."""

    DONE = "mcp_call.done"
    UNKNOWN_SERVER = "mcp_call.unknown_server"
    NOT_APPROVED = "mcp_call.not_approved"
    UNKNOWN_TOOL = "mcp_call.unknown_tool"
    ACTS = "mcp_call.acts"  # not ticked "only reads": only ever a proposal
    READS = "mcp_call.reads"  # an approved send is only for an acting tool
    RUN_LIMIT = "mcp_call.run_limit"
    DAY_LIMIT = "mcp_call.day_limit"
    PAUSED = "mcp_call.paused"
    TOO_BIG = "mcp_call.too_big"
    NOT_DATA = "mcp_call.not_data"
    SECRET = "mcp_call.secret"  # noqa: S105  # nosec B105  # a reason, not a password
    CUSTOMER_DATA = "mcp_call.customer_data"
    NO_NAME_LIST = "mcp_call.no_name_list"
    CHANGED = "mcp_call.changed"  # its tools changed: switched off
    BAD_ARGUMENTS = "mcp_call.bad_arguments"
    KEY_UNOPENED = "mcp_call.key_unopened"
    NO_RECORDS = "mcp_call.no_records"  # the call records could not be read: the limits are unknown
    FAILED = "mcp_call.failed"  # the server did not answer: ``outcome`` says why


@dataclass(frozen=True)
class McpCallResult:
    """A call's end. ``text`` is the reply as a model may see it (cut), empty unless DONE."""

    verdict: McpCallVerdict
    text: str = ""
    is_error: bool = False
    outcome: str | None = None  # the network's reason code when the server did not answer
    went_out: bool = False  # the call itself was sent (it counts toward the run and day limits)
    paused: bool = False  # this failure paused the server


class ToolSeen(Protocol):
    """One listed tool with its input shape (``net.McpTool``)."""

    @property
    def name(self) -> str:
        """The tool's name."""
        ...

    @property
    def description(self) -> str:
        """What the server says it does (untrusted)."""
        ...

    @property
    def shape(self) -> str:
        """Its input shape, as JSON text."""
        ...


class Listing(Protocol):
    """A fresh tool list (``net.McpListing``)."""

    @property
    def server_name(self) -> str:
        """The name the server gave itself."""
        ...

    @property
    def tools(self) -> tuple[ToolSeen, ...]:
        """Every usable tool."""
        ...

    @property
    def skipped(self) -> int:
        """Tools left out for unusable names."""
        ...

    @property
    def fingerprint(self) -> str:
        """SHA-256 over every tool's name, description and shape."""
        ...


class Reply(Protocol):
    """What a call answered (``net.McpReply``)."""

    @property
    def text(self) -> str:
        """The answer's text (untrusted)."""
        ...

    @property
    def is_error(self) -> bool:
        """Whether the server says the call failed."""
        ...


Lister = Callable[[str, SecretStr | None], Awaitable[Listing]]
Calling = Callable[[str, str, dict[str, object], SecretStr | None], Awaitable[Reply]]


def arguments_problem(arguments: Mapping[str, object], shape: str) -> str | None:
    """Why ``arguments`` do not fit a tool's input shape (top level only), or ``None``."""
    try:
        schema = json.loads(shape)
    except ValueError:
        schema = None
    if not isinstance(schema, dict):
        return None if not arguments else "the tool takes no arguments"
    if schema.get("type", "object") != "object":
        return "the tool's input is not an object"
    properties = schema.get("properties")
    fields = properties if isinstance(properties, dict) else {}
    required = schema.get("required")
    for name in required if isinstance(required, list) else []:
        if isinstance(name, str) and name not in arguments:
            return f"'{name}' is missing"
    if schema.get("additionalProperties") is False:
        for name in arguments:
            if name not in fields:
                return f"'{name}' is not one of its fields"
    for name, value in arguments.items():
        rule = fields.get(name)
        if isinstance(rule, dict) and not _fits(value, rule):
            return f"'{name}' is not the right kind of value"
    return None


_KINDS: Mapping[str, Callable[[object], bool]] = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, int | float) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "array": lambda v: isinstance(v, list),
    "object": lambda v: isinstance(v, dict),
    "null": lambda v: v is None,
}


def _fits(value: object, rule: Mapping[str, object]) -> bool:
    kinds = rule.get("type")
    names = [kinds] if isinstance(kinds, str) else kinds if isinstance(kinds, list) else []
    known = [_KINDS[k] for k in names if isinstance(k, str) and k in _KINDS]
    if known and not any(check(value) for check in known):
        return False
    allowed = rule.get("enum")
    return not (isinstance(allowed, list) and value not in allowed)


def for_the_model(text: str) -> str:
    """A reply as a model may see it: whole up to :data:`MODEL_CHARS`; longer is cut (JSON: its shape)."""
    if len(text) <= MODEL_CHARS:
        return text
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    note = f"[The answer was {len(text):,} characters, too long to show whole."
    if isinstance(data, dict | list):
        shape = json.dumps(_shape(data), ensure_ascii=False)[: MODEL_CHARS - 200]
        return f"{note} Its shape (keys, list sizes, the first items):]\n{shape}"
    return f"{text[: MODEL_CHARS - 200]}\n{note} Only the first {MODEL_CHARS - 200:,} are shown.]"


def _shape(data: object, depth: int = 0) -> object:
    if isinstance(data, dict):
        if depth >= 2:
            return f"{{{len(data)} keys}}"
        return {str(k)[:64]: _shape(v, depth + 1) for k, v in list(data.items())[:40]}
    if isinstance(data, list):
        if depth >= 2:
            return f"[{len(data)} items]"
        return {"items": len(data), "first": [_shape(v, depth + 1) for v in data[:3]]}
    if isinstance(data, str):
        return data[:200]
    return data


@dataclass
class _Run:
    shapes: dict[UUID, dict[str, str]] | None = None  # per server: the fresh, approved tool shapes


class McpCaller:
    """Calls read tools on approved custom MCP servers, every rule first. One per tenant."""

    def __init__(  # noqa: PLR0913  # the store, the vault, the name list, the network steps, the time
        self,
        db: Database,
        tenant_id: UUID,
        *,
        keys: KeySlots,
        names: KnownNames | NameSource | None,
        lister: Lister,
        calling: Calling,
        clock: Callable[[], datetime],
    ) -> None:
        self._rows = CustomMcpRows(db.scoped(tenant_id))
        self._calls = McpCallRows(db.scoped(tenant_id))
        self._ledger = Ledger(db, tenant_id)
        self._keys = keys
        self._names = names  # read fresh for each call when it is a source (the store)
        self._lister = lister
        self._calling = calling
        self._clock = clock
        self._runs: OrderedDict[UUID, _Run] = OrderedDict()
        self._log = get_logger("agentzaaheen.custom_mcp")

    async def call(
        self, server_name: str, tool: str, arguments: Mapping[str, object], *, run_id: UUID
    ) -> McpCallResult:
        """Call the read tool ``tool`` on ``server_name`` for the run ``run_id``, if every rule allows it."""
        return await self._call(server_name, tool, arguments, run_id=run_id, acting=False)

    async def send_approved(
        self, server_name: str, tool: str, arguments: Mapping[str, object], *, action_id: UUID
    ) -> McpCallResult:
        """Send an acting tool's exact arguments, which the Chairman approved (F20 slice 3b-2a).

        Every rule runs again, as for a read: limits, the customer-data and
        secret checks on what goes out, a fresh tool list compared with the
        approval, the input shape. Only "only reads" is turned round: this is
        for an acting tool, never a read one. The call is recorded under the
        action's own id, so its tool list is always fetched fresh first. The
        caller makes sure it happens once (the action's status, migration 0023).
        """
        return await self._call(server_name, tool, arguments, run_id=action_id, acting=True)

    async def _call(
        self, server_name: str, tool: str, arguments: Mapping[str, object], *, run_id: UUID, acting: bool
    ) -> McpCallResult:
        now = self._clock()
        sent = _plain(arguments)
        server = await self._rows.get(server_name)
        try:
            result = await self._checked(
                server, tool, arguments, sent=sent, run_id=run_id, now=now, acting=acting
            )
        except StoreError:
            result = McpCallResult(McpCallVerdict.NO_RECORDS)
        await self._record(server_name, server, tool, result, sent=sent, run_id=run_id, now=now)
        return result

    def forget_run(self, run_id: UUID) -> None:
        """A run ended: drop its count and first-call check."""
        self._runs.pop(run_id, None)

    async def _checked(  # noqa: PLR0911, PLR0913  # one return per rule, read top to bottom
        self,
        server: CustomMcpRow | None,
        tool: str,
        arguments: Mapping[str, object],
        *,
        sent: str | None,
        run_id: UUID,
        now: datetime,
        acting: bool,
    ) -> McpCallResult:
        if server is None:
            return McpCallResult(McpCallVerdict.UNKNOWN_SERVER)
        if server.status != "approved" or server.approval is None:
            return McpCallResult(McpCallVerdict.NOT_APPROVED)
        listed = {t.name for t in server.test.tools} if server.test and server.test.tools else set()
        if tool not in listed:
            return McpCallResult(McpCallVerdict.UNKNOWN_TOOL)
        reads = tool in server.approval.read_only
        if not acting and not reads:
            return McpCallResult(McpCallVerdict.ACTS)
        if acting and reads:
            return McpCallResult(McpCallVerdict.READS)
        limited = await self._limited(server, run_id, now)
        if limited is not None:
            return McpCallResult(limited)
        run = self._run(run_id)
        refused = await self._out_problem(sent)
        if refused is not None:
            return McpCallResult(refused)
        key, unopened = await self._key(server)
        if unopened:
            return McpCallResult(McpCallVerdict.KEY_UNOPENED)
        shapes = await self._fresh(server, run, key, now)
        if isinstance(shapes, McpCallResult):
            return shapes
        if arguments_problem(arguments, shapes.get(tool, "{}")) is not None:
            return McpCallResult(McpCallVerdict.BAD_ARGUMENTS)
        return await self._send(server, tool, dict(arguments), key=key)

    async def _limited(self, server: CustomMcpRow, run_id: UUID, now: datetime) -> McpCallVerdict | None:
        """Which limit stops this call, read from the call records (a store error leaves as such)."""
        if await self._calls.sent_by_run(run_id) >= MAX_CALLS_PER_RUN:
            return McpCallVerdict.RUN_LIMIT
        start = datetime.combine(now.astimezone(UTC).date(), time.min, tzinfo=UTC)
        if await self._calls.sent_to(server.id, start, start + timedelta(days=1)) >= MAX_CALLS_PER_DAY:
            return McpCallVerdict.DAY_LIMIT
        paused_at = (await self._calls.failures(server.id)).paused_at
        if paused_at is not None and paused_at + PAUSE_FOR > now:
            return McpCallVerdict.PAUSED
        return None

    async def _out_problem(self, sent: str | None) -> McpCallVerdict | None:
        if sent is None:
            return McpCallVerdict.NOT_DATA
        if len(sent.encode("utf-8")) > MAX_OUT_BYTES:
            return McpCallVerdict.TOO_BIG
        if contains_secret(sent):
            return McpCallVerdict.SECRET
        names = self._names
        if names is not None and not isinstance(names, KnownNames):
            names = await names.known_names()  # a store error refuses the call (no records)
        if names is None:
            return McpCallVerdict.NO_NAME_LIST
        if names.found_in(sent) or customer_details_in(sent) is not None:
            return McpCallVerdict.CUSTOMER_DATA
        return None

    async def _key(self, server: CustomMcpRow) -> tuple[SecretStr | None, bool]:
        """(the server's key for this call or None, whether a saved key would not open)."""
        try:
            return await self._keys(server.id).open(), False
        except SourceError as exc:
            if exc.detail_code == _MISSING_KEY:
                return None, False
            return None, True

    async def _fresh(
        self, server: CustomMcpRow, run: _Run, key: SecretStr | None, now: datetime
    ) -> dict[str, str] | McpCallResult:
        """The tool shapes for this run, checked against the approval on its first call to the server.

        No call goes out before that check has passed: a list that cannot be fetched is a failed call.
        """
        if run.shapes is None:
            run.shapes = {}
        if server.id in run.shapes:
            return run.shapes[server.id]
        approved = server.approval.fingerprint if server.approval else ""
        try:
            listing = await self._lister(server.url, key)
        except SourceError as exc:
            return await self._failed(server, exc.reason_code)
        if listing.fingerprint != approved:
            found = McpTest(
                at=now,
                outcome=LISTED,
                server_name=listing.server_name or None,
                tools=tuple(McpToolRow(name=t.name, description=t.description) for t in listing.tools),
                skipped=listing.skipped,
                fingerprint=listing.fingerprint,
            )
            await self._rows.record_test(server.id, found)  # turns it "changed" in the same statement
            say(self._log, "custom_mcp_changed", server=server.name)
            return McpCallResult(McpCallVerdict.CHANGED)
        run.shapes[server.id] = {t.name: t.shape for t in listing.tools}
        return run.shapes[server.id]

    async def _send(
        self, server: CustomMcpRow, tool: str, arguments: dict[str, object], *, key: SecretStr | None
    ) -> McpCallResult:
        try:
            reply = await self._calling(server.url, tool, arguments, key)
        except SourceError as exc:
            return await self._failed(server, exc.reason_code, went_out=True)
        return McpCallResult(McpCallVerdict.DONE, for_the_model(reply.text), reply.is_error, went_out=True)

    async def _failed(self, server: CustomMcpRow, outcome: str, *, went_out: bool = False) -> McpCallResult:
        """A failed call; the one that makes :data:`PAUSE_AFTER_FAILURES` in a row pauses the server."""
        try:
            in_a_row = (await self._calls.failures(server.id)).in_a_row + 1
        except StoreError:
            in_a_row = PAUSE_AFTER_FAILURES  # cannot count: pause, the safe side
        paused = in_a_row >= PAUSE_AFTER_FAILURES
        if paused:
            say(self._log, "custom_mcp_paused", server=server.name, failures=in_a_row)
        return McpCallResult(McpCallVerdict.FAILED, outcome=outcome, went_out=went_out, paused=paused)

    def _run(self, run_id: UUID) -> _Run:
        run = self._runs.get(run_id)
        if run is None:
            run = self._runs[run_id] = _Run()
            while len(self._runs) > _KEPT_RUNS:
                self._runs.popitem(last=False)
        return run

    async def _record(  # noqa: PLR0913  # what was called, how it ended, what was sent, for whom, when
        self,
        server_name: str,
        server: CustomMcpRow | None,
        tool: str,
        result: McpCallResult,
        *,
        sent: str | None,
        run_id: UUID,
        now: datetime,
    ) -> None:
        shown_tool = tool if len(tool) <= 128 and tool.isprintable() else "(not a usable name)"
        say(
            self._log,
            "custom_mcp_call_decided",
            server=server_name,
            tool=shown_tool,
            verdict=result.verdict.value,
            outcome=result.outcome,
            chars=len(result.text),
        )
        details: dict[str, str | int | bool | None] = {
            "verdict": result.verdict.value,
            "tool": shown_tool,
            "run": str(run_id),
            "sent_bytes": None if sent is None else len(sent.encode("utf-8")),
            "sent_sha256": None if sent is None else hashlib.sha256(sent.encode("utf-8")).hexdigest(),
            "reply_chars": len(result.text),
        }
        if result.outcome is not None:
            details["outcome"] = result.outcome
        if server is not None:
            record = McpCallRecord(
                id=uuid4(),
                server_id=server.id,
                run_id=run_id,
                tool=shown_tool,
                at=now,
                verdict=result.verdict.value,
                outcome=None if result.outcome is None else result.outcome[:64],
                went_out=result.went_out,
                paused=result.paused,
                sent_bytes=None if sent is None else len(sent.encode("utf-8")),
                sent_sha256=None if sent is None else hashlib.sha256(sent.encode("utf-8")).hexdigest(),
                reply_chars=len(result.text),
            )
            try:
                await self._calls.add(record)
            except StoreError as exc:
                say(self._log, "custom_mcp_call_not_kept", server=server_name, code=exc.code.value)
        await self._ledger.record(
            AuditDraft(
                at=now,
                actor=CALLER,
                action="custom_mcp.call",
                outcome=AuditOutcome.ALLOW if result.verdict is McpCallVerdict.DONE else AuditOutcome.DENY,
                reason_code=result.verdict.value,
                correlation_id=uuid4(),
                target_ref=f"custom_mcp:{server_name}",
                details=details,
            )
        )


def _plain(arguments: Mapping[str, object]) -> str | None:
    """The arguments as the JSON that would be sent, or ``None`` if they are not plain data."""
    try:
        return json.dumps(dict(arguments), separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        return None
