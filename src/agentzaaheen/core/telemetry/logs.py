"""Log lines for the log store: an allow-listed part of each redacted line, sent in batches (ADR-032).

The logger hands every finished line to :class:`LogQueue` (through
``core.sdk.install_log_sink``). Only the fields in :data:`LOG_FIELDS` leave, each
a plain number, flag or short redacted string; free text, paths, tool arguments,
tenant IDs and tracebacks stay on the laptop. Each line's plain-English ``what``
becomes the body (ADR-034; the event name when a line has none), ``why`` and
``next`` travel as attributes with the ``event`` code, the level becomes its
severity, and ``trace_id``/``span_id`` join the line to its trace. The sentences
are safe to send: they are built only from our own templates and these fields
(``core.sdk.events``).

The queue is bounded: when it is full, new lines are dropped and counted.
The sender's own ``telemetry_dropped`` lines are never queued, so a store that
is down cannot fill the queue with reports about itself.
"""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from collections.abc import Mapping

from agentzaaheen.core.telemetry.encode import Json, attributes, resource, text

QUEUE_SIZE = 2_000
BATCH_SIZE = 500
SKIPPED_EVENTS = frozenset({"telemetry_dropped"})

# Codes, names, counts and durations, and the plain-English sentences built from them (ADR-034).
LOG_FIELDS: frozenset[str] = frozenset(
    {
        "component",
        "event",
        "what",
        "why",
        "next",
        "down",
        "code",
        "reason",
        "reason_code",
        "status",
        "http_status",
        "stage",
        "project",
        "project_id",
        "workspace",
        "agent_id",
        "source",
        "kind",
        "tool",
        "effect",
        "priority",
        "model",
        "host",
        "old_host",  # a model host's host name before it followed the start-up settings (ADR-047)
        "download_host",
        "attempt",
        "delay_s",
        "bytes",
        "chars",
        "payments",
        "refunds",
        "subscriptions",
        # ADR-034 slice 2: the doors (our own route templates, record kinds, roles and counts)
        "method",
        "route",
        "duration_ms",
        "record",
        "action",
        "verdict",
        "actor",
        "setting",
        "entries",
        "waiting",  # a count: emails waiting for a person (the morning email report)
        "checked",
        "failing",
        "changes",
        # F14: the message board's channel (one of our own fixed names, never free text)
        "channel",
        # F10: the model map (our own role ids, levels, use names and amounts)
        "role",
        "model_level",
        "role_level",
        "use",
        "percent",
        "estimate_usd",
        "spent_usd",
        "cap_usd",
        "cost_usd",
        "run_id",
        "tokens_in",
        "tokens_out",
        "cache_read",
        "cache_write",
        "stop",
        # F11: the runner (our own outcome codes, counts, seconds and cents; run ids are UUIDs)
        "seconds",
        "outcome",
        "findings",
        "cost_minor",
        "count",
        "run_ids",
        # F11 slice 3: the leak check (counts only, never what was found)
        "held_back",
        "retagged",
        # F11 slice 4: how many bookmarks a run moved; the Monitoring agent's counts (never addresses)
        "bookmarks",
        # F11 slice 5a: how many Healthchecks checks were read (never their names)
        "checks",
        # F11 slice 5b: how many end dates could not be read (never the names)
        "unread",
        # ADR-041 slice 1: a custom MCP server's name (checked: lowercase letters, digits, - and _, 32 at
        # most)
        # and how many tools its test listed or left out (never their names or words)
        "server",
        "tools",
        "skipped",
        "removed",
        # ADR-041 slice 4a: an uploaded plugin's name (checked: lowercase words joined by single hyphens)
        "plugin",
        # F12 slice 3: how many passages were kept with their meaning (a count, never the numbers)
        "meant",
        # Chat speed (3 Dec 2026): sizes of the chat prompt's parts and how its facts were arranged
        # (first / same / updated / replaced); counts and our own words, never the text
        "facts_chars",
        "updated_chars",
        "documents_chars",
        "how",
        # F18 slice 1b: a laptop folder's short id (8 hex characters we made; never its path or a file name)
        "folder",
        # 1 Jan 2027: the most an agent's tool call may send (our own number, beside the size it sent)
        "limit",
        # F15 web search: a search service's monthly allowance (a number we configure)
        "allowance",
        # 8 Dec 2026: a dashboard background job's own fixed name ("mailbox reader", "connector reader")
        "job",
        # ADR-051, the Board's later rounds: how many of its points are what (counts, never a point's words)
        "points_settled",
        "points_open",
        "points_serious",
        "points_minor",
        # 2 Jan 2027: how many figures of each kind the Board's own version held that it was not shown
        "new_numbers",
        "new_dates",
        "new_times",
        "new_identifiers",
    }
)

_SEVERITY = {"debug": 5, "info": 9, "warning": 13, "error": 17, "critical": 21}
_TRACE_ID = re.compile(r"^[0-9a-f]{32}$")
_SPAN_ID = re.compile(r"^[0-9a-f]{16}$")


class LogQueue:
    """Holds log records until the next send. Safe to use from any thread."""

    def __init__(self, size: int = QUEUE_SIZE) -> None:
        self._records: deque[Json] = deque()
        self._size = size
        self._lock = threading.Lock()
        self._dropped = 0

    def __call__(self, line: Mapping[str, object]) -> None:
        """Queue one redacted log line (the logger's sink)."""
        if line.get("event") in SKIPPED_EVENTS:
            return
        record = encode_record(line, time.time_ns())
        with self._lock:
            if len(self._records) >= self._size:
                self._dropped += 1
                return
            self._records.append(record)

    def take(self, limit: int = BATCH_SIZE) -> list[Json]:
        """Remove and return up to ``limit`` records, oldest first."""
        with self._lock:
            return [self._records.popleft() for _ in range(min(limit, len(self._records)))]

    def __len__(self) -> int:
        with self._lock:
            return len(self._records)

    @property
    def dropped(self) -> int:
        """Lines dropped because the queue was full."""
        with self._lock:
            return self._dropped


def encode_record(line: Mapping[str, object], now_ns: int) -> Json:
    """One OTLP log record from a redacted log line; only :data:`LOG_FIELDS` are kept."""
    level = str(line.get("level", "info"))
    record: Json = {
        "timeUnixNano": str(now_ns),
        "severityNumber": _SEVERITY.get(level, 9),
        "severityText": text(level.upper()),
        "body": {"stringValue": text(str(line.get("what") or line.get("event", "")))},
        "attributes": attributes(line, LOG_FIELDS),
    }
    trace_id, span_id = str(line.get("trace_id", "")), str(line.get("span_id", ""))
    if _TRACE_ID.fullmatch(trace_id) and _SPAN_ID.fullmatch(span_id):
        record["traceId"], record["spanId"] = trace_id, span_id
    return record


def encode_logs(records: list[Json], resource_values: Mapping[str, object]) -> Json:
    """One OTLP/JSON logs request body."""
    if not records:
        return {"resourceLogs": []}
    return {
        "resourceLogs": [
            {
                "resource": resource(resource_values),
                "scopeLogs": [{"scope": {"name": "agentzaaheen", "version": ""}, "logRecords": records}],
            }
        ]
    }
