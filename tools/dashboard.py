"""Open the dashboard on this laptop (F04): sample data, optionally with real numbers.

Serves the built web UI and its read-only API on http://127.0.0.1:8765 only.
It refuses any other address: the dashboard has no login yet, so it must
never be reachable from the network. The one exception is the self-host
bundle's container (ADR-044, ``tools.bundle_start``): ``--listen-all`` listens
on the container's own addresses, which Docker reaches only through the port
the bundle publishes on the host's 127.0.0.1, and ``--local-peer`` names the
container network's gateway (the host's end of that port) so the host's own
browser still counts as this computer for the first passkey (ADR-SEC-015).

A payment service (Paddle, Stripe, RevenueCat) has no option here: each project connects its own on
the Customize page (``tools.dashboard_connections``), and its cards come from that connection.

With ``--github-token-env NAME`` it reads each project's GitHub
repository (GET only: open issues, open pull requests and the newest
build on the main branch, counts only), again every hour (``tools.dashboard_reread``), and shows
them on its Code card. The
token comes from the named environment variable and is never printed. A
repository that cannot be read shows why on its card; the others still show.
Each workspace page's "Built with" panel also reads the repository's languages
and the providers code finds in it, again each time the page opens if the
repository changed (``tools.dashboard_profile``). That panel, the product
documents (``--knowledge``), Add a project's repository list, the scout and
the chat's failed build log read GitHub with the workspace's GitHub
connection in the vault first (connected on the Customize page, F21), and
with this token only for workspaces without one
(``tools.dashboard_github_keys``, G25, G27): no flag is needed once GitHub is
connected on the page.

With ``--model-url URL`` the chat on the right answers for real, from the
cards on screen, using the model server at that address (the local model
trial, F05: ``uv run python -m tools.local_model`` serves it on
http://127.0.0.1:8766). Without it the chat says it is not connected. The
connected chat may open skills and read a project's failed build log
(``tools.chat_tools``, ADR-029) with that project's own GitHub key, by the
same rule as "Built with" (G27). With the laptop database
the first such start writes the address as the tenant's first model host, and
from then on the tenant's model hosts say which host does chat, meaning and
search, and whether customer data may go to it (``tools.dashboard_models``,
ADR-046). Where the meaning model and search answer at their own addresses
(our server's loopback ports), ``--embed-url URL`` and ``--search-url URL``
(each only with ``--model-url``) give them their own hosts in that first
import; after that Customize → Models decides. ``--model-key-local`` says the
model servers at ``http://127.0.0.1`` answer only calls with our server
model's key (our server's llama-servers), so that import names its vault slot
on them; SearXNG takes none.

The Customize page lists every connector, skill and plugin found on disk
(read once at start). ``--bundles DIR`` also shows the plugin bundles under
DIR (Claude, Codex or Cursor layout), view only. With ``--switches`` the
page's on/off switches work and are remembered in the laptop database
(``tools.laptop_db up`` first, ADR-030): a connector that is off is not read,
and the chat may use only what is on. Requests are approved with a Windows
Hello passkey (ADR-SEC-007); passkeys need a name, not an IP, so the
dashboard is opened at http://localhost (it still listens on 127.0.0.1 only).
On a fresh install, while no passkey exists yet, the sign-in page offers "Set
up Windows Hello" with no code (ADR-SEC-015; this computer's own page only, and
never once a passkey exists). ``--recover-owner [USER_ID]`` (old name
``--enrol-passkey``) recovers an owner with a one-time code it prints, which the
page asks for: a new passkey for that owner (the first owner by default), and
their other passkeys revoked unless ``--keep-other-passkeys`` (ADR-042); with no
passkey yet it sets up the first. Each person manages their own passkeys on the
Customize page's Passkeys tab ("Your passkeys"). With ``--switches`` the
page also asks for a Windows Hello sign-in before it shows anything
(ADR-SEC-010; 3 hours idle, 12 hours at most, a restart signs out); a new
passkey signs in too, and one made with the code is how a lost one is
recovered. ``--no-sign-in`` turns that off (our server's copy, which serves no
pages and answers only on 127.0.0.1). With sign-in on, the owner may save one
https **site address** on the Customize page's Settings tab (ADR-042 §8): the
dashboard still listens on 127.0.0.1 only, and also answers that address's host
name when the owner's own tunnel or reverse proxy (Cloudflare Tunnel with
Cloudflare Access in front is the advised gate) passes requests on to it.
Each passkey works only at the address it was made at; the owner's first one
for the site address comes from ``--recover-owner --keep-other-passkeys`` with
the code typed at the site address (the tenant's very first passkey is made at
localhost only). Proxy headers (``X-Forwarded-*``) are never trusted.
``--uptime FILE``
checks each project's public addresses once (status only, never the page)
from the local list ``projects/uptime.yaml`` (``tools.dashboard_uptime``)
and shows them on each project's Uptime card, re-checking every 5 minutes;
with ``--ntfy-topic-env NAME`` a site going down (two failed checks in a row)
or coming back is pushed to the Chairman's phone (ADR-031). With ``--otel-token-env NAME --otel-endpoint URL
--otel-user ID`` every API request, outside call and database use is traced
and sent to the trace store (``tools.dashboard_tracing``, ADR-032). With
``--fixes FILE`` the chat can read each project part's fix guide
(``tools.fix_guides``, the local ``projects/fixes.yaml``). With ``--switches``
each workspace also gets a daily summary at 05:00, written by code, and the
Board's briefing goes to the phone at 07:00 (with ``--ntfy-topic-env``), both
in ``--briefing-zone`` (default Asia/Dubai) (``tools.dashboard_summaries``).
With ``--briefing-ping-env NAME`` each sent briefing pings that Healthchecks
check, which alerts the phone when no briefing arrives. With ``--log-dir DIR``
every log line (redacted, as on screen) is also kept in DIR, one file a day,
for 30 days, and the Logs page reads them (ADR-034; on the laptop: ``~/AppData/Local/AgentZaaheen/logs``).
With ``--exa-key-env NAME`` and ``--tavily-key-env NAME`` an agent's ``web.search`` tries Exa, then
Tavily, then our own SearXNG, each outside service stopped for the month before its free allowance
runs out (``tools.dashboard_search``). With ``--standby-file FILE`` the copy starts in standby while
FILE exists (ADR-047, ``tools.dashboard_standby``): the page and its checks work, but no mailbox is
read, nothing is sent and no timed job runs until the owner presses Go live with their passkey.

Usage:
    cd apps/dashboard && npm ci && npm run build     # once, and after UI changes
    uv run python -m tools.dashboard [--port 8765]
    uv run python -m tools.dashboard --github-token-env GITHUB_READ_TOKEN_AGENTZAAHEEN
    uv run python -m tools.dashboard --model-url http://127.0.0.1:8766
    uv run python -m tools.dashboard --bundles ~/.claude/plugins
    uv run python -m tools.dashboard --switches     # after: uv run python -m tools.laptop_db up
    uv run python -m tools.dashboard --switches --recover-owner   # lost every passkey: a new one, by code
    uv run python -m tools.dashboard --uptime projects/uptime.yaml --ntfy-topic-env AGENTZAAHEEN_NTFY_TOPIC
    uv run python -m tools.dashboard --supabase projects/supabase.yaml
    uv run python -m tools.dashboard --model-url http://127.0.0.1:8766 --fixes projects/fixes.yaml
    uv run python -m tools.dashboard --log-dir ~/AppData/Local/AgentZaaheen/logs   # keep 30 days of logs
    uv run python -m tools.dashboard --export-contract   # refresh the UI's contract fixture
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import secrets
import sys
import zoneinfo
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, date, datetime
from functools import partial
from pathlib import Path
from typing import Literal
from uuid import UUID

import httpx
import uvicorn
from fastapi import FastAPI
from pydantic import SecretStr

from agentzaaheen.core.api import ChatBackend, Portfolio, SamplePortfolio, create_app
from agentzaaheen.core.api.agent_chains import DashboardChains
from agentzaaheen.core.api.agent_schedules import DashboardAgentSchedules
from agentzaaheen.core.api.chain_results import DashboardChainResults
from agentzaaheen.core.api.code import CARD_ID as CODE_CARD
from agentzaaheen.core.api.connector_reads import CONNECTOR_TOOLS, AtStart, ConnectorReads, History
from agentzaaheen.core.api.email_needs_you import EmailNeedsYouDesk
from agentzaaheen.core.api.email_reads import EMAIL_TOOLS, MAILBOXES, EmailReads
from agentzaaheen.core.api.emails_waiting import EmailsWaitingDesk
from agentzaaheen.core.api.findings_reads import FINDINGS_TOOLS, FindingsReads
from agentzaaheen.core.api.folder_passages import FolderPassages
from agentzaaheen.core.api.folders import LaptopFolders
from agentzaaheen.core.api.live import LivePortfolio
from agentzaaheen.core.api.payment_reads import REVENUE_TOOLS, PaymentReads
from agentzaaheen.core.api.principal import current
from agentzaaheen.core.api.project_setup import DashboardSetup
from agentzaaheen.core.api.registry import RegistryPage, Use, registry_page, uses_from_cards
from agentzaaheen.core.api.session import SessionGate
from agentzaaheen.core.api.uptime import CARD_ID as UPTIME_CARD
from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.auth import Site, Sites
from agentzaaheen.core.llm_gateway import NameKey, Tool
from agentzaaheen.core.llm_gateway.meaning import Meaning
from agentzaaheen.core.net import (
    HEALTHCHECKS_PING_HOST,
    ModelClient,
    NetError,
    NetErrorCode,
    NetPolicy,
    check_ping_url,
)
from agentzaaheen.core.net.model import SearchResult
from agentzaaheen.core.policy import ModelHost, ModelRoutes, RunTools, Standing, TimelineControl, data_allowed
from agentzaaheen.core.policy.agent_mcp_tools import ArgsCheck, Drafter, McpToolRun, TargetOwner
from agentzaaheen.core.policy.chat_allow import TEST_NOTE, ActionKind
from agentzaaheen.core.policy.data_sources import SourceState
from agentzaaheen.core.policy.fact_sheets import FactSheetControl, Start
from agentzaaheen.core.policy.lesson_advice import ChatAdvice
from agentzaaheen.core.policy.lessons import LessonDesk
from agentzaaheen.core.policy.model_routes import EMBED_JOB, meaning_model
from agentzaaheen.core.policy.name_check import NameCheck
from agentzaaheen.core.registry import Registry, load_registry
from agentzaaheen.core.registry.roles import RoleLibrary, load_roles
from agentzaaheen.core.runner import WorkBoard, WorkspaceTools
from agentzaaheen.core.runner.brief import ProjectBrief
from agentzaaheen.core.runner.email_triage import MODEL_TIMEOUT_S, ModelClassifier
from agentzaaheen.core.scheduler import DEFAULT_ZONE
from agentzaaheen.core.sdk import SiteRule, ToolSpec, get_logger, say, span
from agentzaaheen.core.store import ScoutRun, Shelf, StoreError, SummaryRow, WorkspaceRow
from agentzaaheen.core.telemetry import LogFile, LogFolder, Tracing
from agentzaaheen.core.vault import Keyring, NamePrinter, VaultError, load_master_key
from agentzaaheen.plugins.roles import STARTER_ROLES
from tools import dashboard_sources, laptop_db, name_prints, vault_key
from tools.agent_code_reads import AgentCodeReads
from tools.chat_tools import BuildLogs, Switched, model_chat, tools_for
from tools.dashboard_adding import LaptopAdding
from tools.dashboard_agent_schedules import AgentScheduleJob
from tools.dashboard_alert_keys import LaptopAlertKeys, LiveTester, saved_at_start, with_alert_keys
from tools.dashboard_ask import LaptopAsk, Phone, ntfy_phone
from tools.dashboard_backends import STATE_FILE as BACKEND_STATE
from tools.dashboard_backends import HeldReads, LaptopBackends
from tools.dashboard_board import LaptopBoardApprovals
from tools.dashboard_briefs import ProjectBriefs, project_briefs
from tools.dashboard_chain_schedules import ChainSchedules
from tools.dashboard_chat_setup import setup_kinds
from tools.dashboard_chats import ChatSweep
from tools.dashboard_cloud_chat import LaptopCloudChats, LaptopOpenAIKeys
from tools.dashboard_connections import (
    ConnectionsWiring,
    Vaulted,
    add_connection_options,
    connection_links,
    connection_statuses,
    connections_for,
    in_vault,
    joined_close,
    joined_start,
)
from tools.dashboard_connector_changes import Lines, changed_connectors, connections_in_use
from tools.dashboard_email import LaptopEmailRetriage
from tools.dashboard_expiry import cert_hosts, cert_reader, domain_reader, domains_list
from tools.dashboard_fact_sheets import LaptopFactSheets, SharedOf, SheetDesk, SheetSources, services_of
from tools.dashboard_folders import FolderIndex
from tools.dashboard_github_keys import GitHubKeys, VaultGitHub
from tools.dashboard_healthchecks import HealthchecksReader, healthchecks_list, healthchecks_reader
from tools.dashboard_knowledge import (
    ROOT as COMPANY_ROOT,
)
from tools.dashboard_knowledge import (
    Approved,
    CompanySync,
    KnowledgeSync,
    LaptopCompanyKnowledge,
    LaptopKnowledge,
    company_settings,
    knowledge_settings,
    wanted_documents,
)
from tools.dashboard_lessons import LessonRounds
from tools.dashboard_mcp import McpDriftCheck
from tools.dashboard_members import LaptopMembers
from tools.dashboard_models import (
    CHAT_TIMEOUT_S,
    GatedClassifier,
    LaptopModelHosts,
    LiveGate,
    ModelRetest,
    OwnAddresses,
    clean_model_url,
    gated_tools,
    host_opener,
    import_model_url,
    model_client,
    model_reach,
    resolve_model_hosts,
    retest_model_hosts,
    rows_now,
)
from tools.dashboard_monitoring import MONITORING_TOOLS, Backends, DatesWatch, LaptopMonitoring
from tools.dashboard_names import KeyFileOnDisk, NameRefresh, connected_feeds
from tools.dashboard_passkeys import LaptopPasskeys
from tools.dashboard_profile import LaptopProfiles, Repos
from tools.dashboard_publishing import (
    LaptopPublishing,
    PublishLooks,
    publish_endpoints,
)
from tools.dashboard_reembed import Reembed
from tools.dashboard_reread import Reread, start_rereads
from tools.dashboard_review import board_reviewer
from tools.dashboard_saved_keys import SavedGitHub
from tools.dashboard_scout import LaptopScout
from tools.dashboard_search import add_search_options, caps_usable, search_chain
from tools.dashboard_service_keys import (
    LaptopServiceKeys,
    LiveServiceTester,
    saved_services_at_start,
    with_service_keys,
)
from tools.dashboard_settings import LaptopSettings, LaptopSiteAddress, schedule_source
from tools.dashboard_setup import LaptopSetups
from tools.dashboard_sources import (
    Clock,
    ListNotUsableError,
    github_portfolio,
    usable_secret,
    utc_now,
)
from tools.dashboard_standby import LaptopStandby, Standby, StandbySends
from tools.dashboard_summaries import AlertLog, EmailMorning, Inbox, LaptopSummaries
from tools.dashboard_supabase import SUPABASE_SCHEDULE, SupabaseProject, supabase_list, supabase_portfolio
from tools.dashboard_switches import (
    Connected,
    LaptopAgentStates,
    LaptopBoard,
    LaptopChatAllow,
    LaptopClaudeKeys,
    LaptopCustomMcp,
    LaptopCustomPlugins,
    LaptopEmailDrafts,
    LaptopEmailSettings,
    LaptopModelKeys,
    LaptopProposals,
    LaptopServerTokens,
    LaptopSwitches,
    LaptopToolGrants,
    Prepare,
    connect,
    off_connectors,
)
from tools.dashboard_timeline import LaptopTimeline
from tools.dashboard_tracing import TracingNotStartedError, add_tracing_options, tracing_from
from tools.dashboard_uptime import (
    STATE_FILE,
    UptimeLive,
    ntfy_topic,
    start_watch,
    uptime_list,
    uptime_portfolio,
)
from tools.dashboard_watch_reads import HeldOf, WatchReads, shared_reads
from tools.dashboard_web import web_runs, web_tools
from tools.fact_sheet_code import ProjectCode
from tools.fix_guides import Project, fixes_list
from tools.key_dates import KeyDate, key_dates_list
from tools.slo_tool import AVAILABILITY_CONNECTOR, SloBook, TargetStandings, slo_book, slo_portfolio

UI_ROOT = Path(__file__).resolve().parent.parent / "apps" / "dashboard"
UI_BUILD = UI_ROOT / "dist"
CONTRACT_FIXTURE = UI_ROOT / "src" / "contract" / "sample.json"
PLUGINS_ROOT = UI_ROOT.parent.parent / "src" / "agentzaaheen" / "plugins"
# Our own role packs stay off GitHub (docs/ is local only); where they are not, the neutral starter
# library shipped in the package is used (white-label A1). --roles always wins.
OWN_ROLES = UI_ROOT.parent.parent / "docs" / "hr" / "roles"
ROLES_ROOT = OWN_ROLES if OWN_ROLES.is_dir() else STARTER_ROLES
CONTRACT_TIME = datetime(2026, 10, 18, 12, 0, tzinfo=UTC)
HOST = "127.0.0.1"
# Inside the self-host bundle's container only (ADR-044): the container's own addresses, which Docker
# reaches through the port the bundle publishes on the host's 127.0.0.1 only.
ALL_ADDRESSES = "0.0.0.0"  # noqa: S104  # nosec B104  # only with --listen-all, inside the container
SCOUT_TIMEOUT_S = 1200.0  # one scout answer takes 10 to 15 minutes on a server's CPU
ASK_TIMEOUT_S = 900.0  # one step of an asked agent: 1,200 tokens at ~4 a second, while a chat shares the CPU
TRIAGE_TIMEOUT_S = MODEL_TIMEOUT_S  # one email's class from the private model (a background job; ADR-045 E3)
MEANING_TIMEOUT_S = 30.0  # 16 passages take about 4 s on the server; a question well under 1 s
DEFAULT_PORT = 8765
type UptimeRules = dict[str, tuple[SiteRule, ...]]


type SupabaseList = dict[str, SupabaseProject]


def wiring_for(
    uptime: UptimeRules, backends: SupabaseList | None = None, repos: Mapping[str, str] | None = None
) -> dict[str, tuple[str, tuple[str, ...]]]:
    """Which card each connector feeds, on which projects, from this start's flags and local lists only.

    GitHub for the projects that read a repository, uptime and Supabase for those on their lists. Every
    other service (Paddle, Stripe...) is connected on the Customize page and is added for whichever
    workspace it is connected on (:func:`wiring_now`).
    """
    wiring = {"github": (CODE_CARD, tuple(dashboard_sources.GITHUB_REPOS if repos is None else repos))}
    if uptime:
        wiring["uptime"] = (UPTIME_CARD, tuple(uptime))
    if backends:
        wiring["supabase"] = ("supabase", tuple(backends))
    return wiring


def wiring_now(
    wired: Mapping[str, tuple[str, tuple[str, ...]]], portfolio: Portfolio
) -> dict[str, tuple[str, tuple[str, ...]]]:
    """``wired`` (from the start's flags and lists) with every service connected on the Customize page now.

    A connection in the vault feeds its own workspace's cards, whatever that workspace is called, so
    the Customize page shows it as used there (any customer's workspace, not only those named at start).
    """
    out = dict(wired)
    if not isinstance(portfolio, LivePortfolio):
        return out
    for connector, (card_id, projects) in portfolio.wiring().items():
        card, listed = out.get(connector, (card_id, ()))
        out[connector] = (card, (*listed, *(p for p in projects if p not in listed)))
    return out


def load_plugins(bundles: Sequence[Path] = ()) -> Registry:
    """Everything on disk, read once; anything that could not be read is said."""
    registry = load_registry(PLUGINS_ROOT, bundles)
    for problem in registry.problems:
        print(f"dashboard: the {problem.kind.value} at {problem.path} was not loaded: {problem.message}")
    return registry


def registry_for(  # noqa: PLR0913  # what is shown, what is on disk, and the projects each connector feeds
    portfolio: Portfolio,
    bundles: Sequence[Path] = (),
    registry: Registry | None = None,
    uptime: UptimeRules | None = None,
    backends: SupabaseList | None = None,
    *,
    repos: Mapping[str, str] | None = None,
) -> RegistryPage:
    """The Customize page: what is on disk, with each connector judged from the cards it feeds."""
    found = load_plugins(bundles) if registry is None else registry
    return registry_page(found, uses_from_cards(portfolio.project, wiring_for(uptime or {}, backends, repos)))


def contract_sample() -> str:
    """The sample API answers as JSON, for the UI's tests to check against its zod shapes."""
    portfolio = SamplePortfolio(CONTRACT_TIME)
    projects = portfolio.projects()
    made_up = {p.id: f"example/{p.id}" for p in projects}  # each sample project reads a made-up repository
    answers = {
        "projects": [p.model_dump(mode="json") for p in projects],
        "details": {p.id: _detail_json(portfolio, p.id) for p in projects},
        "models": portfolio.models().model_dump(mode="json"),
        "registry": registry_for(portfolio, repos=made_up).model_dump(mode="json"),
    }
    return json.dumps(answers, indent=2, ensure_ascii=False) + "\n"


def _detail_json(portfolio: SamplePortfolio, project_id: str) -> object:
    detail = portfolio.project(project_id)
    if detail is None:  # pragma: no cover - ids come from the same portfolio
        raise LookupError(project_id)
    return detail.model_dump(mode="json")


class _NotStartedError(Exception):
    """A requested real-data read failed, after saying why."""


def _real_data(  # noqa: PLR0913  # the options, the outside world, and what is switched off or listed
    ns: argparse.Namespace,
    env: Mapping[str, str],
    clock: Clock,
    transport: httpx.AsyncBaseTransport | None,
    *,
    off: frozenset[str] = frozenset(),
    uptime: UptimeRules | None = None,
    backends: SupabaseList | None = None,
    alerts: AlertLog | None = None,
    watchers: list[UptimeLive] | None = None,
    slo: SloBook | None = None,
    vaulted: Vaulted | None = None,
    repos: Mapping[str, str] | None = None,
    may_send: Callable[[], bool] | None = None,
    held: HeldReads | None = None,
) -> tuple[Portfolio | None, list[str]]:
    """The portfolio with every requested real source laid over the sample, and what is real.

    A connector in ``off`` (switched off on the Customize page) is not read at all, nor a flag's
    key already in the vault (``vaulted``: its connection serves the card, F21). GitHub reads
    ``repos`` (each project's saved repository; without it, ``GITHUB_REPOS``: none).
    GitHub is read again every hour and Supabase every minute (``held`` keeps those reads for the
    backend watch); uptime has its own 5-minute watch. ``may_send`` is asked before an uptime alert goes
    to the phone (none in standby, ADR-047).
    """
    vaulted = vaulted or Vaulted()
    repos = vaulted.repos(dashboard_sources.GITHUB_REPOS if repos is None else repos, ns.github_token_env)
    backends = vaulted.backends(backends or {})
    portfolio: Portfolio | None = None
    live: list[str] = []
    reads: list[Reread] = []
    asked_for = (
        ("github", ns.github_token_env),
        ("uptime", uptime),
        ("supabase", backends),
    )
    for connector, asked in asked_for:
        if asked and connector in off:
            print(f"dashboard: {connector} is switched off on the Customize page, so it was not read.")
    if ns.github_token_env and "github" not in off and repos:
        base = portfolio or SamplePortfolio(clock())
        portfolio = github_portfolio(
            base, ns.github_token_env, env, clock=clock, transport=transport, repos=repos, reads=reads
        )
        if portfolio is None:
            raise _NotStartedError
        live.append("GitHub for every project")
    if uptime and "uptime" not in off:
        base = portfolio or SamplePortfolio(clock())
        names = {p.id: p.name for p in base.projects()}
        watcher = start_watch(
            uptime,
            names,
            env,
            ns.ntfy_topic_env,
            clock=clock,
            transport=transport,
            on_alerts=alerts.add if alerts is not None else None,
            state=ns.log_dir.expanduser() / STATE_FILE if ns.log_dir is not None else None,
            may_send=may_send,
        )
        if watcher is None:
            raise _NotStartedError
        portfolio = uptime_portfolio(base, watcher, clock=clock)
        watcher.start()
        if watchers is not None:
            watchers.append(watcher)  # the Monitoring agents read its newest check
        live.append("uptime checks")
    if backends and "supabase" not in off:
        base = portfolio or SamplePortfolio(clock())
        portfolio = supabase_portfolio(
            base, backends, env, clock=clock, transport=transport, reads=reads, held=held
        )
        live.append("Supabase")
    if slo is not None and slo.reader is not None and AVAILABILITY_CONNECTOR not in off:
        base = portfolio or SamplePortfolio(clock())
        portfolio = slo_portfolio(base, slo, slo.reader, clock=clock, reads=reads)
        live.append("uptime targets")
    if reads:
        start_rereads(reads)
    return portfolio, live


def main(  # noqa: PLR0913  # the real world (files, server, env, network, clock) is injectable for tests
    argv: Sequence[str] | None = None,
    *,
    static_dir: Path = UI_BUILD,
    serve: Callable[[FastAPI, str, int], None] | None = None,
    environ: Mapping[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    clock: Clock = utc_now,
    prepare: Prepare = laptop_db.prepare,
    when_live: Callable[[], Awaitable[None]] | None = None,
) -> int:
    """Start the dashboard; 1 if the UI is not built, a read failed, or a token or the database is missing.

    ``when_live`` runs once this copy is live: at start, or at Go live when it started in standby (ADR-047;
    the bundle hands its Cloudflare Tunnel the token this way, ``tools.bundle_tunnel``).
    """
    ns = _parser().parse_args(argv)
    done = _preflight(ns, static_dir)
    if done is not None:
        return done
    if not caps_usable(ns):
        return 1
    env = os.environ if environ is None else environ
    log_file = _log_file(ns.log_dir)
    if log_file is False:
        return 1
    traced: list[Tracing] = []  # started by _start once the traces token may come from the vault
    try:
        return _start(
            ns,
            env,
            static_dir=static_dir,
            serve=serve,
            transport=transport,
            clock=clock,
            prepare=prepare,
            when_live=when_live,
            traced=traced,
        )
    finally:
        for tracing in traced:
            tracing.shutdown()
        if log_file is not None:
            log_file.stop()


def _traced(ns: argparse.Namespace, env: Mapping[str, str], traced: list[Tracing]) -> bool:
    """Start tracing as asked, into ``traced``; False once it said why it cannot start.

    Started once the keys are filled in, so its token may come from the vault (ADR-047 slice 5b-1); it
    covers the start's reads that follow.
    """
    try:
        tracing = tracing_from(ns, env)
    except TracingNotStartedError:
        return False
    if tracing is not None:
        traced.append(tracing)
    return True


def _log_file(folder: Path | None) -> LogFile | Literal[False] | None:
    """The started 30-day log file; ``None`` if not asked for; ``False`` once it said why it cannot start."""
    if folder is None:
        return None
    try:
        log_file = LogFile(folder.expanduser()).start()
    except OSError as exc:
        print(f"dashboard: cannot keep log files in {folder} ({type(exc).__name__}); pick another --log-dir.")
        return False
    print(f"dashboard: log lines are kept in {log_file.folder} for 30 days.")
    return log_file


def _local_peer(raw: str) -> str:
    """One private address that may count as this computer (the bundle's container gateway)."""
    try:
        address = ipaddress.ip_address(raw.strip())
    except ValueError:
        raise argparse.ArgumentTypeError("give one address, such as 172.18.0.1") from None
    if not address.is_private or address.is_unspecified or address.is_loopback:
        raise argparse.ArgumentTypeError("give the container network's gateway, a private address")
    return str(address)


def _parser() -> argparse.ArgumentParser:
    """The command-line options."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--export-contract", action="store_true", help="rewrite the UI's contract fixture")
    parser.add_argument("--github-token-env", help="env var holding the READ-ONLY GitHub token")
    parser.add_argument(
        "--model-url",
        help="the chat's model server: http://127.0.0.1:8766 (this laptop) or https://llm.agentzaaheen.com"
        " (our server, through the tunnel; with --switches it sends the saved server token and model key)",
    )
    parser.add_argument(
        "--embed-url",
        help="with --model-url, on the first start only: the meaning model's own address when it is not at"
        " --model-url (our server: http://127.0.0.1:8767); later, Customize, Models decides (a host written"
        " from it that nobody changed there follows a new address)",
    )
    parser.add_argument(
        "--search-url",
        help="with --model-url, on the first start only: our own search's (SearXNG) own address"
        " (our server: http://127.0.0.1:8768); later, Customize, Models decides (a host written from it that"
        " nobody changed there follows a new address)",
    )
    parser.add_argument(
        "--model-key-local",
        action="store_true",
        help="with --model-url, on the first start only: the model servers at http://127.0.0.1 answer only"
        " calls with our server model's key (the one sealed in the vault), so their hosts name it",
    )
    parser.add_argument(
        "--bundles", type=Path, action="append", default=[], help="show plugin bundles in DIR"
    )
    parser.add_argument(
        "--switches", action="store_true", help="on/off switches, kept in the laptop database"
    )
    parser.add_argument(
        "--vault-key",
        type=Path,
        default=vault_key.KEY_FILE,
        help="the vault's master key file (with --switches: saving the Claude key needs it)",
    )
    parser.add_argument(
        "--names-key",
        type=Path,
        default=name_prints.KEY_FILE,
        help="the customer-name fingerprint key: agents' findings are checked for our customers' names",
    )
    parser.add_argument(
        "--recover-owner",
        nargs="?",
        const="",
        default=None,
        metavar="USER_ID",
        help="recover an owner (default: the first) with a printed code: a new passkey, and the owner's "
        "other passkeys stop working; with no passkey yet, set up the first (needs --switches)",
    )
    parser.add_argument(
        "--enrol-passkey",
        dest="recover_owner",
        action="store_const",
        const="",
        help="the old name of --recover-owner",
    )
    parser.add_argument(
        "--keep-other-passkeys",
        action="store_true",
        help="with --recover-owner: add the new passkey and keep the owner's others working",
    )
    parser.add_argument(
        "--no-sign-in", action="store_true", help="do not ask for a Windows Hello sign-in (our server's copy)"
    )
    parser.add_argument(
        "--uptime", type=Path, help="check the addresses in this local list (projects/uptime.yaml)"
    )
    parser.add_argument("--ntfy-topic-env", help="env var holding the secret ntfy topic for uptime alerts")
    parser.add_argument("--supabase", type=Path, help="read the Supabase projects in this local list")
    parser.add_argument(
        "--healthchecks", type=Path, help="each project's Healthchecks checks, for Monitoring (local list)"
    )
    parser.add_argument("--healthchecks-key-env", help="env var holding the read-only Healthchecks key")
    parser.add_argument(
        "--domains", type=Path, help="each project's own .com/.net domains, for Monitoring (local list)"
    )
    parser.add_argument("--fixes", type=Path, help="give the chat the fix guides in this local file")
    parser.add_argument(
        "--slo", type=Path, help="give the chat each project's SLOs from this local list (projects/slo.yaml)"
    )
    parser.add_argument(
        "--checker-db", help="ACCOUNT_ID/DATABASE_ID of the external checker's D1, for the SLO numbers"
    )
    parser.add_argument("--checker-db-key-env", help='env var holding the Cloudflare "D1 Read" key')
    parser.add_argument(
        "--roles",
        type=Path,
        default=ROLES_ROOT,
        help="the role library for the Agents tab (needs --switches)",
    )
    parser.add_argument(
        "--briefing-ping-env",
        help="env var holding the Healthchecks ping address told after each sent briefing (needs --switches)",
    )
    parser.add_argument(
        "--knowledge",
        type=Path,
        help="each project's product documents to read from its repository, for its chat (needs --switches)",
    )
    parser.add_argument(
        "--company-knowledge",
        type=Path,
        help="our own documents (files and folders here) for the Board's chat only (needs --switches)",
    )
    parser.add_argument(
        "--company-root",
        type=Path,
        default=COMPANY_ROOT,
        help="the folder the --company-knowledge paths are read from (default: this repository's folder;"
        " our server: the folder its documents are copied to)",
    )
    parser.add_argument(
        "--briefs",
        type=Path,
        help="each project's short brief (<workspace>.md in this folder), read first by its asked agents",
    )
    parser.add_argument(
        "--folders",
        action="store_true",
        help="let the Chairman connect folders on this laptop to projects (F18; never on our server)",
    )
    parser.add_argument(
        "--meaning",
        action="store_true",
        help="search documents by meaning as well as words, with the meaning model at --model-url (F12)",
    )
    parser.add_argument(
        "--keys",
        type=Path,
        help="the key list (names, end dates, how to renew; no secrets): the briefing warns 14 days before",
    )
    parser.add_argument(
        "--briefing-zone",
        help="the briefing's time zone, over the one saved in Customize, Settings (needs --switches)",
    )
    parser.add_argument(
        "--log-dir", type=Path, help="also keep every log line in this folder, one file a day, for 30 days"
    )
    parser.add_argument(
        "--listen-all",
        action="store_true",
        help="listen on every address: only inside the self-host bundle's container, whose port is"
        " published on the host's 127.0.0.1 only (ADR-044); never on a laptop or server",
    )
    parser.add_argument(
        "--local-peer",
        type=_local_peer,
        action="append",
        default=[],
        metavar="ADDRESS",
        help="with --listen-all: this exact private address (the container network's gateway) also counts"
        " as this computer for the first passkey with no code (ADR-SEC-015)",
    )
    parser.add_argument(
        "--standby-file",
        type=Path,
        help="start in standby while this file exists (a restored or rehearsal copy, ADR-047): the page and"
        " its checks work, but no mailbox is read, nothing is sent and no timed job runs until the owner"
        " presses Go live with their passkey, which removes the file",
    )
    add_search_options(parser)
    add_tracing_options(parser)
    add_connection_options(parser)
    return parser


def _preflight(ns: argparse.Namespace, static_dir: Path) -> int | None:
    """Export the contract, or refuse an odd port or a missing UI; ``None`` to go on and serve."""
    if ns.export_contract:
        CONTRACT_FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        CONTRACT_FIXTURE.write_text(contract_sample(), encoding="utf-8", newline="\n")
        print(f"dashboard: wrote {CONTRACT_FIXTURE.relative_to(UI_ROOT.parent.parent).as_posix()}")
        return 0
    if not 1024 <= ns.port <= 65535:
        print("dashboard: pick a port between 1024 and 65535.")
        return 1
    if not (static_dir / "index.html").is_file():
        print("dashboard: the web UI is not built yet. Run: cd apps/dashboard && npm ci && npm run build")
        return 1
    try:
        zoneinfo.ZoneInfo(ns.briefing_zone or DEFAULT_ZONE)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        print(f"dashboard: {ns.briefing_zone!r} is not a time zone Agent Zaaheen knows (try Asia/Dubai).")
        return 1
    return _recovery_problem(ns) or _own_address_problem(ns)


def _own_address_problem(ns: argparse.Namespace) -> int | None:
    """1 (after saying why) if --embed-url or --search-url cannot be used; else ``None``."""
    if ns.model_key_local and not ns.model_url:
        print("dashboard: --model-key-local only goes with --model-url (it is that model's key).")
        return 1
    for option, url in (("--embed-url", ns.embed_url), ("--search-url", ns.search_url)):
        if url and not ns.model_url:
            print(f"dashboard: {option} only goes with --model-url (it moves one of that model's jobs).")
            return 1
        if url and clean_model_url(url) is None:
            print(
                f"dashboard: {option} {url} is not an address the model client accepts; give http://127.0.0.1"
                " with a port (a model on this computer) or an https address, with no path."
            )
            return 1
    return None


def _recovery_problem(ns: argparse.Namespace) -> int | None:
    """1 (after saying why) if the recovery options cannot work together; else ``None``."""
    if ns.recover_owner is not None and not ns.switches:
        print("dashboard: --recover-owner needs --switches (passkeys are kept in the laptop database).")
        return 1
    if ns.local_peer and not ns.listen_all:
        print("dashboard: --local-peer only goes with --listen-all (inside the self-host bundle container).")
        return 1
    if ns.keep_other_passkeys and ns.recover_owner is None:
        print("dashboard: --keep-other-passkeys only goes with --recover-owner.")
        return 1
    if ns.recover_owner and _user_id(ns.recover_owner) is None:
        print("dashboard: --recover-owner takes an owner's user id (a uuid), or nothing for the first owner.")
        return 1
    return None


def _user_id(text: str) -> UUID | None:
    """``text`` as a user id, or None if it is not a uuid."""
    try:
        return UUID(text)
    except ValueError:
        return None


def install_projects(connected: Connected | None, clock: Clock) -> tuple[frozenset[str], dict[str, str]]:
    """The projects the local lists may name, and the repository each one reads (white label, G4).

    With the database: the install's own (every address it has used; a fresh install has none, which
    is said). Without one: the sample's projects, which read no repository.
    """
    if connected is None:
        return frozenset(p.id for p in SamplePortfolio(clock()).projects()), dict(
            dashboard_sources.GITHUB_REPOS
        )
    if all(w.slug == laptop_db.INSTALL_SLUG for w in connected.workspaces):
        print('dashboard: there are no projects yet; add your first on the Home page ("Add a project").')
    return connected.slugs, dict(connected.repos)


def _start(  # noqa: PLR0913, PLR0915  # the parsed options and the outside world; one line per start-up part
    ns: argparse.Namespace,
    env: Mapping[str, str],
    *,
    static_dir: Path,
    serve: Callable[[FastAPI, str, int], None] | None,
    transport: httpx.AsyncBaseTransport | None,
    clock: Clock,
    prepare: Prepare,
    when_live: Callable[[], Awaitable[None]] | None = None,
    traced: list[Tracing],
) -> int:
    """Read what was asked for, wire the switches and the chat, then serve.

    ``traced`` receives the tracing started here, for the caller to shut down after the serve.
    """
    registry = load_plugins([b.expanduser() for b in ns.bundles])
    # Standby (ADR-047): one gate for everything that reaches outward or runs on a timer (dashboard_standby).
    standby = Standby(ns.standby_file.expanduser() if ns.standby_file is not None else None)
    connected = connect(registry, prepare) if ns.switches else None
    if ns.switches and connected is None:
        return 1
    db_url = connected.url if connected else None
    keyring = vault_key.load_keyring(ns.vault_key) if connected is not None else None
    # The alert keys saved on the page (ADR-047 slice 2): a credential wins; one found nowhere is left off.
    alerting = with_alert_keys(ns, env, saved_at_start(db_url, keyring))
    ns, env = alerting.ns, alerting.env
    # The service keys saved on the page (ADR-047 slice 5b-1), the same way: search, Healthchecks, traces.
    servicing = with_service_keys(ns, env, saved_services_at_start(db_url, keyring))
    ns, env = servicing.ns, servicing.env
    if not _traced(ns, env, traced):
        return 1
    # Once, with the database: today's address as the first model host; then the tenant's hosts decide
    # which host does each job (ADR-046 slice 2), or --model-url as before when there are none.
    own = OwnAddresses(ns.embed_url, ns.search_url, local_key=ns.model_key_local)
    import_model_url(db_url, laptop_db.LAPTOP_TENANT, ns.model_url, clock=clock, own=own)
    routes = resolve_model_hosts(db_url, laptop_db.LAPTOP_TENANT, ns.model_url, clock=clock, own=own)
    projects, repos = install_projects(connected, clock)
    try:
        uptime = uptime_list(ns.uptime, projects)
        backends = supabase_list(ns.supabase, projects)
        checks = healthchecks_list(ns.healthchecks, projects)
        domains = domains_list(ns.domains, projects)
        fixes = fixes_list(ns.fixes, projects)
        slo = slo_book(
            ns.slo, projects, env, ns.checker_db_key_env, ns.checker_db, clock=clock, transport=transport
        )
        key_dates = key_dates_list(ns.keys)
        listed_docs = knowledge_settings(ns.knowledge)
        our_docs = company_settings(ns.company_knowledge)
        off = off_connectors(connected.standing, registry) if connected else frozenset[str]()
        if ns.github_token_env and "github" not in off and not repos:
            print("dashboard: no project reads a GitHub repository yet, so GitHub was not read.")
        alerts = AlertLog(clock)  # the phone alerts, counted for the daily summaries
        watchers: list[UptimeLive] = []
        supabase_reads = HeldReads("supabase", SUPABASE_SCHEDULE)
        with span("dashboard start"):  # every start-up read in one trace
            portfolio, live = _real_data(
                ns,
                env,
                clock,
                transport,
                off=off,
                uptime=uptime,
                backends=backends,
                alerts=alerts,
                watchers=watchers,
                slo=slo,
                vaulted=in_vault(connected.url if connected else None, laptop_db.LAPTOP_TENANT),
                repos=repos,
                may_send=standby.may_send,
                held=supabase_reads,
            )
    except (_NotStartedError, ListNotUsableError):
        return 1
    chosen = portfolio or SamplePortfolio(clock())
    switches = None
    # Which connector is live for which project is judged from the cards on every read of the Customize
    # page (its Connectors, each project's Tech stack, the Sources): never once at start, when no card has
    # synced yet. ``chosen`` is read when asked, so it is the board with the services connected on the
    # Customize page once that is built below.
    wired = wiring_for(uptime, backends, repos)

    def uses_now() -> dict[str, dict[str, Use]]:
        return uses_from_cards(chosen.project, wiring_now(wired, chosen))

    library = _library(ns.roles)
    # Whether data may go to a host is asked each time it would be sent, against the rows as they are
    # then (ADR-046 slice 4): a stale or refused host closes at once, a fresh pass opens without a restart.
    gate = LiveGate(routes, clock=clock)
    # web.search (F15): Exa, then Tavily (each with its key), then our own SearXNG on the search job's
    # host, only while that host may have the words (asked at each search), with the switches' Access token.
    ours = OurSearch(routes.search, transport, gate=gate.search_open) if routes.search is not None else None
    search = search_chain(ns, env, None if ours is None else ours.search, clock=clock, transport=transport)
    # Where the dashboard answers (ADR-042 §8): localhost, and the owner's https site address once one is
    # saved (read at start, changed on save with no restart); the site only where sign-in is on.
    sites = Sites(Site(origin=f"http://localhost:{ns.port}"))
    # What the chat may ask to do (ADR-SEC-019): the setup helper's kinds (ADR-SEC-021), and the test note
    # behind its flag. Their doors are bound below as the database, the project list and Connect are ready.
    setup_doors, setup = setup_kinds(library, clock)
    kinds = (*setup, *chat_kinds(env))
    if connected is not None:
        code = secrets.token_hex(4) if ns.recover_owner is not None else None
        switches = LaptopSwitches(
            connected.url,
            registry,
            uses_now,
            clock,
            site=sites.local,
            enrol_code=code,
            recover_user=_user_id(ns.recover_owner) if ns.recover_owner else None,
            keep_others=ns.keep_other_passkeys,
            # The first passkey with no code (ADR-SEC-015): only where the page asks for sign-in, so
            # never on our server's copy (--no-sign-in, which serves no pages).
            first_run=not ns.no_sign_in,
            library=library,
            keyring=keyring,
            tools=agent_tools(search=search is not None),
            tool_runs=web_runs(searcher=None if search is None else search.search),
            names=NameKey(_name_printer(ns.names_key)),
            chat_kinds=kinds,
        )
        setup_doors.bind_switches(switches)
        if ours is not None:
            ours.connect(switches)
        gate.connect(rows_now(switches))
        # Customize → Models: the Test reaches a host through the probe; a folder's Our server approval
        # records the chat's private host (ADR-046 slice 4).
        switches.connect_models(opener=host_opener(switches, transport=transport), folder_host=gate.chat_tie)
        if code is not None:
            kept = "keep working" if ns.keep_other_passkeys else "stop working once the new one is set up"
            print(
                "dashboard: owner recovery is open: a new passkey is set up for the owner, and their other "
                f"passkeys {kept} (with no passkey yet, this sets up the first). Type the code on the "
                f"sign-in page or the Customize page's Passkeys tab, at localhost, or at your site address "
                f"to make a passkey that works there. The code to type on the Customize page is {code}"
            )
    # GitHub (G25), unless switched off: each workspace's GitHub connection in the vault first, the key given
    # at start for the rest. Adding a project lists the repositories they cover, each workspace page shows
    # what its repository is built with, and product documents are read with them.
    github_token = (env.get(ns.github_token_env or "", "") if "github" not in off else "").strip()
    usable = SecretStr(github_token) if github_token and usable_secret(github_token) else None
    github = _github_keys(usable, switches, keyring, off=off)
    adding = LaptopAdding(switches, github, transport) if switches is not None else None
    profiles = LaptopProfiles(github, _repos_of(switches, repos), clock, transport)
    scout = _scout(
        routes.chat,
        switches,
        keys=github,
        library=library,
        profiles=profiles,
        clock=clock,
        transport=transport,
    )
    meaning = _meaning(routes.embed, switches, transport) if ns.meaning else None
    # The workspaces the door knows (ADR-039): the laptop database's, or the sample's without it.
    known = connected.workspaces if connected else sample_workspaces(chosen)
    # Read again whenever a workspace is archived or brought back.
    directory = WorkspaceDirectory(known)
    # Emails are customer data (ADR-045): the chat's host sorts them and agents read them only while
    # data_allowed says customer data may go to it, asked each time; otherwise code rules sort them alone.
    classifier = _classifier(routes.chat, switches, transport) if switches is not None else None
    # Customize -> Customer names (G24): the name key made in-app and swapped in with no restart; filled from
    # each project's connected Paddle and Stripe, its email senders and names typed by hand.
    name_check = (
        NameCheck(switches.database, laptop_db.LAPTOP_TENANT, key=switches.name_key,
                  key_file=KeyFileOnDisk(ns.names_key), clock=clock, passkeys=switches.passkey_signer)
        if switches is not None
        else None
    )  # fmt: skip
    # Services connected on the Customize page (F21): Connect, live cards, their reader, the import banner.
    wiring = connections_for(
        ns, env, registry, plugins_root=PLUGINS_ROOT, laptop=switches, directory=directory, off=off,
        tenant=laptop_db.LAPTOP_TENANT, keyring=keyring, clock=clock, transport=transport,
        repos=repos, backends=backends,
        classifier=GatedClassifier(classifier, gate.chat_open) if classifier is not None else None,
        sender_names=name_check.seen if name_check is not None else None,
        names=switches.name_source if switches is not None else None,
        no_names=switches.no_names if switches is not None else None,
        github=SavedGitHub(github, switches.repos_in_use, transport, clock) if switches is not None else None,
    )  # fmt: skip
    names_daily = _names_daily(name_check, switches, wiring, transport)
    email = wiring.email if wiring is not None else None
    email_reads = (
        EmailReads(
            switches.database,
            laptop_db.LAPTOP_TENANT,
            directory.by_id,
            statuses=connection_statuses(switches.database, laptop_db.LAPTOP_TENANT),
        )
        if switches is not None and email is not None
        else None
    )
    chosen = wiring.board(chosen) if wiring is not None else chosen
    # Our server folders' passages go with a project's chat question (F18 3a) and to agents asked there
    # (3b): both use the chat's host, so only while customer data may go to it (asked each time), and only
    # from folders approved for that very host (ADR-046 slice 4).
    folder_passages = (
        FolderPassages(
            switches.folder_control, home=Path.home(), env=env, clock=clock, workspace_of=directory.by_id,
            private_host=gate.private_chat,
        )
        if switches is not None and ns.folders
        else None
    )  # fmt: skip
    # An asked agent reads its own project's live GitHub, Paddle and Supabase cards (F15 slice 4), a pull
    # request or a file with its own project's GitHub key, and the daily summaries' numbers (quality #3, #5).
    at_start = read_at_start(wired, _repos_of(switches, repos), github=bool(ns.github_token_env))
    connector_reads = ConnectorReads(
        lambda: chosen,
        directory.by_id,
        code=AgentCodeReads(github, _repos_of(switches, repos), transport) if github.possible else None,
        history=_summary_history(switches) if switches is not None else None,
        clock=clock,
        statuses=connection_statuses(switches.database, laptop_db.LAPTOP_TENANT)
        if switches is not None
        else None,
        at_start=at_start,
    )
    # ... its revenue, from whichever payment services its project connected
    payment_reads = PaymentReads(
        lambda: chosen,
        directory.by_id,
        statuses=connection_statuses(switches.database, laptop_db.LAPTOP_TENANT)
        if switches is not None
        else None,
        history=_summary_history(switches) if switches is not None else None,
        clock=clock,
    )
    # ... and what its team found lately (agent quality #4).
    findings_reads = (
        FindingsReads(switches.database, laptop_db.LAPTOP_TENANT, directory.by_id, clock)
        if switches is not None
        else None
    )
    # What a person approved for each project (0078): its agents' brief, and the documents read for it.
    # A new setup keeps clear of what already starts by itself in any project (S9: one local model for all).
    setups = (
        LaptopSetups(
            switches,
            library,
            clock=clock,
            workspaces=directory.all,
            statuses=connection_statuses(switches.database, laptop_db.LAPTOP_TENANT),
            payments=payment_reads.connected,
        )
        if switches is not None
        else None
    )
    # Each project's hosted backend, watched for a change (paused, unhealthy, not read): one phone alert, and
    # the 5-minute Monitoring's finding. A connection made on the page is asked before the start's list.
    hosted = LaptopBackends(
        held=(_held_by(chosen), supabase_reads.of),
        directory=directory,
        clock=clock,
        topic=ntfy_topic(env, ns.ntfy_topic_env) if ns.ntfy_topic_env else None,
        transport=transport,
        may_send=standby.may_send,
        on_alerts=alerts.add,
        state=ns.log_dir.expanduser() / BACKEND_STATE if ns.log_dir is not None else None,
    )
    monitoring = _monitoring(
        switches,
        directory=directory,
        watchers=watchers,
        uptime=uptime,
        checks=checks,
        reader=lambda: (
            healthchecks_reader(env, ns.healthchecks_key_env, clock=clock, transport=transport)
            if "healthchecks" not in off
            else None
        ),
        dates=lambda: _dates_watches(uptime, domains, off=off, clock=clock, transport=transport),
        clock=clock,
        targets=(
            TargetStandings(slo, slo.reader, clock=clock)
            if slo is not None and slo.reader is not None and AVAILABILITY_CONNECTOR not in off
            else None
        ),
        backends=hosted.looks,
    )
    # ... and an asked Monitoring agent its project's newest health reads: the watches' and the page's.
    watch_reads = WatchReads(
        None if monitoring is None else monitoring.watched,
        _held_by(chosen),
        directory.by_id,
        clock,
        statuses=connection_statuses(switches.database, laptop_db.LAPTOP_TENANT)
        if switches is not None
        else None,
    )
    sheets = SheetDesk()  # what agents and the Board read of each project's fact sheet, made further below
    asking = _asking(
        routes.chat,
        switches,
        library=library,
        transport=transport,
        workspace_tools=_workspace_tools(
            connector_reads.tools_for,
            payment_reads.tools_for,
            watch_reads.tools_for,
            *(() if findings_reads is None else (findings_reads.tools_for,)),
            *(() if folder_passages is None else (folder_passages.tools_for,)),
            # email.read (ADR-045 E3), only while customer data may go to the chat's host
            *(
                ()
                if email_reads is None
                else (gated_tools(gate.chat_open, email_reads.tools_for, hidden=tuple(MAILBOXES.values())),)
            ),
        ),
        briefs=project_briefs(ns.briefs) if switches is not None else None,
        approved_brief=setups.brief if setups is not None else None,
        clock=clock,
        workspaces=directory.all,  # tasks left at a stop are picked up at the next start
        phone=_task_phone(env, ns.ntfy_topic_env, transport, standby.may_send),
        sheets=sheets,
    )
    chat: ChatBackend | None = None
    if routes.chat is not None:
        # The chat's failed build log reads each project's GitHub with that project's own key (G27).
        build_logs = BuildLogs(github, directory.all, _repos_of(switches, repos), transport)
        chat = _chat(
            routes.chat,
            build_logs,
            registry=registry,
            switches=switches,
            workspaces=directory,
            clock=clock,
            transport=transport,
            fixes=fixes,
            logs=LogFolder(ns.log_dir.expanduser()) if ns.log_dir is not None else None,
            slo=slo,
            repos=repos,
            actions=[kind.tool_for_chat(current) for kind in kinds],
        )
        if chat is None:
            return 1
    summaries = _summaries(
        ns,
        env,
        switches,
        portfolio=chosen,
        directory=directory,
        alerts=alerts,
        watched=frozenset(uptime) if uptime and "uptime" not in off else frozenset(),
        key_dates=key_dates,
        clock=clock,
        transport=transport,
        inbox=email.inbox_fact if email is not None else None,
        email_report=email.morning_report if email is not None else None,
        backends=hosted.lines,
        # A connector in use whose files an update changed is off until approved again: said each morning.
        switched_off=changed_connectors(
            switches.standing,
            registry,
            connections_in_use(switches.database, laptop_db.LAPTOP_TENANT),
            directory,
            {connector: projects for connector, (_, projects) in wired.items()},
        )
        if switches is not None
        else None,
    )
    # What changed and when (sites down and up, health), recorded once a minute for good (V1 review 5).
    timeline = _timeline(
        switches, summaries, portfolio=chosen, directory=directory, alerts=alerts, clock=clock
    )
    # Each project's fact sheet, collected by code about once an hour: agents and the Board read it.
    fact_sheets = _fact_sheets(
        switches, summaries, registry=registry, portfolio=chosen, directory=directory, off=off,
        code=ProjectCode(github, _repos_of(switches, repos), transport), clock=clock,
        documents=partial(
            wanted_documents, listed=listed_docs, approved=setups.documents if setups is not None else None
        ),
        shared=shared_reads(at_start, watch_reads),
    )  # fmt: skip
    sheets.open(fact_sheets)
    # Agent chains started on their own schedule, in the settings' time zone (ADR-049 slice c).
    schedules = _chain_schedules(switches, asking, summaries, directory=directory, clock=clock)
    # Single agents given their standing task on their own schedule, in the same time zone (0077).
    agent_schedules = _agent_schedules(switches, asking, summaries, directory=directory, clock=clock)
    # What agents learn from Not important marks: proposed daily, decided by a person (ADR-050 slice 1).
    lessons = (
        LessonDesk(
            switches.database,
            laptop_db.LAPTOP_TENANT,
            clock=clock,
            names=switches.name_source,
            passkeys=switches.passkey_signer,
            library=library,
        )
        if switches is not None
        else None
    )
    lesson_rounds = LessonRounds(lessons.round_all, directory, clock=clock) if lessons is not None else None
    # An accepted result published as a GitHub pull request, with a person's passkey (ADR-SEC-024).
    endpoints = publish_endpoints(registry)
    publishing = (
        LaptopPublishing(
            switches,
            registry,
            endpoints,
            keyring,
            names=switches.name_source,
            standby=lambda: standby.on,
            clock=clock,
            transport=transport,
        )
        if switches is not None and endpoints is not None
        else None
    )
    publish_looks = PublishLooks(publishing.publishing, directory) if publishing is not None else None
    # Every chat kept 12 months (F19): old ones removed at start, then daily.
    sweep = ChatSweep(switches.forget_old_chats, directory) if switches is not None else None
    # Approved custom MCP servers re-checked at start, then hourly: changed tools switch one off (ADR-041).
    drift = McpDriftCheck(switches.check_mcp_drift) if switches is not None else None
    # Each model host re-tested once a day (ADR-046 slice 3): a round 5 minutes after start, then hourly.
    retest = (
        ModelRetest(partial(retest_model_hosts, switches, clock=clock, transport=transport))
        if switches is not None
        else None
    )
    # Documents go to the meaning host only while it may have them, asked each round (ADR-046 slice 5).
    documents_open = partial(_documents_open, gate)
    # Each project's listed product documents, read at start and every 6 hours, for its chat (F12), and at
    # once when a connection changes, so a GitHub connected on the page is read with no restart (G25).
    docs = _product_docs(
        listed_docs, directory, switches, github, wiring, clock=clock, transport=transport, meaning=meaning,
        allowed=documents_open, approved=setups.documents if setups is not None else None,
    )  # fmt: skip
    # Our own listed documents, read at start and every 15 minutes, for the Board's chat only (F12 slice 2).
    company = (
        CompanySync(
            our_docs,
            switches.company_knowledge,
            clock=clock,
            root=ns.company_root,
            meaning=meaning,
            allowed=documents_open,
        )
        if switches is not None and our_docs
        else None
    )
    # Passages read for meaning by another model (or size) are read again a few at a time (ADR-046 slice 5).
    reembed = (
        Reembed(meaning, partial(_shelves, switches, directory), allowed=documents_open)
        if switches is not None and meaning is not None
        else None
    )
    # Folders on this laptop (F18): only with --folders, which our server never passes.
    laptop_folders = (
        LaptopFolders(switches.folder_control, home=Path.home(), env=env, private_host=gate.private_chat)
        if switches is not None and ns.folders
        else None
    )
    folder_index = (
        FolderIndex(switches.folder_control, directory, home=Path.home(), env=env, clock=clock)
        if switches is not None and ns.folders
        else None
    )

    def page() -> RegistryPage:  # without a database: the same page, each connector judged when asked
        return registry_page(registry, uses_now())

    # The owner's site address (ADR-042 §8): only where sign-in is on. Without sign-in every request acts
    # as the owner, so such a copy must never answer anything but this computer's own address.
    sign_in_gate = _gate(switches, directory, clock) if not ns.no_sign_in else None
    site_address = (
        LaptopSiteAddress(switches, sites, end_sessions_at=sign_in_gate.end_at)
        if switches is not None and sign_in_gate is not None
        else None
    )
    # The Connectors tab's Connect; the chat's Connect cards offer the same services (ADR-SEC-021).
    desk = wiring.desk() if wiring is not None else None
    setup_doors.bind(directory, None if desk is None else (lambda: desk.catalogue))
    # Claude or GPT in the chat on the owner's own key (V1-REVIEW item 7): offered once the key is saved and
    # its notice accepted; every reply cleared by the model gate (customer data, the monthly cap).
    cloud = (
        LaptopCloudChats(
            switches,
            keyring,
            clock=clock,
            transport=transport,
            actions=[kind.tool_for_chat(current) for kind in kinds],
            advice=ChatAdvice(switches.database, laptop_db.LAPTOP_TENANT, directory.find).section,
        )
        if switches is not None
        else None
    )
    app = create_app(
        chosen,
        static_dir=static_dir,
        sites=sites,
        site_address=site_address,
        chat=chat,
        cloud=cloud,
        openai_key=LaptopOpenAIKeys(cloud) if cloud is not None else None,
        registry=page,
        switches=switches,
        workspaces=directory,
        agents=switches,
        removal=switches,
        adding=adding,
        profiles=profiles,
        scout=scout,
        asking=asking,
        chains=_chains(switches, asking, summaries),
        agent_schedules=DashboardAgentSchedules(
            switches.agent_schedule_control, partial(_settings_zone, summaries)
        )
        if switches is not None and summaries is not None
        else None,
        # A project set up with one approval: brief, documents, agents, schedules, cap, Board (0078)
        setups=DashboardSetup(
            setups.control,
            partial(_settings_zone, summaries),
            docs.wake if docs is not None else None,
            setups.around,
        )
        if setups is not None and summaries is not None
        else None,
        # The Proposals tab's chain results: the Board reviewer's note, then Accept or Set aside (slice d)
        chain_results=DashboardChainResults(switches.chain_results) if switches is not None else None,
        # ... and an accepted one published with a passkey; standby is one of its brakes (ADR-047)
        publishing=publishing,
        # A project's "Board approvals" switch: the Board accepts routine chain results itself (ADR-051)
        board_approvals=LaptopBoardApprovals(switches, clock=clock) if switches is not None else None,
        lessons=lessons,
        summaries=summaries,
        timeline=timeline,
        logs=LogFolder(ns.log_dir.expanduser()) if ns.log_dir is not None else None,
        claude_key=LaptopClaudeKeys(switches) if switches is not None else None,
        server_token=LaptopServerTokens(switches) if switches is not None else None,
        model_key=LaptopModelKeys(switches) if switches is not None else None,
        settings=LaptopSettings(switches) if switches is not None else None,
        model_hosts=LaptopModelHosts(switches) if switches is not None else None,
        rereading=reembed,
        name_check=name_check,
        own_passkeys=LaptopPasskeys(switches) if switches is not None else None,
        local_peers=tuple(ns.local_peer),
        members=LaptopMembers(switches) if switches is not None else None,  # ADR-042 slice 4
        standby=LaptopStandby(standby, switches, clock) if ns.standby_file is not None else None,
        alert_keys=LaptopAlertKeys(
            switches,
            keyring,
            may_send=standby.may_send,
            tester=LiveTester(clock, transport),
            clock=clock,
            from_credential=alerting.from_credential,
        )
        if switches is not None
        else None,  # ADR-047 slice 2
        service_keys=LaptopServiceKeys(
            switches,
            keyring,
            tester=LiveServiceTester(clock, transport),
            clock=clock,
            from_credential=servicing.from_credential,
        )
        if switches is not None
        else None,  # ADR-047 slice 5b-1
        chats=switches,
        custom_mcp=LaptopCustomMcp(switches) if switches is not None else None,
        connections=desk,
        custom_plugins=LaptopCustomPlugins(switches) if switches is not None else None,
        proposals=LaptopProposals(switches) if switches is not None else None,
        email_drafts=LaptopEmailDrafts(switches) if switches is not None else None,  # ADR-045 E4
        # ADR-SEC-002 (E5): approve and send; refused while this copy is in standby (ADR-047)
        email_sends=StandbySends(email.sends(), standby) if email is not None else None,
        draft_grants=LaptopToolGrants(switches) if switches is not None else None,
        email_settings=LaptopEmailSettings(switches) if switches is not None else None,  # ADR-045 E3 lists
        chat_allow=LaptopChatAllow(switches) if switches is not None else None,  # ADR-SEC-019
        # Another look by the private model at emails it never classified (0056); the reader takes it
        email_retriage=(
            LaptopEmailRetriage(switches.database, laptop_db.LAPTOP_TENANT, clock=clock)
            if switches is not None
            else None
        ),
        # Home's Action required: how many emails wait for a person (counts only; V1 review, item 2)
        emails_waiting=(
            EmailsWaitingDesk(switches.database, laptop_db.LAPTOP_TENANT, clock=clock)
            if switches is not None
            else None
        ),
        # The chat's facts name each project's agents and whether they are on (counts and state only)
        agent_states=LaptopAgentStates(switches) if switches is not None else None,
        # The Email tab's shared mailboxes of an Outlook connection (ADR-SEC-020, 0063)
        email_shared=email.shared() if email is not None else None,
        # The Email tab's "Needs you" list, Dealt with / Not important (0058), and Mark all (a passkey)
        email_needs_you=(
            EmailNeedsYouDesk(
                switches.database, laptop_db.LAPTOP_TENANT, clock=clock, passkeys=switches.passkey_signer
            )
            if switches is not None
            else None
        ),
        board=LaptopBoard(switches) if switches is not None else None,
        folders=laptop_folders,
        session=sign_in_gate,
        owner=switches.owner if switches is not None else None,  # who acts when nobody signs in
        knowledge=LaptopKnowledge(
            switches.knowledge,
            listed_docs,
            meaning=meaning,
            approved=setups.documents if setups is not None else None,
        )
        if switches is not None
        else None,
        folder_passages=folder_passages if chat is not None else None,
        company=LaptopCompanyKnowledge(switches.company_knowledge, meaning=meaning)
        if switches is not None and our_docs
        else None,
        # In standby every job and reader below is kept, not started, until the owner goes live (ADR-047).
        on_start=_site_first(
            site_address,
            standby.gate(
                _live_first(
                    when_live,
                    joined_start(
                        _starter(
                            summaries,
                            monitoring,
                            sweep,
                            docs,
                            drift,
                            company=company,
                            folders=folder_index,
                            retest=retest,
                            names=names_daily,
                            reembed=reembed,
                            timeline=timeline,
                            fact_sheets=fact_sheets,
                            asking=asking,
                            schedules=schedules,
                            agent_schedules=agent_schedules,
                            lessons=lesson_rounds,
                            publish_looks=publish_looks,
                            hosted=hosted if switches is not None else None,
                        ),
                        wiring,
                    ),
                )
            ),
        ),
        on_close=joined_close(
            wiring,
            _closer(
                switches,
                scout,
                summaries,
                monitoring,
                sweep,
                docs=docs,
                drift=drift,
                company=company,
                folders=folder_index,
                retest=retest,
                names=names_daily,
                reembed=reembed,
                timeline=timeline,
                fact_sheets=fact_sheets,
                asking=asking,
                schedules=schedules,
                agent_schedules=agent_schedules,
                lessons=lesson_rounds,
                publish_looks=publish_looks,
                hosted=hosted,
            ),
        ),
    )
    what = f"real numbers from {' and '.join(live)}, sample data elsewhere" if live else "sample data"
    if chat is not None:
        what += _chat_wording(routes, clock())
    if meaning is not None:
        what += "; documents searched by meaning and words"
    if switches is not None:
        what += "; switches remembered in the laptop database"
        what += "; sign-in is off" if ns.no_sign_in else "; sign in with Windows Hello"
    what += _jobs_wording(standby, summaries, ns.briefing_zone)
    print(f"dashboard: open http://localhost:{ns.port} ({what}; press Ctrl+C to stop)")
    (serve or _serve)(app, ALL_ADDRESSES if ns.listen_all else HOST, ns.port)
    return 0


def _jobs_wording(standby: Standby, summaries: LaptopSummaries | None, zone: str | None) -> str:
    """The start line's words for the timed jobs: held in standby (ADR-047), else the daily summaries."""
    if standby.on:
        return (
            "; IN STANDBY: no mailbox is read, nothing is sent and no timed job runs until the owner presses"
            " Go live on the page"
        )
    if summaries is None:
        return ""
    when = f" (in {zone}, set at start)" if zone else f" ({DEFAULT_ZONE} until changed)"
    return "; daily summaries and the briefing at the times saved in Customize, Settings" + when


def _chat_wording(routes: ModelRoutes, now: datetime) -> str:
    """The start line's words for the chat's host: its label and whether customer data may go to it."""
    host = routes.chat
    if host is None:  # pragma: no cover  # only called once the chat is built, which needs a host
        return ""
    # Only a fixed wording: nothing from the host row (it also names vault slots) goes into a printed line.
    if data_allowed(host, "customer_data", now=now):
        return "; chat connected to your private model host"
    return "; chat connected to a model host that gets no customer data"


def _asking(  # noqa: PLR0913  # the model, the database, the roles and what each run is given
    host: ModelHost | None,
    switches: LaptopSwitches | None,
    *,
    library: RoleLibrary,
    transport: httpx.AsyncBaseTransport | None,
    workspace_tools: WorkspaceTools | None = None,
    briefs: ProjectBriefs | None = None,
    approved_brief: Callable[[WorkspaceRow], Awaitable[ProjectBrief | None]] | None = None,
    clock: Callable[[], datetime],
    workspaces: Callable[[], Sequence[WorkspaceRow]] | None = None,
    phone: Phone | None = None,
    sheets: SheetDesk | None = None,
) -> LaptopAsk | None:
    """Giving agents tasks (F20 3b-2b, background tasks 12 Dec), if there is a database.

    Without a model a task is refused with "ask.no_model". ``phone`` tells the phone when a task ends.
    """
    if switches is None:
        return None
    model = None
    if host is not None:
        try:
            model = model_client(host, switches, timeout_s=ASK_TIMEOUT_S, transport=transport)
        except NetError:
            model = None  # the chat says why the address was refused
    reviewer = board_reviewer(
        switches, clock=clock, transport=transport, sheets=None if sheets is None else sheets.on
    )
    return LaptopAsk(
        switches,
        model,
        library,
        clock=clock,
        workspace_tools=workspace_tools,
        briefs=briefs,
        approved_brief=approved_brief,
        workspaces=workspaces,
        phone=phone,
        chains=switches,  # agent chains hand work on from one step's task to the next (ADR-049 slice b)
        # A finished chain run's result gets the Board reviewer's note, on the tenant's Claude key (slice d)
        reviewer=reviewer,
        agent_reviewer=reviewer,  # and a single agent's scheduled result (0079)
        sheets=sheets,
        product=partial(_product_name, switches),  # agents are told the tenant's own product name
    )


async def _product_name(switches: LaptopSwitches) -> str:
    """The tenant's product name from its settings (the Customize page), for the agents' prompts."""
    return (await (await switches.settings_control()).read()).settings.product_name


def _chains(
    switches: LaptopSwitches | None, asking: LaptopAsk | None, summaries: LaptopSummaries | None
) -> DashboardChains | None:
    """The Agents tab's chains (ADR-049 slice b), if there is a database; Run now needs the task worker.

    Their schedules (slice c) are shown and kept in the settings' time zone, the morning briefing's.
    """
    if switches is None or summaries is None:
        return None
    return DashboardChains(
        switches.chain_control,
        switches.agent_control,
        None if asking is None else asking.chains,
        zone=partial(_settings_zone, summaries),
        results=switches.chain_results,  # each chain's last Board review (slice d)
    )


async def _settings_zone(summaries: LaptopSummaries) -> zoneinfo.ZoneInfo:
    """The tenant's time zone now (the saved settings; the last one known if they cannot be read)."""
    return (await summaries.schedule()).zone


def _chain_schedules(
    switches: LaptopSwitches | None,
    asking: LaptopAsk | None,
    summaries: LaptopSummaries | None,
    *,
    directory: WorkspaceDirectory,
    clock: Clock,
) -> ChainSchedules | None:
    """Agent chains started on their own schedule (ADR-049 slice c): the database and the task worker."""
    if switches is None or summaries is None or asking is None or asking.chains is None:
        return None

    return ChainSchedules(
        chains=switches.agent_chains,
        starter=asking.chains,
        board=partial(_code_board, switches),
        directory=directory,
        clock=clock,
        zone=partial(_settings_zone, summaries),
    )


def _agent_schedules(
    switches: LaptopSwitches | None,
    asking: LaptopAsk | None,
    summaries: LaptopSummaries | None,
    *,
    directory: WorkspaceDirectory,
    clock: Clock,
) -> AgentScheduleJob | None:
    """Single agents started on their own schedule (0077): the database and the task worker."""
    if switches is None or summaries is None or asking is None:
        return None
    return AgentScheduleJob(
        schedules=switches.agent_schedules,
        starter=asking,
        board=partial(_code_board, switches),
        directory=directory,
        clock=clock,
        zone=partial(_settings_zone, summaries),
    )


async def _code_board(switches: LaptopSwitches) -> WorkBoard:
    """Where a refused scheduled start's note goes: written by code only, so no model."""
    return (await switches.runner(None)).work_board()


def _task_phone(
    env: Mapping[str, str],
    topic_env: str | None,
    transport: httpx.AsyncBaseTransport | None,
    may_send: Callable[[], bool],
) -> Phone | None:
    """A phone alert when an agent's task ends, through the uptime alerts' ntfy topic (if one is set)."""
    topic = ntfy_topic(env, topic_env) if topic_env else None
    return None if topic is None else ntfy_phone(topic, transport=transport, may_send=may_send)


def _classifier(
    host: ModelHost | None, switches: LaptopSwitches | None, transport: httpx.AsyncBaseTransport | None
) -> ModelClassifier | None:
    """Email triage's model (ADR-045 E3): the chat's host, asked only while data_allowed says yes (gated)."""
    if host is None:
        return None
    try:
        model = model_client(host, switches, timeout_s=TRIAGE_TIMEOUT_S, transport=transport)
    except NetError:
        return None  # the chat says why the address was refused; emails are sorted by rules alone
    return ModelClassifier(model, host.label, timeout_s=TRIAGE_TIMEOUT_S)


def _meaning(
    host: ModelHost | None, switches: LaptopSwitches | None, transport: httpx.AsyncBaseTransport | None
) -> Meaning | None:
    """Meaning search's model (F12 slice 3): the meaning job's host, if it can be reached.

    Behind our tunnel ``/v1/embeddings`` goes to the meaning model, with the host's own token and key.
    Every meaning is kept and searched with the model's name and size (ADR-046 slice 5), so a host
    whose size is not known yet (never tested) gives none: words only, said.
    """
    if host is None:
        print("dashboard: --meaning needs a model host (--model-url); documents are searched by words only.")
        return None
    model_of = meaning_model(host)
    if model_of is None:
        print("dashboard: the meaning host has not been tested yet, so documents are searched by words only.")
        say(get_logger("agentzaaheen.knowledge"), "meaning_no_size", host=host.host)
        return None
    try:
        model = model_client(host, switches, timeout_s=MEANING_TIMEOUT_S, transport=transport)
    except NetError:
        return None  # the chat says why the address was refused
    return Meaning(model, model_of)


async def _documents_open(gate: LiveGate) -> bool:
    """Whether the knowledge bank's documents may go to the meaning host right now (``data_allowed``)."""
    return await gate.host(EMBED_JOB, "documents") is not None


async def _shelves(switches: LaptopSwitches, directory: WorkspaceDirectory) -> list[Shelf]:
    """Every set of passages the re-reading job keeps at the active label: the Board's, each workspace's."""
    found: list[Shelf] = [await switches.company_knowledge()]
    found += [await switches.knowledge(workspace) for workspace in directory.all()]
    return found


def _github_keys(
    start: SecretStr | None,
    switches: LaptopSwitches | None,
    keyring: Keyring | None,
    *,
    off: frozenset[str],
) -> GitHubKeys:
    """Which GitHub key each read uses (G25): the vault's connections (with its key), then ``start``."""
    if "github" in off:
        return GitHubKeys()
    vault = (
        VaultGitHub(switches.database, laptop_db.LAPTOP_TENANT, keyring)
        if switches is not None and keyring is not None
        else None
    )
    return GitHubKeys(start, vault)


def _product_docs(  # noqa: PLR0913  # the list, where it is kept, the keys, the wiring, the outside world
    listed: Mapping[str, tuple[str, ...]],
    directory: WorkspaceDirectory,
    switches: LaptopSwitches | None,
    github: GitHubKeys,
    wiring: ConnectionsWiring | None,
    *,
    clock: Clock,
    transport: httpx.AsyncBaseTransport | None,
    meaning: Meaning | None,
    allowed: Callable[[], Awaitable[bool]],
    approved: Approved | None = None,
) -> KnowledgeSync | None:
    """The product documents' job, woken by every connection change; ``None`` (said) if it cannot run."""
    if not listed and approved is None:  # nothing to read, and no setup can be approved here
        return None
    if switches is None or not github.possible:
        if not listed:
            return None
        print(
            "dashboard: product documents are listed (--knowledge) but GitHub cannot be read on this run, "
            "so they were not loaded. Connect GitHub on Customize, Connectors (needs --switches and the "
            "vault key)."
        )
        return None
    docs = KnowledgeSync(
        listed, directory.all, switches.repos_in_use, switches.knowledge, keys=github, clock=clock,
        approved=approved, transport=transport, meaning=meaning, allowed=allowed,
    )  # fmt: skip
    if wiring is not None:
        wiring.on_change(docs.wake)
    return docs


def _scout(  # noqa: PLR0913  # the model, the database, GitHub, the roles, more facts, the outside world
    host: ModelHost | None,
    switches: LaptopSwitches | None,
    *,
    keys: GitHubKeys,
    library: RoleLibrary,
    profiles: LaptopProfiles,
    clock: Clock,
    transport: httpx.AsyncBaseTransport | None,
) -> LaptopScout | None:
    """The scout, if there is a database and a model (it needs both to save and to think)."""
    if switches is None or host is None:
        return None
    try:
        model = model_client(host, switches, timeout_s=SCOUT_TIMEOUT_S, transport=transport)
    except NetError:
        return None  # the chat says why the address was refused
    return LaptopScout(
        control=switches.scout_control,
        runner=lambda: switches.runner(model),
        repos=switches.repos_in_use,
        keys=keys,
        model=model,
        model_id=host.label,
        library=library,
        clock=clock,
        profiles=profiles,
        transport=transport,
    )


def _names_daily(
    check: NameCheck | None,
    switches: LaptopSwitches | None,
    wiring: ConnectionsWiring | None,
    transport: httpx.AsyncBaseTransport | None,
) -> NameRefresh | None:
    """The customer-name check's daily fill, reading each project's connected Paddle and Stripe (G24)."""
    if check is None or switches is None:
        return None
    if wiring is not None:
        feeds = connected_feeds(
            switches.database, laptop_db.LAPTOP_TENANT, wiring.found, wiring.open_key, transport
        )
        check.connect_feeds(feeds)
    return NameRefresh(check.refresh_all)


def _gate(switches: LaptopSwitches | None, directory: WorkspaceDirectory, clock: Clock) -> SessionGate | None:
    """The Windows Hello sign-in (with a database); a sign-in starting or ending starts every chat afresh."""
    if switches is None:
        return None
    return SessionGate(switches, clock, fresh_chats=lambda: switches.end_all_chats(directory.all()))


def _starter(  # noqa: PLR0913  # each job the dashboard starts
    summaries: LaptopSummaries | None,
    monitoring: LaptopMonitoring | None,
    sweep: ChatSweep | None = None,
    docs: KnowledgeSync | None = None,
    drift: McpDriftCheck | None = None,
    *,
    company: CompanySync | None = None,
    folders: FolderIndex | None = None,
    retest: ModelRetest | None = None,
    names: NameRefresh | None = None,
    reembed: Reembed | None = None,
    timeline: LaptopTimeline | None = None,
    fact_sheets: LaptopFactSheets | None = None,
    asking: LaptopAsk | None = None,
    schedules: ChainSchedules | None = None,
    agent_schedules: AgentScheduleJob | None = None,
    lessons: LessonRounds | None = None,
    publish_looks: PublishLooks | None = None,
    hosted: LaptopBackends | None = None,
) -> Callable[[], Awaitable[None]] | None:
    """What to start once the server is up: the morning job, Monitoring, clean-up, documents, checks.

    ``asking`` picks up the agents' tasks still queued when the dashboard last stopped; ``schedules``
    and ``agent_schedules`` (after it) start the chains and agents whose time has come.
    """
    every = (
        summaries, monitoring, sweep, docs, drift, company, folders, retest, names, reembed, timeline,
        fact_sheets, asking, schedules, agent_schedules, lessons, publish_looks, hosted,
    )  # fmt: skip
    jobs = [job for job in every if job is not None]
    if not jobs:
        return None

    async def start() -> None:
        for job in jobs:
            await job.start()

    return start


def _closer(  # noqa: PLR0913  # the database, the scout, then each job
    switches: LaptopSwitches | None,
    scout: LaptopScout | None,
    summaries: LaptopSummaries | None = None,
    monitoring: LaptopMonitoring | None = None,
    sweep: ChatSweep | None = None,
    *,
    docs: KnowledgeSync | None = None,
    drift: McpDriftCheck | None = None,
    company: CompanySync | None = None,
    folders: FolderIndex | None = None,
    retest: ModelRetest | None = None,
    names: NameRefresh | None = None,
    reembed: Reembed | None = None,
    timeline: LaptopTimeline | None = None,
    fact_sheets: LaptopFactSheets | None = None,
    asking: LaptopAsk | None = None,
    schedules: ChainSchedules | None = None,
    agent_schedules: AgentScheduleJob | None = None,
    lessons: LessonRounds | None = None,
    publish_looks: PublishLooks | None = None,
    hosted: LaptopBackends | None = None,
) -> Callable[[], Awaitable[None]] | None:
    """What to close when the server stops: the agents' tasks, the jobs, the scout, then the database."""
    if switches is None:
        return None

    async def close() -> None:
        # The schedules (they queue tasks), the agents' tasks, ... the scout last; then the database.
        jobs = (
            hosted, publish_looks, lessons, schedules, agent_schedules, asking, fact_sheets, timeline,
            reembed, names, retest, folders, company, drift, docs, sweep, monitoring, summaries, scout,
        )  # fmt: skip
        for job in jobs:
            if job is not None:
                await job.close()
        await switches.close()

    return close


def _monitoring(  # noqa: PLR0913  # the database, the workspaces, the reads and their lists, the clock
    switches: LaptopSwitches | None,
    *,
    directory: WorkspaceDirectory,
    watchers: Sequence[UptimeLive],
    uptime: UptimeRules,
    checks: Mapping[str, tuple[str, ...]],
    reader: Callable[[], HealthchecksReader | None],
    dates: Callable[[], Sequence[DatesWatch]],
    clock: Clock,
    targets: TargetStandings | None = None,
    backends: Backends | None = None,
) -> LaptopMonitoring | None:
    """The Monitoring agents' 5-minute rounds, if there is a database (with or without an uptime list)."""
    if switches is None:
        return None
    return LaptopMonitoring(
        runner=lambda: switches.runner(None),  # code only: no model
        agents=switches.agents_doing,
        directory=directory,
        latest=lambda: watchers[0].latest if watchers else {},
        listed=frozenset(uptime),
        clock=clock,
        heartbeats=reader() if checks else None,
        checks=checks,
        dates=dates(),
        targets=targets,
        backends=backends,
        uptime=bool(watchers),
    )


def _dates_watches(
    uptime: UptimeRules,
    domains: Mapping[str, tuple[str, ...]],
    *,
    off: frozenset[str],
    clock: Clock,
    transport: httpx.AsyncBaseTransport | None,
) -> list[DatesWatch]:
    """Certificate dates of every uptime host, domain dates of the listed domains (unless switched off)."""
    if "expiry" in off:
        print("dashboard: certificate and domain dates are switched off on the Customize page.")
        return []
    hosts = cert_hosts(uptime)
    watches = []
    certs = cert_reader(hosts, clock=clock)
    if certs is not None:
        watches.append(DatesWatch(certs, hosts))
    named = domain_reader(domains, clock=clock, transport=transport)
    if named is not None:
        watches.append(DatesWatch(named, domains))
    certified = sum(len(names) for names in hosts.values())
    named_count = sum(len(names) for names in domains.values())
    if not watches:
        return watches
    print(
        f"dashboard: Monitoring checks {certified} certificates every 6 hours, {named_count} domains daily."
    )
    return watches


def _summaries(  # noqa: PLR0913  # the options, the database, the facts' sources, the outside world
    ns: argparse.Namespace,
    env: Mapping[str, str],
    switches: LaptopSwitches | None,
    *,
    portfolio: Portfolio,
    directory: WorkspaceDirectory,
    alerts: AlertLog,
    watched: frozenset[str],
    key_dates: Sequence[KeyDate] = (),
    clock: Clock,
    transport: httpx.AsyncBaseTransport | None,
    inbox: Inbox | None = None,
    email_report: EmailMorning | None = None,
    backends: Callable[[datetime], Sequence[str]] | None = None,
    switched_off: Lines | None = None,
) -> LaptopSummaries | None:
    """The daily summaries and the morning briefing, if there is a database to keep them in."""
    if switches is None:
        return None
    topic = ntfy_topic(env, ns.ntfy_topic_env) if ns.ntfy_topic_env else None
    if topic is None:
        print("dashboard: no ntfy topic, so the morning briefing is kept on the dashboard only.")

    async def scout_of(workspace: WorkspaceRow) -> ScoutRun | None:
        return await (await switches.scout_control()).latest(workspace)

    return LaptopSummaries(
        control=switches.summary_control,
        portfolio=portfolio,
        directory=directory,
        clock=clock,
        zone=zoneinfo.ZoneInfo(ns.briefing_zone or DEFAULT_ZONE),
        schedule=schedule_source(switches, ns.briefing_zone),  # the saved settings (white label A3)
        agents=switches.view,
        runs=switches.runs_report,
        stops=switches.stop_switches,
        scout=scout_of,
        claude=switches.claude_lines,
        key_dates=key_dates,
        alerts=alerts,
        watched=watched,
        topic=topic,
        ping=_briefing_ping(env, ns.briefing_ping_env, topic),
        transport=transport,
        board=True,  # Mondays: the board's week and the Secretary's minutes (F14 slice 3)
        inbox=inbox,  # a connected mailbox's emails by class (ADR-045 E3)
        email_report=email_report,  # each morning's email report on the workspace's board (8 Dec 2026)
        board_digest=LaptopBoardApprovals(switches, clock=clock).digest,  # what the Board decided (ADR-051)
        switched_off=switched_off,
        backends=backends,  # hosted backends that paused, broke or came back since yesterday
    )


def _timeline(  # noqa: PLR0913  # the database, the summaries' zone, what it watches, the clock
    switches: LaptopSwitches | None,
    summaries: LaptopSummaries | None,
    *,
    portfolio: Portfolio,
    directory: WorkspaceDirectory,
    alerts: AlertLog,
    clock: Clock,
) -> LaptopTimeline | None:
    """Each workspace's timeline, if there is a database to keep it in (the summaries' time zone)."""
    if switches is None or summaries is None:
        return None
    opened: list[TimelineControl] = []

    async def control() -> TimelineControl:
        if not opened:
            opened.append(TimelineControl(await switches.database(), laptop_db.LAPTOP_TENANT))
        return opened[0]

    async def zone() -> zoneinfo.ZoneInfo:
        return (await summaries.schedule()).zone

    return LaptopTimeline(
        control=control, portfolio=portfolio, directory=directory, clock=clock, zone=zone, alerts=alerts
    )


def _fact_sheets(  # noqa: PLR0913  # the database, the owner's day, and where the facts come from
    switches: LaptopSwitches | None,
    summaries: LaptopSummaries | None,
    *,
    registry: Registry,
    portfolio: Portfolio,
    directory: WorkspaceDirectory,
    off: frozenset[str],
    code: ProjectCode,
    clock: Clock,
    documents: Approved,
    shared: SharedOf,
) -> LaptopFactSheets | None:
    """Every project's fact sheet, if there is a database to keep them in (the summaries' schedule)."""
    if switches is None or summaries is None:
        return None

    async def control() -> FactSheetControl:
        return FactSheetControl(await switches.database(), laptop_db.LAPTOP_TENANT)

    async def proposed(workspace_id: UUID) -> int:
        return await (await control()).proposals_waiting(workspace_id)

    async def drafted(workspace_id: UUID) -> int:
        return await (await control()).email_drafts_waiting(workspace_id)

    async def starts(workspace: WorkspaceRow) -> list[Start]:
        return await (await control()).starts(workspace)

    async def archived() -> list[WorkspaceRow]:
        return await (await control()).archived()

    return LaptopFactSheets(
        control=control,
        archived=archived,
        directory=directory,
        clock=clock,
        schedule=summaries.schedule,
        sources=SheetSources(
            portfolio=portfolio,
            services=services_of(registry, PLUGINS_ROOT, off=off),
            links=connection_links(switches.database, laptop_db.LAPTOP_TENANT),
            code=code,
            earlier=_summary_history(switches),
            names=switches.name_source,
            documents=documents,
            starts=starts,
            shared=shared,
            waiting={
                "proposals of agents wait for a person's approval": proposed,
                "email drafts of agents wait for a person": drafted,
            },
        ),
    )


def _briefing_ping(env: Mapping[str, str], ping_env: str | None, topic: SecretStr | None) -> SecretStr | None:
    """The briefing's Healthchecks ping address, if set and usable (said on the console, never shown)."""
    if not ping_env:
        return None
    raw = env.get(ping_env, "").strip()
    if not raw:
        print(f"dashboard: {ping_env} is not set, so Healthchecks will not hear about the briefing.")
        return None
    try:
        check_ping_url(SecretStr(raw), NetPolicy(allowed_hosts=frozenset({HEALTHCHECKS_PING_HOST})))
    except NetError:
        print(f"dashboard: {ping_env} is not a Healthchecks ping address (https://hc-ping.com/<uuid>).")
        return None
    if topic is None:
        print("dashboard: the briefing is not sent to the phone, so Healthchecks will alert every morning.")
    return SecretStr(raw)


def _summary_history(switches: LaptopSwitches) -> History:
    """A workspace's daily summaries for an agent's ``since`` (quality #5): newest first, at most so many."""

    async def recent(workspace: WorkspaceRow, until: date, days: int) -> list[SummaryRow]:
        return await (await switches.summary_control()).recent(workspace, until=until, days=days)

    return recent


def read_at_start(wired: Mapping[str, tuple[str, tuple[str, ...]]], repos: Repos, *, github: bool) -> AtStart:
    """Which connectors a workspace is read with from this start's flags and lists, without a connection.

    Supabase and uptime for the projects on their lists; with a GitHub key given at start (``github``), every
    project with a repository, also one added since.
    """

    async def of(workspace: WorkspaceRow) -> frozenset[str]:
        lists = {c for c, (_, projects) in wired.items() if c != "github" and workspace.slug in projects}
        return frozenset(lists | ({"github"} if github and workspace.slug in await repos() else set()))

    return of


def _repos_of(switches: LaptopSwitches | None, repos: Mapping[str, str]) -> Repos:
    """Where each workspace's repository is read from: the laptop database, or ``repos`` without it."""
    if switches is not None:
        return switches.repos_in_use

    async def fixed() -> Mapping[str, str]:
        return repos

    return fixed


CHAT_TEST_ACTION = "AGENTZAAHEEN_CHAT_TEST_ACTION"  # "1": the chat may ask to write a test note (ADR-SEC-019)


def chat_kinds(env: Mapping[str, str]) -> tuple[ActionKind, ...]:
    """What the chat may ask to do: only the harmless test note, and only when the operator set the flag."""
    return (TEST_NOTE,) if env.get(CHAT_TEST_ACTION) == "1" else ()


def sample_workspaces(portfolio: Portfolio) -> tuple[WorkspaceRow, ...]:
    """The workspaces of a dashboard with no database: the sample's projects, then Agent Zaaheen itself."""
    made = tuple(
        WorkspaceRow(workspace_id=laptop_db.workspace_id(p.id), slug=p.id, name=p.name)
        for p in portfolio.projects()
    )
    return (*made, laptop_db.INSTALL_WORKSPACE)


def _chat(  # noqa: PLR0913  # the model, GitHub, what exists, what is on, and the outside world
    host: ModelHost,
    build_logs: BuildLogs,
    *,
    registry: Registry,
    switches: LaptopSwitches | None,
    workspaces: WorkspaceDirectory,
    clock: Clock,
    transport: httpx.AsyncBaseTransport | None,
    fixes: Mapping[str, Project],
    logs: LogFolder | None,
    slo: SloBook | None = None,
    repos: Mapping[str, str] | None = None,
    actions: Sequence[Tool] = (),
) -> ChatBackend | None:
    """The chat, with tools for what is on (with switches, it asks them before every question).

    ``actions`` are the tools that act (ADR-SEC-019): the chat only asks the person for them, so they
    are offered only with switches (the laptop database keeps the asks' audit and the grants).
    """
    repos = dashboard_sources.GITHUB_REPOS if repos is None else repos

    def connect() -> ModelClient:
        return model_client(host, switches, timeout_s=CHAT_TIMEOUT_S, transport=transport)

    if switches is None:
        tools, skills = tools_for(
            registry,
            PLUGINS_ROOT,
            build_logs,
            repos,
            clock,
            fixes=fixes,
            logs=logs,
            slo=slo,
        )
        return model_chat(connect, host.label, tools, skills)

    def build(standing: Standing) -> tuple[list[Tool], str]:
        tools, skills = tools_for(
            registry,
            PLUGINS_ROOT,
            build_logs,
            repos,
            clock,
            standing=standing,
            fixes=fixes,
            logs=logs,
            slo=slo,
        )
        return [*tools, *actions], skills

    # Board inspection needs the audit log (the laptop database), so it exists only with switches.
    return model_chat(
        connect,
        host.label,
        switched=Switched(build=build, standing=switches.standing, plugin_skills=switches.plugin_skills),
        inspect=switches.recorder(workspaces),
        # A project's lessons for email replies, when its chat may write one (ADR-050 slice 2).
        advice=ChatAdvice(switches.database, laptop_db.LAPTOP_TENANT, workspaces.find).section,
    )


class OurSearch:
    """``web.search`` through the search job's host (our own SearXNG), with its Access token (F15 3).

    ``gate`` is asked before each search: the words go only while that host may have them (ADR-046).
    """

    def __init__(
        self,
        host: ModelHost,
        transport: httpx.AsyncBaseTransport | None,
        *,
        gate: Callable[[], Awaitable[bool]] | None = None,
    ) -> None:
        self._host = host
        self._transport = transport
        self._gate = gate
        self._switches: LaptopSwitches | None = None

    def connect(self, switches: LaptopSwitches) -> None:
        """Use these switches' sealed Access token (set once the database is connected)."""
        self._switches = switches

    async def search(self, words: str) -> list[SearchResult]:
        """Up to 8 results for ``words``; refused until the switches are connected."""
        if self._switches is None:
            raise NetError(NetErrorCode.AUTH, "our search needs the laptop's server token")
        if self._gate is not None and not await self._gate():
            raise NetError(NetErrorCode.BLOCKED, "our search's host may not have the words right now")
        hosts, access, _ = model_reach(self._host, self._switches)  # the Access token only, never the key
        async with ModelClient(
            self._host.base_url,
            model=self._host.upstream_model,
            allowed_hosts=hosts,
            access=access,
            transport=self._transport,
        ) as client:
            return await client.search(words)


def agent_tools(*, search: bool) -> dict[str, ToolSpec]:
    """Every tool an agent run may name here; each agent gets only those its frozen job card names (F15)."""
    return {
        **MONITORING_TOOLS,
        **web_tools(search=search),
        **CONNECTOR_TOOLS,
        **REVENUE_TOOLS,
        **FINDINGS_TOOLS,
        **EMAIL_TOOLS,
    }


def _held_by(portfolio: Portfolio) -> HeldOf:
    """The health reads of services connected on the Customize page (none without the live board)."""
    return portfolio.held if isinstance(portfolio, LivePortfolio) else lambda _project, _connector: None


def _workspace_tools(*sources: WorkspaceTools) -> WorkspaceTools:
    """Every source's tools for one workspace, together (connector reads, Our server folders).

    A source that fails is left out on its own: it never hides the others' tools (``unsure`` says one did).
    """
    log = get_logger("agentzaaheen.dashboard")

    async def tools_for(workspace_id: UUID) -> RunTools:
        specs: dict[str, ToolSpec] = {}
        runs: dict[str, McpToolRun] = {}
        owners: dict[str, TargetOwner] = {}
        args: dict[str, ArgsCheck] = {}
        drafters: dict[str, Drafter] = {}
        stands: dict[str, SourceState] = {}
        linked: dict[str, bool | None] = {}
        unsure = False
        for source in sources:
            try:
                found = await source(workspace_id)
            except Exception as exc:  # noqa: BLE001  # one source failing must not take the others away
                say(log, "workspace_tools_source_failed", workspace=str(workspace_id),
                    code=f"dashboard.workspace_tools.{type(exc).__name__.lower()}"[:60])  # fmt: skip
                unsure = True
                continue
            unsure = unsure or found.unsure
            stands |= found.stands  # how the sources behind the tools stand in this workspace
            # Which outside services are connected here: "could not be checked" never replaces what is known.
            linked |= {n: on for n, on in found.linked.items() if on is not None or n not in linked}
            specs |= found.specs
            runs |= found.runs
            owners |= found.owners  # e.g. which emails a draft may answer (ADR-045 E4)
            args |= found.args
            drafters |= found.drafters
        return RunTools(
            specs,
            runs,
            owners=owners,
            args=args,
            drafters=drafters,
            stands=stands,
            linked=linked,
            unsure=unsure,
        )

    return tools_for


def _name_printer(path: Path) -> NamePrinter | None:
    """The customer-name fingerprint key, if there is one (saying how agents' findings are checked)."""
    if not path.is_file():
        print("dashboard: no customer-name key, so agents' findings are checked for secrets and customer")
        print("dashboard: details but not for our customers' names, and every email draft is held. Turn it")
        print("dashboard: on under Customize, Settings, Customer names (no restart needed).")
        return None
    try:
        printer = NamePrinter(load_master_key(path))
    except VaultError as exc:
        print(f"dashboard: the customer-name key at {path} could not be used ({exc.code}).")
        return None
    print("dashboard: agents' findings are also checked for our customers' names.")
    return printer


def _library(folder: Path) -> RoleLibrary:
    """The role library, saying how many roles it holds and which were refused, and why."""
    library = load_roles(folder)
    print(f"dashboard: {len(library.packs)} roles in the library ({folder.name}).")
    for problem in library.problems:
        print(f"dashboard: role {problem.id or folder.name} not used: {problem.message}.")
    return library


def _live_first(
    first: Callable[[], Awaitable[None]] | None, then: Callable[[], Awaitable[None]] | None
) -> Callable[[], Awaitable[None]] | None:
    """The live copy's start: ``first`` (the bundle's tunnel hand-over), then the jobs (ADR-047)."""
    if first is None:
        return then

    async def start() -> None:
        await first()
        if then is not None:
            await then()

    return start


def _site_first(
    site: LaptopSiteAddress | None, then: Callable[[], Awaitable[None]] | None
) -> Callable[[], Awaitable[None]] | None:
    """The app's start: the saved site address answered first (ADR-042 §8), then ``then``.

    If the database cannot be read then, the dashboard answers at localhost only until the owner saves the
    address again or the dashboard restarts: closed, never open.
    """
    if site is None:
        return then

    async def start() -> None:
        try:
            await site.load()
        except StoreError as exc:
            say(get_logger("agentzaaheen.settings"), "site_address_unreadable", code=exc.code.value)
        if then is not None:
            await then()

    return start


def _serve(app: FastAPI, host: str, port: int) -> None:  # pragma: no cover - starts a real server
    # No proxy headers: X-Forwarded-* never changes the scheme or the caller's address. The owner's saved site
    # address says what came through their proxy (ADR-042 §8, core.api.sites).
    uvicorn.run(app, host=host, port=port, log_level="warning", server_header=False, proxy_headers=False)


if __name__ == "__main__":
    sys.exit(main())
