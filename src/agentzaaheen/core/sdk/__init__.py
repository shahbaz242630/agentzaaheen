"""The SDK: the only part of the core that plugins may import.

What it does:
    Defines the shared shapes (events, findings, actions, run records, tool
    declarations, the revenue shapes Subscription/Payment/Refund and the
    protocols a connector implements), the small rules that travel with them
    (data class only goes up, taint spreads) and the one redacting logger
    every module and plugin uses, and the error catalogue that puts every
    reason code into plain English (:func:`explain`), the uptime shapes
    (an address's rule, its status and timing, never its page) and the
    backend health shapes (codes and numbers only), the heartbeat shapes
    (each Healthchecks check's slug, status and last ping), the shared-account
    rule (which workspace each item of one account serving several belongs to), the expiry
    shapes (when each certificate and domain ends), the availability history
    (each project's external checks by the hour, and its uptime-target standing), the repository bundle
    the scout reads (paths and untrusted file text, secret files never), what a
    project is built with (languages, and providers code found), the model
    levels of the model map (ADR-033), the connect proof (a pasted key's read
    and write probes and the verdict on it, F21), and spans: :func:`span`
    opens one, :func:`traceparent` names the current one, and every log line
    inside a span carries its IDs (ADR-032); :func:`install_log_sink` lets
    telemetry ship each redacted line.

Public interface:
    Everything listed in ``__all__`` below. Nothing else is public.

How to test:
    ``uv run pytest tests/unit/test_sdk_models.py tests/unit/test_sdk_log.py``
    ``uv run pytest tests/unit/test_sdk_revenue.py tests/unit/test_sdk_code.py``

Must never:
    Import any other core module, touch the database, the network or secrets.
    Log through anything other than :func:`get_logger`.
"""

from agentzaaheen.core.sdk.availability import (
    PROJECT_ID,
    JsonQuerier,
    TargetStanding,
    UptimeHistory,
    UptimeHour,
)
from agentzaaheen.core.sdk.backend import (
    PROJECT_REF,
    BackendHealth,
    BackendSource,
    JsonReader,
    ProjectState,
    ServiceHealth,
)
from agentzaaheen.core.sdk.code import REPO_PATTERN, BuildState, RepoHealth, RepoSource
from agentzaaheen.core.sdk.code_review import ChangedFile, CodeFileRead, PullRequestRead, is_plain_ref
from agentzaaheen.core.sdk.connect import (
    WRITE_UNVERIFIED,
    CardRecipe,
    Connectable,
    ConnectorBatch,
    ConnectSettings,
    KeyReason,
    KeyVerdict,
    MultiCard,
    ProbeAnswer,
    ProbeHttp,
    ProbeKind,
    ProbeResult,
    ProbeVerdict,
    WriteRefusal,
    card_recipes,
    fill_path,
    judge_key,
    judge_read,
    judge_write,
    judge_writes,
    probe_failed,
    vendor_code,
    write_unverified,
)
from agentzaaheen.core.sdk.docs import DOC_SUFFIXES, DocPiece, doc_pieces, is_doc, kept_id
from agentzaaheen.core.sdk.events import LOG_EVENTS, LogEvent, elapsed_ms, say
from agentzaaheen.core.sdk.expiry import (
    HOST_NAME,
    CertAnswer,
    CertGetter,
    ExpiryCheck,
    ExpiryKind,
    ExpiryReport,
)
from agentzaaheen.core.sdk.explain import KNOWN_CODES, Explanation, explain
from agentzaaheen.core.sdk.heartbeats import (
    CHECK_SLUG,
    CheckStatus,
    HeartbeatCheck,
    HeartbeatReport,
)
from agentzaaheen.core.sdk.levels import ModelLevel
from agentzaaheen.core.sdk.log import (
    REDACTED,
    LogSink,
    contains_secret,
    contains_sensitive,
    get_logger,
    is_sensitive_key,
    redact,
    redact_text,
)
from agentzaaheen.core.sdk.log import install_sink as install_log_sink
from agentzaaheen.core.sdk.logs import (
    MAX_LOG_CHARS,
    MAX_LOG_LINES,
    BuildLogSource,
    BytesGetter,
    FailedStepLog,
    clean_log,
    log_digest,
    make_failed_step_log,
)
from agentzaaheen.core.sdk.models import (
    SDK_VERSION,
    Action,
    ActionLevel,
    ActionStatus,
    DataClass,
    Event,
    Evidence,
    Finding,
    FindingKind,
    FindingStatus,
    ModelInfo,
    RunOutcome,
    RunRecord,
    Severity,
    Trust,
    combine_trust,
    make_idempotency_key,
    max_data_class,
)
from agentzaaheen.core.sdk.pieces import PieceListener, heard, listening, pieces_to, restarted
from agentzaaheen.core.sdk.repo_files import (
    MAX_FILE_BYTES,
    MAX_FILE_CHARS,
    MAX_PATHS,
    MAX_TOTAL_CHARS,
    RepoBundle,
    RepoFile,
    is_plain_path,
    is_secret_path,
    pick_documents,
    pick_files,
)
from agentzaaheen.core.sdk.repo_profile import (
    MAX_CODE_BYTES,
    MAX_LANGUAGES,
    MAX_MANIFEST_BYTES,
    PROVIDERS,
    Language,
    Provider,
    ProviderCategory,
    RepoProfile,
    detect,
    pick_code,
    pick_manifests,
)
from agentzaaheen.core.sdk.revenue import (
    BillingCycle,
    Interval,
    JsonGetter,
    Payment,
    PaymentStatus,
    Refund,
    RefundKind,
    RefundStatus,
    RevenueBatch,
    RevenueRead,
    RevenueSource,
    SourceError,
    SourceErrorCode,
    Subscription,
    SubscriptionStatus,
)
from agentzaaheen.core.sdk.shared import (
    OwnerMark,
    Owners,
    SharedItem,
    SharedRead,
    SharedSource,
    owned_by,
    owner_of,
    unowned,
)
from agentzaaheen.core.sdk.tools import ToolLevel, ToolSpec
from agentzaaheen.core.sdk.trace import (
    ALLOWED_ATTRIBUTES,
    error_type,
    event,
    failed,
    note,
    span,
    trace_ids,
    traceparent,
)
from agentzaaheen.core.sdk.trace import install as install_tracing
from agentzaaheen.core.sdk.uptime import (
    Expect,
    SiteCheck,
    SiteRule,
    StatusAnswer,
    StatusGetter,
    UptimeReport,
    check_site,
    judge,
)
from agentzaaheen.core.sdk.usage import ModelUsage, UsageListener, usage_of, usage_to, used

__all__ = [
    "ALLOWED_ATTRIBUTES",
    "CHECK_SLUG",
    "DOC_SUFFIXES",
    "HOST_NAME",
    "KNOWN_CODES",
    "LOG_EVENTS",
    "MAX_CODE_BYTES",
    "MAX_FILE_BYTES",
    "MAX_FILE_CHARS",
    "MAX_LANGUAGES",
    "MAX_LOG_CHARS",
    "MAX_LOG_LINES",
    "MAX_MANIFEST_BYTES",
    "MAX_PATHS",
    "MAX_TOTAL_CHARS",
    "PROJECT_ID",
    "PROJECT_REF",
    "PROVIDERS",
    "REDACTED",
    "REPO_PATTERN",
    "SDK_VERSION",
    "WRITE_UNVERIFIED",
    "Action",
    "ActionLevel",
    "ActionStatus",
    "BackendHealth",
    "BackendSource",
    "BillingCycle",
    "BuildLogSource",
    "BuildState",
    "BytesGetter",
    "CardRecipe",
    "CertAnswer",
    "CertGetter",
    "ChangedFile",
    "CheckStatus",
    "CodeFileRead",
    "ConnectSettings",
    "Connectable",
    "ConnectorBatch",
    "DataClass",
    "DocPiece",
    "Event",
    "Evidence",
    "Expect",
    "ExpiryCheck",
    "ExpiryKind",
    "ExpiryReport",
    "Explanation",
    "FailedStepLog",
    "Finding",
    "FindingKind",
    "FindingStatus",
    "HeartbeatCheck",
    "HeartbeatReport",
    "Interval",
    "JsonGetter",
    "JsonQuerier",
    "JsonReader",
    "KeyReason",
    "KeyVerdict",
    "Language",
    "LogEvent",
    "LogSink",
    "ModelInfo",
    "ModelLevel",
    "ModelUsage",
    "MultiCard",
    "OwnerMark",
    "Owners",
    "Payment",
    "PaymentStatus",
    "PieceListener",
    "ProbeAnswer",
    "ProbeHttp",
    "ProbeKind",
    "ProbeResult",
    "ProbeVerdict",
    "ProjectState",
    "Provider",
    "ProviderCategory",
    "PullRequestRead",
    "Refund",
    "RefundKind",
    "RefundStatus",
    "RepoBundle",
    "RepoFile",
    "RepoHealth",
    "RepoProfile",
    "RepoSource",
    "RevenueBatch",
    "RevenueRead",
    "RevenueSource",
    "RunOutcome",
    "RunRecord",
    "ServiceHealth",
    "Severity",
    "SharedItem",
    "SharedRead",
    "SharedSource",
    "SiteCheck",
    "SiteRule",
    "SourceError",
    "SourceErrorCode",
    "StatusAnswer",
    "StatusGetter",
    "Subscription",
    "SubscriptionStatus",
    "TargetStanding",
    "ToolLevel",
    "ToolSpec",
    "Trust",
    "UptimeHistory",
    "UptimeHour",
    "UptimeReport",
    "UsageListener",
    "WriteRefusal",
    "card_recipes",
    "check_site",
    "clean_log",
    "combine_trust",
    "contains_secret",
    "contains_sensitive",
    "detect",
    "doc_pieces",
    "elapsed_ms",
    "error_type",
    "event",
    "explain",
    "failed",
    "fill_path",
    "get_logger",
    "heard",
    "install_log_sink",
    "install_tracing",
    "is_doc",
    "is_plain_path",
    "is_plain_ref",
    "is_secret_path",
    "is_sensitive_key",
    "judge",
    "judge_key",
    "judge_read",
    "judge_write",
    "judge_writes",
    "kept_id",
    "listening",
    "log_digest",
    "make_failed_step_log",
    "make_idempotency_key",
    "max_data_class",
    "note",
    "owned_by",
    "owner_of",
    "pick_code",
    "pick_documents",
    "pick_files",
    "pick_manifests",
    "pieces_to",
    "probe_failed",
    "redact",
    "redact_text",
    "restarted",
    "say",
    "span",
    "trace_ids",
    "traceparent",
    "unowned",
    "usage_of",
    "usage_to",
    "used",
    "vendor_code",
    "write_unverified",
]
