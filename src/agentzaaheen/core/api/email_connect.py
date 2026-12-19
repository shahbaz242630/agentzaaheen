"""The Connectors tab's sign-in connections: a mailbox connected with the customer's own OAuth app (ADR-045).

``POST /api/connections/{slug}/{connector}/oauth/options`` gives Windows Hello
options that sign exactly this client for this connector and project; the
same body plus the signed answer to ``.../oauth/start`` returns the provider's
sign-in page for the browser (authorization code with PKCE; the state is kept
here, bound to the project, the person and this browser's session, 10 minutes,
single use). For Outlook (E2) the body also names the Microsoft app's
directory (``tenant``), signed with the client, and the owner may tick "Also read
shared mailboxes" (``shared``, ADR-SEC-020), signed with it too. Adding a mailbox's
sender (``.../sender/options`` then ``.../sender/start``) takes the sender's **own** OAuth
app the same way (its client id and secret, and for Outlook its directory; never the
reader's app, ADR-SEC-002 amendment c) and the owner's "Also reply from shared mailboxes"
(``shared``, ADR-SEC-002 amendment b).

The provider (Google, or Microsoft for Outlook) sends the browser back to
``GET /api/oauth/callback``, an open route
(the session cookie is ``SameSite=Strict``, so it does not travel on a
redirect from another site). It does nothing but move ``state`` and ``code``
into the page's fragment (``/#oauth=...``), which never reaches a server log
or a ``Referer``; the page then sends them to ``POST /api/oauth/finish`` from
our own origin, signed in, where the policy proves the grant (exact scopes,
read probe) and only then seals it. Disconnecting a sign-in connection goes
through the same Disconnect and Remove routes as every service
(``core.api.connections``), which hand it here.

The redirect address sent to the provider is this dashboard's own, as the
browser reached it: the owner's saved site address when the request came
through it (its ``Host`` is the site's), else ``http://localhost:<port>``.
``X-Forwarded-*`` headers are never trusted for it: the address the owner
saved is (``core.api.sites``). The Connect wizard shows the same address to
register with the OAuth app.

Every refusal is a plain ``connect.*`` code; the client secret, the code and
every token are ``SecretStr`` and are never echoed, logged or sent back.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
from typing import Annotated, Any, Protocol
from urllib.parse import urlencode
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from agentzaaheen.core.api.agents import StepUpOptions
from agentzaaheen.core.api.connections import ConnectionsPage
from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.session import session_token
from agentzaaheen.core.api.sites import base_here
from agentzaaheen.core.api.workspaces import InWorkspace, WorkspaceDirectory
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import AttemptLimiter, Channel, Principal
from agentzaaheen.core.policy.email_connect import (
    CALLBACK_PATH,
    MICROSOFT_REASON,
    MailStatus,
    OAuthOutcome,
    OAuthStates,
    OAuthVerdict,
    session_binding,
)
from agentzaaheen.core.registry.connectors import ConnectSpec
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import ConnectionRow, StoreError, WorkspaceRow

CONNECTOR = r"^[a-z][a-z0-9_-]{0,63}$"
MAX_STATE = 128
MAX_CODE = 2048
_STATE = r"^[A-Za-z0-9_-]{16,128}$"
_ERROR = r"^[a-z0-9_.\-]{1,64}$"
_REASON = r"^AADSTS\d{4,9}$"
# Microsoft's free-text error_description: only its AADSTS number is kept (never the text itself).
MAX_DESCRIPTION = 4096
_AADSTS = re.compile(r"AADSTS\d{4,9}")

# The proof ran and said no: an answer to show on the page, not an error.
PROVEN = frozenset(
    {
        OAuthVerdict.DECLINED,
        OAuthVerdict.TOKEN_REFUSED,
        OAuthVerdict.SCOPES_EXTRA,
        OAuthVerdict.SCOPES_MISSING,
        OAuthVerdict.NO_REFRESH_TOKEN,
        OAuthVerdict.READ_FAILED,
        OAuthVerdict.SENDER_SCOPES_EXTRA,
        OAuthVerdict.SENDER_SCOPES_MISSING,
        OAuthVerdict.SENDER_NO_ADDRESS,
        OAuthVerdict.SENDER_MISMATCH,
        OAuthVerdict.SENDER_NEEDS_READER,
    }
)
DONE = frozenset({OAuthVerdict.DONE, OAuthVerdict.SENDER_DONE})
REFUSED_STATUS: Mapping[OAuthVerdict, int] = {
    OAuthVerdict.NOT_ALLOWED: 403,
    OAuthVerdict.RATE_LIMITED: 429,
    OAuthVerdict.BUSY: 429,
    OAuthVerdict.UNKNOWN_CONNECTOR: 404,
    OAuthVerdict.NOT_FOR_PROJECT: 404,
    OAuthVerdict.NO_VAULT: 409,
    OAuthVerdict.BAD_CLIENT: 422,
    OAuthVerdict.ALREADY_CONNECTED: 409,
    OAuthVerdict.NOT_CONNECTED: 409,
    OAuthVerdict.NEEDS_PASSKEY: 409,
    OAuthVerdict.PASSKEY_FAILED: 409,
    OAuthVerdict.BAD_STATE: 409,
    OAuthVerdict.SENDER_ALREADY: 409,
    OAuthVerdict.SENDER_NOT_CONNECTED: 409,
    OAuthVerdict.SHARED_NOT_OFFERED: 422,
    OAuthVerdict.SHARED_SEND_NOT_OFFERED: 422,
    OAuthVerdict.SHARED_SEND_NEEDS_READ: 409,
    OAuthVerdict.SENDER_SAME_APP: 422,
}


def page_code(code: str) -> str:
    """A policy code as the page knows it: ``connections.oauth_busy`` becomes ``connect.oauth_busy``."""
    head, dot, rest = code.partition(".")
    return f"connect.{rest}" if dot and head == "connections" else code


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class OAuthClientIn(_View):
    """The customer's own OAuth client: its id (not secret) and its secret (never echoed or kept)."""

    client_id: str = Field(max_length=200)
    client_secret: SecretStr = Field(max_length=200)
    # A Microsoft app's directory (Outlook, E2): common, organizations, consumers, a GUID or a domain.
    tenant: str | None = Field(default=None, max_length=253)
    # The owner's "Also read shared mailboxes" (ADR-SEC-020): signed with the client, the owner's alone.
    shared: bool = False


class SignedOAuthClientIn(OAuthClientIn):
    """The same, with Windows Hello's signed answer once the change asked for one."""

    credential: dict[str, Any] | None = None


class OAuthStarted(_View):
    """Where to send the browser: the provider's sign-in page."""

    url: str


class SenderIn(_View):
    """Adding a sender with its own OAuth app (ADR-SEC-002 amendment c), all signed with Windows Hello.

    Its client id (not secret), its secret (never echoed, kept only in the vault), for Microsoft its directory
    (the reader's when none is given), and the owner's "Also reply from shared mailboxes" (amendment b).
    """

    client_id: str = Field(max_length=200)
    client_secret: SecretStr = Field(max_length=200)
    tenant: str | None = Field(default=None, max_length=253)
    shared: bool = False


class SignedSenderIn(SenderIn):
    """The same, with Windows Hello's signed answer once the change asked for one."""

    credential: dict[str, Any] | None = None


class SenderResult(_View):
    """A sender's change (ADR-SEC-002): its plain words and the page after it."""

    code: str
    says: str
    page: ConnectionsPage


class OAuthFinishIn(_View):
    """What came back from the provider (moved by the page from the fragment): state, code or why not."""

    state: str = Field(pattern=_STATE, max_length=MAX_STATE)
    code: SecretStr | None = Field(default=None, max_length=MAX_CODE)
    error: str | None = Field(default=None, pattern=_ERROR)
    reason: str | None = Field(default=None, pattern=_REASON)


class OAuthResult(_View):
    """What a finished sign-in came to: ``accepted`` with the page, or the plain reason it was refused."""

    accepted: bool
    code: str
    says: str
    page: ConnectionsPage


class ProjectOAuth(Protocol):
    """One project's sign-in connections (an ``OAuthControl`` in real use)."""

    @property
    def workspace_id(self) -> UUID:
        """The project's workspace."""
        ...

    async def mail_status(self, rows: Sequence[ConnectionRow], since: datetime) -> dict[str, MailStatus]:
        """Each connected mailbox's card facts."""
        ...

    async def start_options(
        self,
        connector: str,
        client_id: str,
        client_secret: SecretStr,
        *,
        tenant: str | None = None,
        shared: bool = False,
    ) -> dict[str, object]:
        """Windows Hello options to start a sign-in with exactly this client (in this directory)."""
        ...

    async def start(  # noqa: PLR0913  # as OAuthControl.start
        self,
        connector: str,
        client_id: str,
        client_secret: SecretStr,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        channel: Channel,
        now: datetime,
        redirect_uri: str,
        binding: str,
        tenant: str | None = None,
        shared: bool = False,
    ) -> OAuthOutcome:
        """Start a sign-in once signed."""
        ...

    async def finish(  # noqa: PLR0913  # as OAuthControl.finish
        self,
        state: str,
        code: SecretStr | None,
        error: str | None,
        *,
        principal: Principal,
        channel: Channel,
        now: datetime,
        binding: str,
        reason: str | None = None,
    ) -> OAuthOutcome:
        """Prove and keep (or refuse) a sign-in that came back."""
        ...

    async def disconnect(
        self, connector: str, *, principal: Principal, channel: Channel, now: datetime
    ) -> OAuthOutcome:
        """Stop reading, revoke, delete the tokens."""
        ...

    async def sender_options(
        self,
        connector: str,
        client_id: str,
        client_secret: SecretStr,
        *,
        tenant: str | None = None,
        shared: bool = False,
    ) -> dict[str, object]:
        """Windows Hello options to add a sender with its own app beside this mailbox's reader."""
        ...

    async def start_sender(  # noqa: PLR0913  # as OAuthControl.start_sender
        self,
        connector: str,
        client_id: str,
        client_secret: SecretStr,
        credential: dict[str, object] | None,
        *,
        principal: Principal,
        channel: Channel,
        now: datetime,
        redirect_uri: str,
        binding: str,
        tenant: str | None = None,
        shared: bool = False,
    ) -> OAuthOutcome:
        """Start the sender's sign-in once signed."""
        ...

    async def disconnect_sender(
        self, connector: str, *, principal: Principal, channel: Channel, now: datetime
    ) -> OAuthOutcome:
        """Stop sending at once (no passkey)."""
        ...

    async def remove(
        self, connector: str, *, principal: Principal, channel: Channel, now: datetime
    ) -> OAuthOutcome:
        """End the connection for good."""
        ...


type OAuthControlFor = Callable[[WorkspaceRow, AttemptLimiter], ProjectOAuth]


class OAuthDesk:
    """Every project's sign-in connections: their manifests, one control each, and the states in flight."""

    def __init__(
        self, catalogue: Mapping[str, ConnectSpec], control_for: OAuthControlFor, states: OAuthStates
    ) -> None:
        self.catalogue = {c: spec for c, spec in catalogue.items() if spec.oauth is not None}
        self.states = states
        self._control_for = control_for

    def control(self, workspace: WorkspaceRow, limiter: AttemptLimiter) -> ProjectOAuth:
        """One project's sign-in control, with the app's shared limiter."""
        return self._control_for(workspace, limiter)


def _tenant(body: OAuthClientIn | SenderIn) -> str | None:
    """The directory as typed, trimmed; ``None`` when none was given (the policy checks it strictly)."""
    return (body.tenant or "").strip() or None


def oauth_detail(outcome: OAuthOutcome) -> str:
    """The page's code for a refusal."""
    return page_code(outcome.verdict.value)


def oauth_routes(  # noqa: PLR0913, PLR0915  # the app, then each part the routes need (each route is short)
    app: FastAPI,
    desk: OAuthDesk | None,
    directory: WorkspaceDirectory,
    refuse_foreign: Callable[..., Any],
    *,
    limiter: Callable[[], AttemptLimiter],
    now: Callable[[], datetime],
    page: Callable[[], Awaitable[ConnectionsPage]],
) -> None:
    """The sign-in routes. Without ``desk`` (no database or vault) each answers ``connect.not_available``."""
    log = get_logger("agentzaaheen.api")
    connector_path = Path(pattern=CONNECTOR, max_length=64)

    def ready() -> OAuthDesk:
        if desk is None:
            raise HTTPException(status_code=503, detail="connect.not_available")
        return desk

    async def guarded[T](call: Callable[[], Awaitable[T]]) -> T:
        try:
            return await call()
        except StoreError as exc:
            say(log, "connections_store_failed", code=exc.code.value)
            raise HTTPException(status_code=503, detail="connect.store_unavailable") from None
        except PasskeyError as exc:  # a code only (``connections.*`` or ``passkey.*``)
            raise HTTPException(status_code=409, detail=page_code(exc.code)) from None

    def offered(here: OAuthDesk, workspace: WorkspaceRow, connector: str) -> None:
        spec = here.catalogue.get(connector)
        if spec is None:
            raise HTTPException(status_code=404, detail="connect.unknown_connector")
        if spec.applies_to != "any" and workspace.slug not in spec.applies_to:
            raise HTTPException(status_code=404, detail="connect.not_for_project")

    @app.post("/api/connections/{slug}/{connector}/oauth/options", dependencies=[Depends(refuse_foreign)])
    async def oauth_options(
        workspace: InWorkspace, body: OAuthClientIn, connector: str = connector_path
    ) -> StepUpOptions:
        here = ready()
        offered(here, workspace, connector)
        control = here.control(workspace, limiter())
        found = await guarded(
            lambda: control.start_options(
                connector,
                body.client_id.strip(),
                body.client_secret,
                tenant=_tenant(body),
                shared=body.shared,
            )
        )
        return StepUpOptions(options=dict(found))

    @app.post("/api/connections/{slug}/{connector}/oauth/start", dependencies=[Depends(refuse_foreign)])
    async def oauth_start(
        request: Request, workspace: InWorkspace, body: SignedOAuthClientIn, connector: str = connector_path
    ) -> OAuthStarted:
        here = ready()
        offered(here, workspace, connector)
        control = here.control(workspace, limiter())
        redirect_uri = base_here(request) + CALLBACK_PATH
        outcome = await guarded(
            lambda: control.start(
                connector, body.client_id.strip(), body.client_secret, body.credential, principal=acting(),
                channel=Channel.DASHBOARD, now=now(), redirect_uri=redirect_uri,
                binding=session_binding(session_token(request)), tenant=_tenant(body), shared=body.shared,
            )
        )  # fmt: skip
        if outcome.verdict is not OAuthVerdict.STARTED or outcome.url is None:
            raise HTTPException(
                status_code=REFUSED_STATUS.get(outcome.verdict, 409), detail=oauth_detail(outcome)
            )
        return OAuthStarted(url=outcome.url)

    # ---- the sender beside a reader (ADR-SEC-002): add it (a passkey and a sign-in), or stop it at once

    @app.post("/api/connections/{slug}/{connector}/sender/options", dependencies=[Depends(refuse_foreign)])
    async def sender_options(
        workspace: InWorkspace, body: SenderIn, connector: str = connector_path
    ) -> StepUpOptions:
        here = ready()
        offered(here, workspace, connector)
        control = here.control(workspace, limiter())
        found = await guarded(
            lambda: control.sender_options(
                connector,
                body.client_id.strip(),
                body.client_secret,
                tenant=_tenant(body),
                shared=body.shared,
            )
        )
        return StepUpOptions(options=dict(found))

    @app.post("/api/connections/{slug}/{connector}/sender/start", dependencies=[Depends(refuse_foreign)])
    async def sender_start(
        request: Request, workspace: InWorkspace, body: SignedSenderIn, connector: str = connector_path
    ) -> OAuthStarted:
        here = ready()
        offered(here, workspace, connector)
        control = here.control(workspace, limiter())
        redirect_uri = base_here(request) + CALLBACK_PATH
        outcome = await guarded(
            lambda: control.start_sender(
                connector, body.client_id.strip(), body.client_secret, body.credential, principal=acting(),
                channel=Channel.DASHBOARD, now=now(), redirect_uri=redirect_uri,
                binding=session_binding(session_token(request)), tenant=_tenant(body), shared=body.shared,
            )
        )  # fmt: skip
        if outcome.verdict is not OAuthVerdict.SENDER_STARTED or outcome.url is None:
            raise HTTPException(
                status_code=REFUSED_STATUS.get(outcome.verdict, 409), detail=oauth_detail(outcome)
            )
        return OAuthStarted(url=outcome.url)

    @app.post("/api/connections/{slug}/{connector}/sender/disconnect", dependencies=[Depends(refuse_foreign)])
    async def sender_disconnect(workspace: InWorkspace, connector: str = connector_path) -> SenderResult:
        here = ready()
        offered(here, workspace, connector)
        control = here.control(workspace, limiter())
        outcome = await guarded(
            lambda: control.disconnect_sender(
                connector, principal=acting(), channel=Channel.DASHBOARD, now=now()
            )
        )
        if outcome.verdict is not OAuthVerdict.DONE:
            raise HTTPException(
                status_code=REFUSED_STATUS.get(outcome.verdict, 409), detail=oauth_detail(outcome)
            )
        return SenderResult(code=oauth_detail(outcome), says=outcome.says, page=await page())

    @app.get("/api/oauth/callback")
    async def oauth_callback(
        state: Annotated[str | None, Query(max_length=MAX_STATE)] = None,
        code: Annotated[str | None, Query(max_length=MAX_CODE)] = None,
        error: Annotated[str | None, Query(max_length=64)] = None,
        error_description: Annotated[str | None, Query(max_length=MAX_DESCRIPTION)] = None,
    ) -> RedirectResponse:
        # Nothing is decided here: the values move to the page's fragment (never logged, never a Referer),
        # and the page sends them on, signed in, from our own origin. Of Microsoft's error_description only
        # its AADSTS number moves on (as `reason`), so the refusal can say why.
        found = None if error_description is None else _AADSTS.search(error_description)
        reason = None if found is None or MICROSOFT_REASON.match(found.group()) is None else found.group()
        pairs = (("state", state), ("code", code), ("error", error), ("reason", reason))
        kept = {name: value for name, value in pairs if value}
        response = RedirectResponse(url=f"/#oauth={urlencode(kept)}" if kept else "/", status_code=303)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/api/oauth/finish", dependencies=[Depends(refuse_foreign)])
    async def oauth_finish(request: Request, body: OAuthFinishIn) -> OAuthResult:
        here = ready()
        at = now()
        workspace_id = here.states.workspace_of(body.state, at)
        workspace = None if workspace_id is None else directory.by_id(workspace_id)
        if workspace is None:
            raise HTTPException(status_code=409, detail="connect.oauth_bad_state")
        control = here.control(workspace, limiter())
        outcome = await guarded(
            lambda: control.finish(
                body.state, body.code, body.error, principal=acting(), channel=Channel.DASHBOARD, now=at,
                binding=session_binding(session_token(request)), reason=body.reason,
            )
        )  # fmt: skip
        if outcome.verdict in DONE or outcome.verdict in PROVEN:
            accepted = outcome.verdict in DONE
            return OAuthResult(
                accepted=accepted, code=oauth_detail(outcome), says=outcome.says, page=await page()
            )
        raise HTTPException(
            status_code=REFUSED_STATUS.get(outcome.verdict, 409), detail=oauth_detail(outcome)
        )


__all__ = ["OAuthDesk", "OAuthResult", "ProjectOAuth", "oauth_routes"]
