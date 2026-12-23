"""The dashboard's web server: a read-only JSON API plus the built web UI.

Only GET routes exist, plus a few POSTs: the chat (F05, ADR-024), which reads
the cards and asks a model and changes nothing, and the Customize page's
switches (ADR-030), which can only switch an item off, ask for it to be
switched on, withdraw that request, set up the Chairman's passkey (with the
start-up code, or the first one from this laptop's own page, ADR-SEC-015), and
approve (with a Windows Hello signature for that one request, ADR-SEC-007)
or refuse a request. Every POST answers only same-origin
JSON requests that carry the ``X-AgentZaaheen-Request`` header, so another web page
cannot use it. Every response carries a strict Content-Security-Policy
(SECURITY: no inline script, no remote images), and only the expected host
names are answered (``localhost``, and the owner's https site address while
one is set and sign-in is on: :class:`~agentzaaheen.core.api.sites.SiteDoor`,
ADR-042 §8), which stops a hostile web page reaching this server through DNS
rebinding while it runs on the laptop. Each API request is one
server span named by its route template (never the filled-in path), and the
answer carries its ``traceparent``, so any error shown leads to its trace
(ADR-032). A ``traceparent`` sent to us is ignored: every request starts its
own trace.

With a sign-in gate (ADR-SEC-010, the laptop dashboard) every ``/api`` route
also needs a live session, except the few that get one (``api.session``).

Each project is a workspace (ADR-039) with its own address,
``/api/workspaces/{slug}``. The workspace is chosen there, once, by the door
(:class:`WorkspaceDirectory`), from the server's own list; no request body
names one. The workspace's chat sees only that workspace's facts and tools.
``/api/chat`` is the Board's chat: every workspace's summary line, and no
tool that reads one workspace's data. Both chats also get a small block of
counts (``home_facts``): yesterday's summary, today's changes, what waits for
the person and, on the Board, revenue; never an email's words.

The chat may also answer with Claude or GPT on the owner's own key (V1-REVIEW item 7,
ADR-048 step 1: ``cloud``). Such a model is offered in the menu once its key is saved
in the vault and the owner (or an admin) has accepted, once, a plain notice that the
questions and project facts go to Anthropic or OpenAI. Every reply is then cleared by
the model gate (secrets, customer data, the monthly cap) before it is sent; our Our
server folders' passages never go with it. A question that holds an API key is
refused before any model, log line or record sees it (``chat.key_in_question``).

The chat asks before it acts (ADR-SEC-019, ADR-048 step 2): a tool that acts is never run by
the model's word. The answer carries a card for each action it wanted (``asks``), answered only
by the signed-in person's own click (``api.chat_allow``); a standing "Always allow" for exactly
that person, chat, kind and target runs it at once (``done``).

Asked with ``Accept: text/event-stream``, the same two chat routes answer as a stream
(``api.chat_stream``): the answer's words as the model writes them, a heartbeat while it
thinks, and at the end the same answer the plain route returns, after the same checks.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address, ip_address
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit
from uuid import UUID, uuid5

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from agentzaaheen.core.api.adding import WorkspaceAdding, adding_routes
from agentzaaheen.core.api.agent_ask import AgentAsk, ask_routes
from agentzaaheen.core.api.agent_chains import AgentChainsApi, chain_routes
from agentzaaheen.core.api.agent_schedules import AgentSchedulesApi, agent_schedule_routes
from agentzaaheen.core.api.agents import AgentSwitches, agent_routes
from agentzaaheen.core.api.alert_keys import AlertKeysApi, alert_key_routes
from agentzaaheen.core.api.board import WorkspaceBoard, board_routes
from agentzaaheen.core.api.board_approvals import BoardApprovalsApi, board_approval_routes
from agentzaaheen.core.api.chain_results import ChainResultsApi, chain_result_routes
from agentzaaheen.core.api.chat_allow import ChatAllowApi, chat_allow_routes, open_card
from agentzaaheen.core.api.chat_stream import (
    STREAM_HEADERS,
    STREAM_TYPE,
    AnswerStream,
    events,
    unexpected,
    wants_stream,
)
from agentzaaheen.core.api.chat_threads import ChatThreads, chat_thread_routes
from agentzaaheen.core.api.claude_key import ClaudeKeys, claude_key_routes, openai_key_routes
from agentzaaheen.core.api.connections import ConnectionsDesk, connection_routes
from agentzaaheen.core.api.custom_mcp import CustomMcp, custom_mcp_routes
from agentzaaheen.core.api.custom_plugins import CustomPlugins, custom_plugin_routes
from agentzaaheen.core.api.email_drafts import DraftGrants, EmailDraftPages, email_draft_routes
from agentzaaheen.core.api.email_needs_you import EmailNeedsYou, email_needs_you_routes
from agentzaaheen.core.api.email_retriage import EmailRetriageApi, email_retriage_routes
from agentzaaheen.core.api.email_sends import EmailSendPages, email_send_routes
from agentzaaheen.core.api.email_settings import EmailSettingsApi, email_settings_routes
from agentzaaheen.core.api.email_shared import SharedMailboxesApi, email_shared_routes
from agentzaaheen.core.api.emails_waiting import EmailsWaiting, emails_waiting_routes
from agentzaaheen.core.api.facts import portfolio_facts, project_facts, uses_sample
from agentzaaheen.core.api.folders import LaptopFolders, folder_routes
from agentzaaheen.core.api.home_facts import Agents, HomeFacts, Project
from agentzaaheen.core.api.knowledge import (
    COMPANY_DOCUMENTS,
    CompanySearch,
    Documents,
    FolderSearch,
    KnowledgeSearch,
    no_documents_needed,
)
from agentzaaheen.core.api.lessons import LessonsApi, lesson_routes
from agentzaaheen.core.api.logs import LogReader, log_routes
from agentzaaheen.core.api.members import MembersApi, member_routes
from agentzaaheen.core.api.model_hosts import ModelHostsApi, Rereading, model_host_routes
from agentzaaheen.core.api.model_key import ModelKeys, model_key_routes
from agentzaaheen.core.api.name_check import NameCheckApi, name_check_routes
from agentzaaheen.core.api.passkeys import YourPasskeys, passkey_routes
from agentzaaheen.core.api.principal import Owner, current, owner_dependency
from agentzaaheen.core.api.profile import WorkspaceProfiles, profile_routes
from agentzaaheen.core.api.project_setup import ProjectSetupApi, setup_routes
from agentzaaheen.core.api.proposals import WorkspaceProposals, proposal_routes
from agentzaaheen.core.api.publishing import PublishingDesk, publishing_routes
from agentzaaheen.core.api.registry import (
    EnrolAnswer,
    EnrolCode,
    FirstRunAnswer,
    ItemRef,
    PasskeyOptions,
    PasskeyStatus,
    RegistryPage,
    SignedAnswer,
)
from agentzaaheen.core.api.removal import WorkspaceRemoval, removal_routes
from agentzaaheen.core.api.scout import WorkspaceScout, scout_routes
from agentzaaheen.core.api.server_token import ServerTokens, server_token_routes
from agentzaaheen.core.api.service_keys import ServiceKeysApi, service_key_routes
from agentzaaheen.core.api.session import SessionGate, session_routes
from agentzaaheen.core.api.settings import SiteAddressApi, TenantSettingsApi, settings_routes
from agentzaaheen.core.api.sites import SiteDoor, origin_here, proxied, remote_here, site_here
from agentzaaheen.core.api.standby import StandbyApi, standby_routes
from agentzaaheen.core.api.summaries import WorkspaceSummaries, summary_routes
from agentzaaheen.core.api.timeline import WorkspaceTimeline, timeline_routes
from agentzaaheen.core.api.views import (
    ChatAnswer,
    ChatAskOut,
    ChatDoneOut,
    ChatOpenOut,
    ChatQuestion,
    ChatStopped,
    Health,
    ModelChoice,
    ModelList,
    ProjectDetail,
    ProjectSummary,
)
from agentzaaheen.core.api.workspaces import SCOPE_KEY, InWorkspace, WorkspaceDirectory, visible
from agentzaaheen.core.auth import PasskeyError, Site, Sites, is_local
from agentzaaheen.core.llm_gateway import ChatReply, Exchange, key_in_text
from agentzaaheen.core.policy import Verdict
from agentzaaheen.core.registry import Kind
from agentzaaheen.core.sdk import (
    SourceError,
    elapsed_ms,
    failed,
    get_logger,
    pieces_to,
    say,
    span,
    traceparent,
)
from agentzaaheen.core.store import StoreError, WorkspaceRow

LOCAL_HOSTS: tuple[str, ...] = ("127.0.0.1", "localhost")
LOCAL_ORIGIN = "http://localhost"  # this computer's own page, when no port is named
_SAMPLE_NS = UUID("6ba7b811-9dad-11d1-80b4-00c04fd430c8")  # ids for sample workspaces (no database)

CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self'",
        "font-src 'self'",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'none'",
    )
)

SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
}


class Portfolio(Protocol):
    """Where the dashboard's numbers come from (sample data now, stored snapshots later)."""

    def projects(self) -> tuple[ProjectSummary, ...]:
        """The projects, in display order."""
        ...

    def project(self, project_id: str) -> ProjectDetail | None:
        """One project's cards, or ``None`` if unknown."""
        ...

    def models(self) -> ModelList:
        """The chat's model menu."""
        ...


class ChatRecords(Protocol):
    """Where every chat is kept (``policy.ChatControl`` in real use, F19)."""

    async def keep(
        self, workspace: WorkspaceRow | None, question: str, answer: str, *, model_id: str, from_sample: bool
    ) -> object:
        """Keep one question and its answer; ``workspace`` is ``None`` for the Board's chat."""
        ...


class ChatConversations(ChatRecords, ChatThreads, Protocol):
    """Keeping every turn, reading back the conversation going on, and New chat (F19 slices 1 and 3)."""


NO_DOCUMENTS = Documents()
# More documents found only once a question's turn has come (folder passages, F18 slice 3a): what they
# record as leaving the laptop is then sure to leave. Given the room (characters) our documents left.
MoreDocuments = Callable[[int], Awaitable[Documents]]
# The documents found for a question, searched when called (a streamed answer searches them once its
# stream is open, so the page hears a heartbeat meanwhile).
FindDocuments = Callable[[], Awaitable[Documents]]


class ChatBackend(Protocol):
    """The one model the chat is connected to (``llm_gateway.FactChat`` in real use)."""

    @property
    def model_id(self) -> str:
        """Which entry of the model menu this is."""
        ...

    async def ask(
        self,
        question: str,
        facts: str,
        workspace: str | None = None,
        history: Sequence[Exchange] = (),
        *,
        documents: str = "",
    ) -> ChatReply:
        """The answer to ``question``, from ``facts``, read-only tools and the conversation so far.

        ``workspace`` is the one workspace asked in (its slug), or ``None`` for the Board.
        ``documents`` are the passages found for this question (``knowledge.documents_text``).
        """
        ...


@dataclass(frozen=True)
class CloudState:
    """Where one cloud model of the chat stands: whose it is, its key saved, its notice accepted."""

    provider: str  # "anthropic" or "openai"
    key_saved: bool
    accepted: bool


class CloudChats(Protocol):
    """The chat's cloud models on the owner's own key (V1-REVIEW item 7; ``LaptopCloudChats`` in real use)."""

    def offers(self) -> frozenset[str]:
        """The menu ids that can be set up here (``cloud-claude``, ``cloud-gpt``)."""
        ...

    async def state(self, model_id: str) -> CloudState:
        """Whether that model's key is saved and its notice accepted (read now; may raise ``StoreError``)."""
        ...

    def backend(self, model_id: str) -> ChatBackend:
        """The chat on that model, every reply cleared by the model gate."""
        ...

    async def accept(self, model_id: str) -> bool:
        """Record that the person acting read the notice and said yes; ``False`` if their role may not."""
        ...


class RegistrySwitches(Protocol):
    """The Customize page's switches (``api.registry.DashboardSwitches`` in real use)."""

    async def page(self) -> RegistryPage:
        """The page as stored now."""
        ...

    async def switch_off(self, kind: Kind, item_id: str) -> Verdict:
        """Switch one item off."""
        ...

    async def request_on(self, kind: Kind, item_id: str) -> Verdict:
        """Ask for one item to be switched on."""
        ...

    async def withdraw(self, request_id: UUID) -> Verdict:
        """Withdraw a waiting request."""
        ...

    async def passkey(self) -> PasskeyStatus:
        """Whether the passkey exists and may be set up now."""
        ...

    async def enrol_options(self, code: str) -> dict[str, Any]:
        """Options to make the passkey."""
        ...

    async def enrol(self, code: str, credential: dict[str, Any]) -> UUID:
        """Keep the new passkey; whose it is (a session starts for them)."""
        ...

    async def first_run_options(self) -> dict[str, Any]:
        """Options to make the first passkey with no code (only while none exists)."""
        ...

    async def first_run(self, credential: dict[str, Any]) -> UUID:
        """Keep the first passkey made with no code; whose it is (the owner it made)."""
        ...

    async def approve_options(self, request_id: UUID) -> dict[str, Any]:
        """Options to sign for one request."""
        ...

    async def approve(self, request_id: UUID, credential: dict[str, Any]) -> Verdict:
        """Approve with a signed answer."""
        ...

    async def refuse(self, request_id: UUID) -> Verdict:
        """Refuse a waiting request."""
        ...


REQUEST_HEADER = "X-AgentZaaheen-Request"
MAX_WAITING = 3  # questions that may wait behind the one being answered; a 4th is told the chat is busy


class _Queue:
    """How many questions wait behind the one being answered."""

    waiting = 0


_SERVER_ERROR = 500


def _connected(
    models: ModelList, chat: ChatBackend | None, clouds: dict[str, CloudState | None] | None = None
) -> ModelList:
    """The menu with exactly the connected models marked available, and what each cloud one still needs.

    ``clouds`` is where each cloud model that can be set up stands (``None``: it could not be read now,
    so it is not available and nothing is offered for it).
    """
    found = clouds or {}

    def marked(m: ModelChoice) -> ModelChoice:
        if m.id not in found:
            return m.model_copy(update={"available": chat is not None and m.id == chat.model_id})
        state = found[m.id]
        if state is None:
            return m.model_copy(update={"available": False})
        return m.model_copy(
            update={
                "available": state.key_saved and state.accepted,
                "provider": state.provider,
                "needs_key": not state.key_saved,
                "needs_notice": not state.accepted,
            }
        )

    return ModelList(models=tuple(marked(m) for m in models.models))


def _refuse_foreign(request: Request) -> None:
    """Only our own page may ask: same origin, JSON, and our custom header (which forces a CORS preflight).

    At the site address the ``Origin`` header must be there and be the site address exactly (ADR-042 §8).
    """
    if request.headers.get(REQUEST_HEADER) != "1":
        raise HTTPException(status_code=403, detail="chat.forbidden")
    origin = request.headers.get("origin")
    if origin is None and remote_here(request):
        raise HTTPException(status_code=403, detail="chat.forbidden")
    if origin is not None and origin != origin_here(request):
        raise HTTPException(status_code=403, detail="chat.forbidden")
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(status_code=415, detail="chat.json_only")


def _is_this_computer(client: str, local_peers: frozenset[IPv4Address | IPv6Address]) -> bool:
    """Whether the caller's address is this computer: loopback, or one of the exact ``local_peers``."""
    try:
        caller = ip_address(client)
    except ValueError:
        return False
    return caller.is_loopback or caller in local_peers


def _local_page_only(
    local_peers: frozenset[IPv4Address | IPv6Address] = frozenset(),
) -> Callable[[Request], None]:
    """Only this computer's own page at ``http://localhost``: from this computer, with the browser's Origin.

    For the first passkey with no code (ADR-SEC-015), on top of :func:`_refuse_foreign`: the Origin
    header must be there (a browser always sends it on a POST) and name localhost, and the caller must be
    this computer. On the laptop the dashboard listens on 127.0.0.1 only, so this computer is loopback.
    Never at the site address, and never a request a reverse proxy or tunnel passed on (its headers show
    it): through one, every request seems to come from this computer (ADR-042 §8). Nor over HTTP/1.0:
    no browser speaks it to localhost, while nginx's ``proxy_pass`` does by default, even with no
    forwarding header set (the dashboard also warns at start until the first passkey exists).

    ``local_peers`` (the self-host bundle, ADR-044): inside a container the browser on the host does not
    arrive from 127.0.0.1 but from the container network's gateway, the host's own end of the port
    published on 127.0.0.1. Exactly those addresses also count as this computer; nothing else does.
    """

    def guard(request: Request) -> None:
        origin = request.headers.get("origin")
        client = request.client.host if request.client else ""
        local_caller = _is_this_computer(client, local_peers)
        site = site_here(request)
        if (
            origin is None
            or request.url.hostname != "localhost"
            or urlsplit(origin).hostname != "localhost"
            or not local_caller
            or (site is not None and not is_local(site))
            or proxied(request)
            or request.scope.get("http_version") == "1.0"
        ):
            say(get_logger("agentzaaheen.api"), "passkey_first_run_not_local")
            raise HTTPException(status_code=403, detail="passkey.not_local")

    return guard


async def _stored[T](call: Awaitable[T]) -> T:
    """Await a database-backed call; a database failure becomes 503 ``registry.store_unavailable``."""
    try:
        return await call
    except StoreError as exc:
        say(get_logger("agentzaaheen.api"), "registry_store_failed", code=exc.code.value)
        raise HTTPException(status_code=503, detail="registry.store_unavailable") from None


def _ready(switches: RegistrySwitches | None) -> RegistrySwitches:
    if switches is None:
        raise HTTPException(status_code=503, detail="registry.read_only")
    return switches


def _registry_routes(
    app: FastAPI, page: Callable[[], RegistryPage], switches: RegistrySwitches | None
) -> None:
    """The Customize page: read it, and (with a database) switch off, ask, withdraw, refuse, approve."""

    async def change(act: Callable[[RegistrySwitches], Awaitable[Verdict]]) -> RegistryPage:
        ready = _ready(switches)
        verdict = await _stored(act(ready))
        if verdict is not Verdict.DONE:
            raise HTTPException(status_code=409, detail=verdict.value)
        return await _stored(ready.page())

    @app.get("/api/registry")
    async def get_registry() -> RegistryPage:
        return page() if switches is None else await _stored(switches.page())

    @app.post("/api/registry/switch-off", dependencies=[Depends(_refuse_foreign)])
    async def switch_off(item: ItemRef) -> RegistryPage:
        return await change(lambda s: s.switch_off(item.kind, item.id))

    @app.post("/api/registry/requests", dependencies=[Depends(_refuse_foreign)])
    async def request_on(item: ItemRef) -> RegistryPage:
        return await change(lambda s: s.request_on(item.kind, item.id))

    @app.post("/api/registry/requests/{request_id}/withdraw", dependencies=[Depends(_refuse_foreign)])
    async def withdraw(request_id: UUID) -> RegistryPage:
        return await change(lambda s: s.withdraw(request_id))

    @app.post("/api/registry/requests/{request_id}/refuse", dependencies=[Depends(_refuse_foreign)])
    async def refuse(request_id: UUID) -> RegistryPage:
        return await change(lambda s: s.refuse(request_id))

    @app.post("/api/registry/requests/{request_id}/approve", dependencies=[Depends(_refuse_foreign)])
    async def approve(request_id: UUID, answer: SignedAnswer) -> RegistryPage:
        return await change(lambda s: s.approve(request_id, answer.credential))


def _passkey_routes(
    app: FastAPI,
    switches: RegistrySwitches | None,
    session: SessionGate | None,
    local_peers: frozenset[IPv4Address | IPv6Address],
) -> None:
    """The passkey (ADR-SEC-007): its status, the one-time set-up, and options to sign one approval.

    A new passkey also signs this browser in (ADR-SEC-010): it is how a lost one is recovered.
    """

    async def checked[T](call: Awaitable[T]) -> T:
        try:
            return await _stored(call)
        except PasskeyError as exc:
            closed = {
                "passkey.wrong_code",
                "passkey.enrol_closed",
                "passkey.first_run_closed",
                "passkey.first_at_localhost",
            }
            status = 429 if exc.code == "passkey.first_run_wait" else 403 if exc.code in closed else 409
            raise HTTPException(status_code=status, detail=exc.code) from None

    @app.post("/api/registry/requests/{request_id}/approve/options", dependencies=[Depends(_refuse_foreign)])
    async def approve_options(request_id: UUID) -> PasskeyOptions:
        return PasskeyOptions(options=await checked(_ready(switches).approve_options(request_id)))

    @app.get("/api/passkey")
    async def passkey() -> PasskeyStatus:
        if switches is None:
            return PasskeyStatus(enrolled=False, enrolment_open=False)
        return await _stored(switches.passkey())

    @app.post("/api/passkey/enrol/options", dependencies=[Depends(_refuse_foreign)])
    async def enrol_options(body: EnrolCode) -> PasskeyOptions:
        return PasskeyOptions(options=await checked(_ready(switches).enrol_options(body.code)))

    @app.post("/api/passkey/enrol", dependencies=[Depends(_refuse_foreign)])
    async def enrol(body: EnrolAnswer, request: Request, response: Response) -> PasskeyStatus:
        owner = await checked(_ready(switches).enrol(body.code, body.credential))
        if session is not None:
            await session.start(request, response, owner)
        return await _stored(_ready(switches).passkey())

    # The first passkey on a fresh install, with no code (ADR-SEC-015): only while none exists, only from
    # this laptop's own page. It signs in too, like a set-up with the code.
    first_run_guards = [Depends(_refuse_foreign), Depends(_local_page_only(local_peers))]

    @app.post("/api/passkey/first/options", dependencies=first_run_guards)
    async def first_run_options() -> PasskeyOptions:
        return PasskeyOptions(options=await checked(_ready(switches).first_run_options()))

    @app.post("/api/passkey/first", dependencies=first_run_guards)
    async def first_run(body: FirstRunAnswer, request: Request, response: Response) -> PasskeyStatus:
        owner = await checked(_ready(switches).first_run(body.credential))
        if session is not None:
            await session.start(request, response, owner)
        return await _stored(_ready(switches).passkey())


async def _with_headers(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    """Security headers on every answer; for API requests also a server span and its ``traceparent``."""
    if not request.url.path.startswith("/api/"):
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response
    method = request.method
    started = time.monotonic()
    with span(f"{method} /api", kind="server", attributes={"http.request.method": method}) as current:
        try:
            response = await call_next(request)
        except Exception:
            # Logged inside the span, so the line joins this request's trace.
            _said(method, _route_template(request), _SERVER_ERROR, started)
            raise
        route = _route_template(request)
        current.update_name(f"{method} {route}")
        current.set_attribute("http.route", route)
        current.set_attribute("http.response.status_code", response.status_code)
        if response.status_code >= _SERVER_ERROR:  # a server error, not a refusal
            failed(current, str(response.status_code))
        _said(method, route, response.status_code, started, _workspace(request))
        parent = traceparent()
    response.headers.update(SECURITY_HEADERS)
    response.headers["Cache-Control"] = "no-store"
    if parent is not None:
        response.headers["traceparent"] = parent
    return response


def _said(method: str, route: str, status: int, started: float, workspace: str | None = None) -> None:
    """The API door's one line per request (ADR-034): the route template, never the filled-in path.

    Inside a workspace the line names it (its slug, never anything the request carried).
    """
    log, duration_ms = get_logger("agentzaaheen.api"), elapsed_ms(started)
    line = {"method": method, "route": route, "http_status": status, "duration_ms": duration_ms}
    failed = status >= _SERVER_ERROR
    if workspace is None and failed:
        say(log, "api_failed", **line)
    elif workspace is None:
        say(log, "api_answered", **line)
    elif failed:
        say(log, "workspace_api_failed", workspace=workspace, **line)
    else:
        say(log, "workspace_api_answered", workspace=workspace, **line)


def _workspace(request: Request) -> str | None:
    """The workspace the door let this request into, or ``None`` (not a workspace route, or refused)."""
    found = request.scope.get(SCOPE_KEY)
    return found if isinstance(found, str) else None


def _no_data(workspace: WorkspaceRow) -> ProjectSummary:
    """A workspace with nothing to show yet: unknown, never "all fine"."""
    return ProjectSummary(
        id=workspace.slug,
        name=workspace.name,
        summary="No data yet",
        health=Health.UNKNOWN,
        escalations=0,
        sample=False,
        live=False,
    )


def _where(workspace: WorkspaceRow | None) -> str:
    return "board" if workspace is None else workspace.slug


def _route_template(request: Request) -> str:
    """The matched route's template (``/api/projects/{project_id}``), never the filled-in path."""
    template = getattr(request.scope.get("route"), "path", None)
    return template if isinstance(template, str) and template else "unmatched"


def create_app(  # noqa: PLR0913, PLR0915  # the portfolio, then each optional part of the dashboard
    portfolio: Portfolio,
    *,
    static_dir: Path | None = None,
    sites: Sites | None = None,
    chat: ChatBackend | None = None,
    cloud: CloudChats | None = None,
    openai_key: ClaudeKeys | None = None,
    registry: RegistryPage | Callable[[], RegistryPage] | None = None,
    switches: RegistrySwitches | None = None,
    workspaces: WorkspaceDirectory | None = None,
    agents: AgentSwitches | None = None,
    removal: WorkspaceRemoval | None = None,
    adding: WorkspaceAdding | None = None,
    profiles: WorkspaceProfiles | None = None,
    scout: WorkspaceScout | None = None,
    summaries: WorkspaceSummaries | None = None,
    timeline: WorkspaceTimeline | None = None,
    logs: LogReader | None = None,
    claude_key: ClaudeKeys | None = None,
    server_token: ServerTokens | None = None,
    model_key: ModelKeys | None = None,
    chats: ChatConversations | None = None,
    custom_mcp: CustomMcp | None = None,
    connections: ConnectionsDesk | None = None,
    custom_plugins: CustomPlugins | None = None,
    proposals: WorkspaceProposals | None = None,
    email_drafts: EmailDraftPages | None = None,
    email_sends: EmailSendPages | None = None,
    draft_grants: DraftGrants | None = None,
    email_settings: EmailSettingsApi | None = None,
    board_approvals: BoardApprovalsApi | None = None,
    email_retriage: EmailRetriageApi | None = None,
    emails_waiting: EmailsWaiting | None = None,
    agent_states: Agents | None = None,
    email_needs_you: EmailNeedsYou | None = None,
    email_shared: SharedMailboxesApi | None = None,
    board: WorkspaceBoard | None = None,
    folders: LaptopFolders | None = None,
    asking: AgentAsk | None = None,
    chains: AgentChainsApi | None = None,
    agent_schedules: AgentSchedulesApi | None = None,
    setups: ProjectSetupApi | None = None,
    chain_results: ChainResultsApi | None = None,
    publishing: PublishingDesk | None = None,
    lessons: LessonsApi | None = None,
    session: SessionGate | None = None,
    owner: Owner | None = None,
    knowledge: KnowledgeSearch | None = None,
    folder_passages: FolderSearch | None = None,
    company: CompanySearch | None = None,
    settings: TenantSettingsApi | None = None,
    site_address: SiteAddressApi | None = None,
    model_hosts: ModelHostsApi | None = None,
    rereading: Rereading | None = None,
    name_check: NameCheckApi | None = None,
    own_passkeys: YourPasskeys | None = None,
    local_peers: Sequence[str] = (),
    members: MembersApi | None = None,
    standby: StandbyApi | None = None,
    alert_keys: AlertKeysApi | None = None,
    service_keys: ServiceKeysApi | None = None,
    chat_allow: ChatAllowApi | None = None,
    on_start: Callable[[], Awaitable[None]] | None = None,
    on_close: Callable[[], Awaitable[None]] | None = None,
) -> FastAPI:
    """Build the app. ``static_dir`` is the built web UI; without it only the API is served.

    ``workspaces`` is the server's list of workspaces (from the database). Without
    it, each project of the portfolio is a workspace (sample data, no database).
    ``agents`` is the Agents tab (with a database); without it the tab is read-only and empty.
    ``removal`` archives, brings back and deletes workspaces (with a database); without it, it is refused.
    ``adding`` adds a project from the Board (with a database); without it, it is refused.
    ``profiles`` reads what each workspace is built with (with a GitHub token); without it,
    the panel says GitHub is not connected. ``scout`` reads a workspace's repository on the local
    model and advises which agents it needs (with a database, a token and a model).
    ``agent_states`` tells the chat each project's agents and whether they are on (with a database).
    ``summaries`` keeps each workspace's daily summary and the Board's briefings (with a database).
    ``timeline`` reads each workspace's record of what changed and when (with a database).
    ``lessons`` lists and decides what agents learned from people's marks (with a database, ADR-050).
    ``logs`` reads the kept log files for the Logs page (with ``--log-dir``); without it the page says
    no logs are kept.
    ``claude_key`` saves the Claude API key into the vault after Windows Hello (with a database);
    without it the Customize page says it cannot be saved here. ``server_token`` does the same for the
    Cloudflare service token that lets the laptop reach our server's model through the tunnel, and
    ``model_key`` for that model's own key (the server answers only calls that carry it).
    ``chats`` keeps every question and answer as a record and reads back each chat's conversation
    going on (with a database, F19); without it nothing is kept and every chat opens empty.
    ``custom_mcp`` is the Customize page's MCP tab (with a database, ADR-041): servers added as requests
    and tested by listing their tools; without it the tab says servers can't be added here.
    ``connections`` is the Connectors tab's Connect (with a database, F21): a service connected to a
    project with a read-only key proven by its probes; without it the tab says it cannot connect here.
    ``session`` asks for a Windows Hello sign-in before any ``/api`` route answers (ADR-SEC-010);
    without it (our server's copy, tests) nothing is asked, and each request acts for the tenant's owner
    that ``owner`` reads (ADR-042); with neither, nothing can be changed (401).
    ``knowledge`` finds a workspace's product documents for its chat (F12); without it the chat has
    only the dashboard's numbers.
    ``company`` finds our own documents for the Board's chat only (F12 slice 2).
    ``settings`` keeps the tenant's own time zone, briefing times, meeting day and names (with a
    database, white label A3); without it the defaults are shown read-only.
    ``sites`` are the addresses answered: this computer's own (``localhost``), and the owner's https site
    address while one is set; it is answered only with ``session`` (ADR-042 §8). Without it, localhost only.
    ``site_address`` sets that address on the Customize page (the owner, with their passkey).
    ``model_hosts`` lists the tenant's model hosts, read only (with a database, ADR-046 slice 1);
    without it the list is empty.
    ``name_check`` is Customize -> Customer names: the customer-name check, turned on and filled by an admin
    alone (with a database, white label G24); without it the panel says it needs the laptop database.
    ``own_passkeys`` is the "Your passkeys" page: the signed-in person lists, adds, renames and removes
    their own passkeys (with a database, ADR-042 slice 3); without it the list is empty and read-only.
    ``members`` is the Members page and the invite door (with a database, ADR-042 slice 4): people,
    invites, roles per scope and disabling; without it the page is empty and invites cannot be accepted.
    ``folder_passages`` finds passages in a workspace's Our server folders for its chat (F18 slice 3a);
    given only when the chat's model is our own server, so a passage can never reach a cloud model.
    ``standby`` says whether this copy is in standby and lets the owner take it out, with their passkey
    (ADR-047 slice 1); without it this copy is live.
    ``alert_keys`` saves, removes and tests the alert settings sealed in the vault (ADR-047 slice 2: the ntfy
    topic, the Healthchecks briefing ping, the checker's D1 key); without it they are read-only and empty.
    ``service_keys`` does the same for the service keys (ADR-047 slice 5b-1: Exa, Tavily, the Healthchecks
    read key, the Grafana traces token).
    ``local_peers`` are exact addresses that also count as this computer for the first passkey with no
    code (ADR-SEC-015): only the self-host bundle's container gateway (ADR-044); none on the laptop.
    ``on_start`` runs once the server is up, inside its event loop (the morning job starts there);
    ``on_close`` runs when the server stops (the laptop database's pool is closed there).

    ``cloud`` lets the chat answer with Claude or GPT on the owner's own key (V1-REVIEW item 7), and
    ``openai_key`` saves the OpenAI key the same way as the Claude key (with a database); without them
    those models answer ``chat.not_connected``.

    Without ``chat`` the chat route answers ``chat.not_connected``. ``registry`` is
    what the Customize page shows: a page, or a function asked on each read (so a connector
    judged from cards that sync after start shows as it stands now); without it the page is empty.
    With ``switches`` (a database) the page is read fresh each time and can be
    changed; without, the switch routes answer ``registry.read_only``.
    """
    fixed = registry or RegistryPage()
    page = fixed if callable(fixed) else lambda: fixed
    log = get_logger("agentzaaheen.api")
    busy = asyncio.Lock()
    queue = _Queue()
    # Each chat's questions being answered or waiting, so Stop can drop them (Chairman, 3 Dec 2026).
    in_chat: dict[str, set[asyncio.Task[ChatAnswer]]] = {}
    stopped: set[asyncio.Task[ChatAnswer]] = set()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if on_start is not None:
            await on_start()
        try:
            yield
        finally:
            if on_close is not None:
                await on_close()

    app = FastAPI(
        title="Agent Zaaheen",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
        dependencies=[Depends(owner_dependency(owner) if session is None else session.require)],
    )
    app.add_middleware(SiteDoor, sites=sites or Sites(Site(origin=LOCAL_ORIGIN)), remote=session is not None)

    app.middleware("http")(_with_headers)

    directory = workspaces or WorkspaceDirectory(
        [
            WorkspaceRow(workspace_id=uuid5(_SAMPLE_NS, p.id), slug=p.id, name=p.name)
            for p in portfolio.projects()
        ]
    )

    app.state.workspaces = directory

    def detail_of(workspace: WorkspaceRow) -> ProjectDetail:
        # A project just added has no cards yet: its page says so ("No data yet"), never an error.
        return portfolio.project(workspace.slug) or ProjectDetail(project=_no_data(workspace), cards=())

    @app.get("/api/workspaces")
    def list_workspaces(request: Request) -> tuple[ProjectSummary, ...]:
        # Only the workspaces this person has a role in (ADR-042): the others are not listed at all.
        listed = {p.id: p for p in portfolio.projects()}
        return tuple(listed.get(w.slug) or _no_data(w) for w in visible(request))

    @app.get("/api/workspaces/{slug}")
    def get_workspace(workspace: InWorkspace) -> ProjectDetail:
        return detail_of(workspace)

    async def cloud_states() -> dict[str, CloudState | None]:
        if cloud is None:
            return {}
        states: dict[str, CloudState | None] = {}
        for model_id in sorted(cloud.offers()):
            try:
                states[model_id] = await cloud.state(model_id)
            except StoreError as exc:  # shown as not available, never as ready
                say(log, "chat_cloud_state_unreadable", model=model_id, code=exc.code.value)
                states[model_id] = None
        return states

    @app.get("/api/models")
    async def list_models() -> ModelList:
        return _connected(portfolio.models(), chat, await cloud_states())

    @app.post("/api/chat/cloud/{model_id}/accept", dependencies=[Depends(_refuse_foreign)])
    async def accept_cloud_notice(model_id: str) -> ModelList:
        if cloud is None or model_id not in cloud.offers():
            raise HTTPException(status_code=404, detail="chat.unknown_model")
        try:
            accepted = await cloud.accept(model_id)
        except StoreError:
            raise HTTPException(status_code=503, detail="chat.store_unavailable") from None
        if not accepted:
            raise HTTPException(status_code=403, detail="cloud_chat.not_allowed")
        return _connected(portfolio.models(), chat, await cloud_states())

    _registry_routes(app, page, switches)
    _passkey_routes(app, switches, session, frozenset(ip_address(peer) for peer in local_peers))
    session_routes(app, session, _refuse_foreign)
    agent_routes(app, agents, _refuse_foreign)
    removal_routes(app, removal, directory, _refuse_foreign)
    adding_routes(app, adding, directory, _refuse_foreign)
    profile_routes(app, profiles)
    scout_routes(app, scout, _refuse_foreign)
    summary_routes(app, summaries, _refuse_foreign)
    timeline_routes(app, timeline)
    log_routes(app, logs)
    claude_key_routes(app, claude_key, _refuse_foreign)
    openai_key_routes(app, openai_key, _refuse_foreign)
    server_token_routes(app, server_token, _refuse_foreign)
    model_key_routes(app, model_key, _refuse_foreign)
    custom_mcp_routes(app, custom_mcp, _refuse_foreign)
    connection_routes(app, connections, directory, _refuse_foreign)
    custom_plugin_routes(app, custom_plugins, _refuse_foreign)
    proposal_routes(app, proposals, _refuse_foreign)
    email_draft_routes(app, email_drafts, draft_grants, _refuse_foreign)
    email_send_routes(app, email_sends, _refuse_foreign)
    email_settings_routes(app, email_settings, _refuse_foreign)
    email_retriage_routes(app, email_retriage, _refuse_foreign)
    emails_waiting_routes(app, emails_waiting)  # Home's Action required counts (V1 review, item 2)
    email_needs_you_routes(app, email_needs_you, _refuse_foreign)  # the Email tab's list and marks (0059)
    email_shared_routes(app, email_shared, _refuse_foreign)  # an Outlook connection's shared mailboxes (0063)
    board_routes(app, board, _refuse_foreign)
    folder_routes(app, folders, _refuse_foreign)
    ask_routes(app, asking, _refuse_foreign)
    chain_routes(app, chains, _refuse_foreign)  # agent chains on the Agents tab (ADR-049 slice b)
    agent_schedule_routes(
        app, agent_schedules, _refuse_foreign
    )  # when a single agent starts by itself (0077)
    setup_routes(app, setups, _refuse_foreign)  # a project set up with one approval (0078)
    chain_result_routes(app, chain_results, _refuse_foreign)  # chain results on the Proposals tab (slice d)
    publishing_routes(app, publishing, _refuse_foreign)  # an accepted result as a pull request (ADR-SEC-024)
    board_approval_routes(app, board_approvals, _refuse_foreign)  # the Board accepts routine work (ADR-051)
    lesson_routes(app, lessons, _refuse_foreign)  # what agents learned from marks (ADR-050 slice 1)
    chat_thread_routes(app, chats, _refuse_foreign)
    settings_routes(app, settings, _refuse_foreign, site_address)
    model_host_routes(app, model_hosts, _refuse_foreign, rereading)
    name_check_routes(app, name_check, _refuse_foreign)
    passkey_routes(app, own_passkeys, _refuse_foreign)
    member_routes(app, members, session, _refuse_foreign)
    standby_routes(app, standby, _refuse_foreign)
    alert_key_routes(app, alert_keys, _refuse_foreign)
    service_key_routes(app, service_keys, _refuse_foreign)
    chat_allow_routes(app, chat_allow, _refuse_foreign)  # ADR-SEC-019: the chat asks before it acts

    async def earlier(workspace: WorkspaceRow | None) -> tuple[Exchange, ...]:
        """The conversation going on in this chat, read from the records (never from the page)."""
        if chats is None:
            return ()
        try:
            going = await chats.going_on(workspace)
        except StoreError as exc:  # answered without memory rather than not at all
            say(log, "chat_history_unavailable", workspace=_where(workspace), code=exc.code.value)
            return ()
        except SourceError as exc:  # a turn that will not open: altered, moved, or no master key
            code = str(exc.detail_code or exc.code)
            say(log, "chat_history_unavailable", workspace=_where(workspace), code=code)
            return ()
        return () if going is None else tuple(Exchange(t.question, t.answer) for t in going.turns)

    async def kept(workspace: WorkspaceRow | None, question: str, answered: ChatAnswer, sample: bool) -> None:
        """Keep the turn; the answer is shown even if keeping it fails (the line says it was not kept)."""
        if chats is None:
            return
        try:
            await chats.keep(
                workspace, question, answered.answer, model_id=answered.model_id, from_sample=sample
            )
        except StoreError as exc:
            say(log, "chat_record_failed", workspace=_where(workspace), code=exc.code.value)

    async def answer(  # noqa: PLR0913  # the question, what it is answered from, and where it was asked
        question: ChatQuestion,
        facts: str,
        sample: bool,
        workspace: WorkspaceRow | None,
        documents: Documents = NO_DOCUMENTS,
        *,
        more: MoreDocuments | None = None,
    ) -> ChatAnswer:
        model, on_cloud = await chosen(question.model_id)
        if on_cloud:
            more = None  # Our server folders' passages never go to a cloud model (F18 slice 3a)
        # The question runs as its own task, so Stop can drop it: cancelling it closes the call to the
        # model (which then stops working on it), frees the turn for the next question, and keeps nothing.
        task = asyncio.create_task(
            answered_by(
                model,
                question,
                facts=facts,
                sample=sample,
                workspace=workspace,
                documents=documents,
                more=more,
            )
        )
        where = _where(workspace)
        in_chat.setdefault(where, set()).add(task)
        try:
            return await task
        except asyncio.CancelledError:
            if task in stopped:
                raise HTTPException(status_code=409, detail="chat.stopped") from None
            raise
        finally:
            in_chat[where].discard(task)
            stopped.discard(task)

    def no_keys(question: ChatQuestion, workspace: WorkspaceRow | None) -> None:
        """A key pasted by mistake goes nowhere (V1-REVIEW item 7).

        Asked first: before any document search (which reads the question with our meaning model), any chat
        model, any record, or any log line with it.
        """
        if key_in_text(question.question):
            say(log, "chat_key_in_question", workspace=_where(workspace))
            raise HTTPException(status_code=422, detail="chat.key_in_question")

    def searched(question: ChatQuestion, workspace: WorkspaceRow | None) -> bool:
        """Whether the question's documents are searched at all; a line says why when they are not.

        A request to act or a question about the dashboard's own state needs no document
        (``knowledge.no_documents_needed``): nothing is searched, not even its meaning read, and the
        model reads a shorter prompt. Asked after :func:`no_keys`.
        """
        reason = no_documents_needed(question.question)
        if reason is not None:
            say(log, "chat_documents_skipped", workspace=_where(workspace), reason=reason)
        return reason is None

    def chosen_documents(found: Documents, workspace: WorkspaceRow | None) -> Documents:
        """``found``, after a line saying how many documents (and characters) go with the question."""
        say(
            log,
            "chat_documents_chosen",
            workspace=_where(workspace),
            entries=len(found.labels),
            chars=len(found.text),
        )
        return found

    async def chosen(model_id: str) -> tuple[ChatBackend, bool]:
        """The model the question asked for, and whether it is a cloud one; refused if it cannot answer."""
        if chat is not None and model_id == chat.model_id:
            return chat, False
        if cloud is None or model_id not in cloud.offers():
            raise HTTPException(status_code=503, detail="chat.not_connected")
        try:
            state = await cloud.state(model_id)
        except StoreError:
            raise HTTPException(status_code=503, detail="chat.store_unavailable") from None
        if not state.key_saved:
            say(log, "chat_cloud_not_ready", model=model_id, reason="no key is saved for it")
            raise HTTPException(status_code=409, detail="chat.needs_key")
        if not state.accepted:
            say(log, "chat_cloud_not_ready", model=model_id, reason="its notice was not accepted yet")
            raise HTTPException(status_code=409, detail="chat.needs_notice")
        return cloud.backend(model_id), True

    async def answered_by(  # noqa: PLR0913  # the model, then what answer() was given
        chat: ChatBackend,
        question: ChatQuestion,
        *,
        facts: str,
        sample: bool,
        workspace: WorkspaceRow | None,
        documents: Documents,
        more: MoreDocuments | None,
    ) -> ChatAnswer:
        # One answer at a time (a laptop CPU runs one model answer at once). A question asked meanwhile,
        # from this chat or another project's, waits its turn; only a long queue is refused.
        if queue.waiting >= MAX_WAITING:
            raise HTTPException(status_code=429, detail="chat.busy")
        if busy.locked():
            say(log, "chat_waiting", entries=queue.waiting + 1)
        queue.waiting += 1
        try:
            await busy.acquire()
        finally:
            queue.waiting -= 1
        # Inside the turn: the conversation is read after the question before it was kept, and this
        # answer is kept before the next question reads it, so a waiting follow-up sees what it follows.
        try:
            history = await earlier(workspace)
            if more is not None and documents.room:  # found (and recorded as leaving) only now, in the room
                documents = documents.joined(await more(documents.room))
            try:
                reply = await chat.ask(
                    question.question,
                    facts,
                    None if workspace is None else workspace.slug,
                    history,
                    documents=documents.text,
                )
            except SourceError as exc:
                say(log, "chat_failed", code=exc.reason_code, status=exc.status)
                # The model gate's refusals (customer data, the cap) are decisions, not a broken model.
                status = 409 if exc.reason_code.startswith("model.") else 502
                raise HTTPException(status_code=status, detail=exc.reason_code) from None
            used = [*reply.used, *(d for d in documents.labels if d not in reply.used)]
            asks, done, opens = await asked(workspace, reply)
            answered = ChatAnswer(
                model_id=chat.model_id,
                answer=reply.answer,
                from_sample=sample,
                used=tuple(used[:8]),
                asks=asks,
                done=done,
                opens=opens,
            )
            await kept(workspace, question.question, answered, sample)
        finally:
            busy.release()
        return answered

    async def asked(
        workspace: WorkspaceRow | None, reply: ChatReply
    ) -> tuple[tuple[ChatAskOut, ...], tuple[ChatDoneOut, ...], tuple[ChatOpenOut, ...]]:
        """Ask the person about each action the model wanted (ADR-SEC-019); none of them has run yet.

        A standing "Always allow" runs it now; otherwise its card goes with the answer. Asked only for
        the signed-in person acting, never on the model's word. A link (ADR-SEC-021) is only a card that
        opens one of our screens: nothing to allow.
        """
        if not reply.wants:
            return (), (), ()
        principal = current()
        if chat_allow is None or principal is None:
            for want in reply.wants:
                say(log, "chat_action_refused", tool=want.name, reason="no_person")
            return (), (), ()
        try:
            outcomes = await chat_allow.wanted(principal, workspace, reply.wants)
        except StoreError as exc:
            say(log, "chat_action_refused", tool=reply.wants[0].name, reason=exc.code.value)
            return (), (), ()
        asks = tuple(
            ChatAskOut(
                ask_id=o.ask.ask_id,
                kind=o.kind,
                says=o.says,
                may_always=o.ask.kind.may_always_for(o.ask.target),
                once_needs_passkey=o.ask.kind.once_needs_passkey_for(o.ask.target),
                expires_at=o.ask.expires_at,
                quote=o.ask.kind.quoted(o.ask.target),
            )
            for o in outcomes
            if o.ask is not None
        )
        done = tuple(
            ChatDoneOut(kind=o.kind, says=o.says, result=o.ran) for o in outcomes if o.ran is not None
        )
        return asks, done, tuple(open_card(o) for o in outcomes if o.link is not None)

    def stop(where: str) -> ChatStopped:
        found = [task for task in in_chat.get(where, ()) if not task.done()]
        for task in found:
            stopped.add(task)
            task.cancel()
        say(log, "chat_stopped", workspace=where, count=len(found))
        return ChatStopped(stopped=len(found))

    @app.post("/api/chat/stop", dependencies=[Depends(_refuse_foreign)])
    async def stop_the_boards_question() -> ChatStopped:
        return stop(_where(None))

    @app.post("/api/workspaces/{slug}/chat/stop", dependencies=[Depends(_refuse_foreign)])
    async def stop_a_workspaces_question(workspace: InWorkspace) -> ChatStopped:
        return stop(_where(workspace))

    async def streamed(  # noqa: PLR0913  # what answer() is given, and how to find the documents
        question: ChatQuestion,
        facts: str,
        sample: bool,
        workspace: WorkspaceRow | None,
        documents: FindDocuments,
        *,
        more: MoreDocuments | None = None,
    ) -> StreamingResponse:
        """The answer as Server-Sent Events (``chat_stream``), after the same refusals as :func:`answer`.

        Everything that can refuse the question before a model is asked does so here, as a plain HTTP
        error: a model that is not set up, a full queue. The documents are searched once the stream is
        open (a heartbeat goes while they are), then the question takes its turn exactly as in
        :func:`answered_by`, which checks, keeps and logs it. The answer runs as its own task: Stop
        cancels it, and the page going away does not (the answer is still kept, once).
        """
        model, on_cloud = await chosen(question.model_id)
        if on_cloud:
            more = None  # Our server folders' passages never go to a cloud model (F18 slice 3a)
        if queue.waiting >= MAX_WAITING:
            raise HTTPException(status_code=429, detail="chat.busy")
        stream = AnswerStream()

        async def run() -> ChatAnswer:
            with pieces_to(stream):  # this task's model pieces, and no one else's, go to this page
                found = await documents()
                return await answered_by(
                    model,
                    question,
                    facts=facts,
                    sample=sample,
                    workspace=workspace,
                    documents=found,
                    more=more,
                )

        task = asyncio.create_task(run())
        where = _where(workspace)
        in_chat.setdefault(where, set()).add(task)

        def settled(finished: asyncio.Task[ChatAnswer]) -> None:
            in_chat[where].discard(finished)
            was_stopped = finished in stopped
            stopped.discard(finished)
            unexpected(finished)
            stream.end(stopped=was_stopped)

        task.add_done_callback(settled)
        start = {"model_id": model.model_id, "chat": where}
        return StreamingResponse(events(task, stream, start), media_type=STREAM_TYPE, headers=STREAM_HEADERS)

    # What happened, what waits and revenue, so the chat's suggested questions can be answered (counts only);
    # and each project's agents, so "is the analytics agent on?" can be.
    what_happened = HomeFacts(
        summaries=summaries,
        timeline=timeline,
        proposals=proposals,
        emails=emails_waiting,
        agents=agent_states,
    )

    async def requests_waiting() -> int:
        return len((page() if switches is None else await switches.page()).requests)

    @app.post("/api/chat", dependencies=[Depends(_refuse_foreign)], response_model=None)
    async def ask_the_board(question: ChatQuestion, request: Request) -> ChatAnswer | StreamingResponse:
        no_keys(question, None)
        projects = tuple(listed for listed in portfolio.projects() if directory.find(listed.id) is not None)
        seen = {w.slug: w for w in visible(request)}
        covered = [Project(p, seen[p.id], portfolio.project(p.id)) for p in projects if p.id in seen]
        happened = await what_happened.text(covered, requests=requests_waiting)
        facts = f"{portfolio_facts(projects)}\n{happened}"
        sample = any(p.sample for p in projects)

        async def documents() -> Documents:
            if company is None or not searched(question, None):
                return NO_DOCUMENTS
            return chosen_documents(
                Documents.of(await company.search(question.question), COMPANY_DOCUMENTS), None
            )

        if wants_stream(request.headers.get("accept")):
            return await streamed(question, facts, sample, None, documents)
        return await answer(question, facts, sample, None, await documents())

    @app.post("/api/workspaces/{slug}/chat", dependencies=[Depends(_refuse_foreign)], response_model=None)
    async def ask_a_workspace(
        question: ChatQuestion, workspace: InWorkspace, request: Request
    ) -> ChatAnswer | StreamingResponse:
        no_keys(question, workspace)
        detail = detail_of(workspace)
        happened = await what_happened.text([Project(detail.project, workspace, detail)], revenue=False)
        facts = f"{project_facts(detail)}\n{happened}"
        more = None
        wanted = searched(question, workspace)
        if folder_passages is not None and wanted:
            search = folder_passages.search

            async def more(room: int) -> Documents:  # inside the question's turn: nothing recorded if refused
                return await search(workspace, question.question, room=room)

        async def documents() -> Documents:
            if knowledge is None or not wanted:
                return NO_DOCUMENTS
            return chosen_documents(
                Documents.of(await knowledge.search(workspace, question.question)), workspace
            )

        if wants_stream(request.headers.get("accept")):
            return await streamed(question, facts, uses_sample(detail), workspace, documents, more=more)
        return await answer(question, facts, uses_sample(detail), workspace, await documents(), more=more)

    if static_dir is not None:
        index = static_dir / "index.html"
        if not index.is_file():
            raise FileNotFoundError(f"no built web UI in {static_dir} (run the dashboard build first)")

        # An invite's link (``/invite#<token>``, ADR-042 slice 4) opens the page itself; the token after ``#``
        # never reaches this server.
        @app.get("/invite", include_in_schema=False)
        def invite_page() -> FileResponse:
            return FileResponse(index)

        app.mount("/", StaticFiles(directory=static_dir, html=True), name="ui")

    return app
