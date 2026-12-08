"""The Members page and the invite door (ADR-042 slice 4).

Signed in (the person the session gate found, ``api.principal.acting``):

- ``GET /api/members``: the people and pending invites this person may see
  (everyone with a tenant-wide role; else only their own workspaces'), with
  each person's role per scope, and this person's own roles so the page can
  offer only what they may do. Names come from ``users.display_name``.
- ``POST /api/members/invites`` (``/options`` first): an invite for one role
  (``admin``, ``member`` or ``viewer``) tenant-wide (``workspace`` null) or in
  one workspace. Answers ``members.needs_passkey`` until the inviter's own
  passkey signs exactly that invite; then the link
  ``{site}/invite#<token>``, once. The token sits after ``#``: browsers never
  send it to a server or in a Referer, so it reaches no log.
- ``POST /api/members/invites/{invite_id}/revoke``.
- ``POST /api/members/{user_id}/role`` (``/options`` first): one person's role
  in one scope, or none (``role`` null).
- ``POST /api/members/{user_id}/disable`` (``/options`` first): for good.

Open (the person has no account yet; same-origin JSON only, and the gate
lists them in ``OPEN_ROUTES``):

- ``POST /api/invites/accept/options``: the token and a display name; the
  options to make a passkey on this device. ``invite.not_valid`` for every bad
  invite alike; ``invite.wait`` (429) after 5 failures in 10 minutes.
- ``POST /api/invites/accept``: the token and the new passkey; the person,
  their membership and passkey are saved at once, and this browser is signed
  in as them.

A workspace is named by its address (slug), looked up in the server's own
list; one the person has no role in is ``workspace.not_found`` (404), as at
the workspace door.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Annotated, Any, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.agents import StepUpOptions
from agentzaaheen.core.api.principal import acting, current
from agentzaaheen.core.api.session import SessionGate
from agentzaaheen.core.api.workspaces import SLUG, directory_of
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import InviteCode, InviteMade, MemberList, MemberVerdict, Principal
from agentzaaheen.core.store import StoreError

_MAX_NAME = 200  # above the real limit (60): the policy layer gives the reason
_MAX_TOKEN = 100  # a token is 43 characters; the policy layer checks it exactly
RoleName = Annotated[str, Field(pattern=r"^(owner|admin|member|viewer)$")]
InviteRoleName = Annotated[str, Field(pattern=r"^(admin|member|viewer)$")]
Slug = Annotated[str, Field(pattern=SLUG, max_length=64)]


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RoleOut(_View):
    """One role a person has. ``workspace`` null: the whole tenant."""

    workspace: str | None
    workspace_name: str | None
    role: RoleName


class PersonOut(_View):
    """One person: their id (``ref``), name, whether disabled, and their roles the viewer may see."""

    ref: UUID
    name: str
    disabled: bool
    you: bool
    roles: tuple[RoleOut, ...]


class InviteOut(_View):
    """A pending invite (never its token)."""

    ref: UUID
    role: InviteRoleName
    workspace: str | None
    workspace_name: str | None
    created_by_name: str
    created_at: datetime
    expires_at: datetime


class WorkspaceOut(_View):
    """A workspace the viewer may name in an invite or a role, with their own role there."""

    slug: str
    name: str
    role: RoleName


class MembersOut(_View):
    """The Members page. ``switches``: it can be changed here (there is a database)."""

    switches: bool
    tenant_role: RoleName | None
    workspaces: tuple[WorkspaceOut, ...]
    people: tuple[PersonOut, ...]
    invites: tuple[InviteOut, ...]


class InviteIn(_View):
    """An invite to make: its role and scope (``workspace`` null: the whole tenant)."""

    role: str = Field(max_length=16)
    workspace: Slug | None = None


class SignedInviteIn(InviteIn):
    """The invite and Windows Hello's signed answer, once it asked for one."""

    credential: dict[str, Any] | None = None


class InviteLinkOut(_View):
    """The new invite's link, shown once, and the page as it is now."""

    link: str
    expires_at: datetime
    page: MembersOut


class RoleIn(_View):
    """A person's new role in one scope; ``role`` null takes their role there away."""

    role: str | None = Field(default=None, max_length=16)
    workspace: Slug | None = None


class SignedRoleIn(RoleIn):
    """The change and Windows Hello's signed answer, once it asked for one."""

    credential: dict[str, Any] | None = None


class SignedIn(_View):
    """Windows Hello's signed answer, once the change asked for one."""

    credential: dict[str, Any] | None = None


class AcceptStartIn(_View):
    """The invite's token (from the link's fragment) and the name the person wants to be shown by."""

    token: str = Field(max_length=_MAX_TOKEN)
    display_name: str = Field(max_length=_MAX_NAME)


class AcceptIn(_View):
    """The invite's token and the new passkey made on this device (``credential.toJSON()``)."""

    token: str = Field(max_length=_MAX_TOKEN)
    credential: dict[str, Any]


class AcceptOptionsOut(_View):
    """WebAuthn options for making the new passkey."""

    options: dict[str, Any]


class AcceptedOut(_View):
    """The invite was used: the person is in, and this browser is signed in as them (when sign-in is on)."""

    signed_in: bool


class MembersApi(Protocol):
    """What the routes need (``policy.Members`` in real use)."""

    @property
    def site_origin(self) -> str:
        """Where the dashboard is opened: the start of every invite's link."""
        ...

    async def listed(self, by: Principal) -> MemberList:
        """The people and invites ``by`` may see."""
        ...

    async def invite_options(self, by: Principal, role: str, project_id: UUID | None) -> dict[str, Any]:
        """Options for the step-up that makes exactly this invite."""
        ...

    async def invite(
        self, by: Principal, role: str, project_id: UUID | None, credential: dict[str, Any] | None
    ) -> InviteMade:
        """Make the invite once signed."""
        ...

    async def revoke_invite(self, by: Principal, invite_id: UUID) -> MemberVerdict:
        """Revoke a pending invite."""
        ...

    async def role_options(
        self, by: Principal, user_id: UUID, project_id: UUID | None, role: str | None
    ) -> dict[str, Any]:
        """Options for the step-up that changes exactly this role."""
        ...

    async def change_role(
        self,
        by: Principal,
        user_id: UUID,
        project_id: UUID | None,
        role: str | None,
        credential: dict[str, Any] | None,
    ) -> MemberVerdict:
        """Change one person's role in one scope."""
        ...

    async def disable_options(self, by: Principal, user_id: UUID) -> dict[str, Any]:
        """Options for the step-up that disables exactly this person."""
        ...

    async def disable(self, by: Principal, user_id: UUID, credential: dict[str, Any] | None) -> MemberVerdict:
        """Disable one person for good."""
        ...

    async def accept_options(self, token: str, display_name: str) -> dict[str, Any]:
        """Options to make the new person's passkey, if the token names a good invite."""
        ...

    async def accept(self, token: str, credential: dict[str, Any]) -> UUID:
        """Use the invite; the new person's id."""
        ...


def member_routes(  # noqa: PLR0915  # one small function per route
    app: FastAPI,
    members: MembersApi | None,
    session: SessionGate | None,
    refuse_foreign: Callable[..., Any],
) -> None:
    """The Members page's routes and the invite door's."""

    def ready() -> MembersApi:
        if members is None:
            raise HTTPException(status_code=503, detail="members.read_only")
        return members

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="members.store_unavailable") from None
        except PasskeyError as exc:
            status = 429 if exc.code == InviteCode.WAIT.value else 409
            raise HTTPException(status_code=status, detail=exc.code) from None

    def scope_of(request: Request, slug: str | None) -> UUID | None:
        """The workspace named by ``slug`` (None: the whole tenant); 404 if unknown or not the person's."""
        if slug is None:
            return None
        found = directory_of(request).find(slug)
        who = current()
        if found is None or (who is not None and not who.sees(found.workspace_id)):
            raise HTTPException(status_code=404, detail="workspace.not_found")
        return found.workspace_id

    def page(request: Request, found: MemberList) -> MembersOut:
        directory = directory_of(request)
        you = found.you

        def where(project_id: UUID | None) -> tuple[str | None, str | None]:
            row = None if project_id is None else directory.by_id(project_id)
            return (None, None) if row is None else (row.slug, row.name)

        people = []
        for person in found.people:
            roles = []
            for r in person.roles:
                slug, name = where(r.project_id)
                if r.project_id is None or slug is not None:  # an archived workspace's role is not shown
                    roles.append(RoleOut(workspace=slug, workspace_name=name, role=r.role))
            people.append(
                PersonOut(
                    ref=person.user_id,
                    name=person.display_name,
                    disabled=person.disabled,
                    you=person.user_id == you.user_id,
                    roles=tuple(roles),
                )
            )
        invites = []
        for i in found.invites:
            slug, name = where(i.project_id)
            if i.project_id is not None and slug is None:
                continue
            invites.append(
                InviteOut(
                    ref=i.invite_id,
                    role=i.role,
                    workspace=slug,
                    workspace_name=name,
                    created_by_name=i.created_by_name,
                    created_at=i.created_at,
                    expires_at=i.expires_at,
                )
            )
        workspaces = tuple(
            WorkspaceOut(slug=w.slug, name=w.name, role=role.value)
            for w in directory.all()
            if (role := you.role_in(w.workspace_id)) is not None
        )
        tenant_role = None if you.tenant_role is None else you.tenant_role.value
        return MembersOut(
            switches=True,
            tenant_role=tenant_role,
            workspaces=workspaces,
            people=tuple(people),
            invites=tuple(invites),
        )

    async def changed(request: Request, call: Awaitable[MemberVerdict]) -> MembersOut:
        verdict = await stored(call)
        if verdict not in {MemberVerdict.DONE, MemberVerdict.UNCHANGED}:
            status = 403 if verdict is MemberVerdict.NOT_ALLOWED else 409
            raise HTTPException(status_code=status, detail=verdict.value)
        return page(request, await stored(ready().listed(acting())))

    guarded = [Depends(refuse_foreign)]

    @app.get("/api/members")
    async def listed(request: Request) -> MembersOut:
        if members is None:
            return MembersOut(switches=False, tenant_role=None, workspaces=(), people=(), invites=())
        return page(request, await stored(members.listed(acting())))

    @app.post("/api/members/invites/options", dependencies=guarded)
    async def invite_options(request: Request, given: InviteIn) -> StepUpOptions:
        scope = scope_of(request, given.workspace)
        return StepUpOptions(options=await stored(ready().invite_options(acting(), given.role, scope)))

    @app.post("/api/members/invites", dependencies=guarded)
    async def invite(request: Request, given: SignedInviteIn) -> InviteLinkOut:
        here = ready()
        scope = scope_of(request, given.workspace)
        made = await stored(here.invite(acting(), given.role, scope, given.credential))
        if made.verdict is not MemberVerdict.DONE or made.token is None or made.expires_at is None:
            status = 403 if made.verdict is MemberVerdict.NOT_ALLOWED else 409
            raise HTTPException(status_code=status, detail=made.verdict.value)
        return InviteLinkOut(
            link=f"{here.site_origin}/invite#{made.token}",
            expires_at=made.expires_at,
            page=page(request, await stored(here.listed(acting()))),
        )

    @app.post("/api/members/invites/{invite_id}/revoke", dependencies=guarded)
    async def revoke_invite(request: Request, invite_id: UUID) -> MembersOut:
        return await changed(request, ready().revoke_invite(acting(), invite_id))

    @app.post("/api/members/{user_id}/role/options", dependencies=guarded)
    async def role_options(request: Request, user_id: UUID, given: RoleIn) -> StepUpOptions:
        scope = scope_of(request, given.workspace)
        options = await stored(ready().role_options(acting(), user_id, scope, given.role))
        return StepUpOptions(options=options)

    @app.post("/api/members/{user_id}/role", dependencies=guarded)
    async def change_role(request: Request, user_id: UUID, given: SignedRoleIn) -> MembersOut:
        scope = scope_of(request, given.workspace)
        return await changed(
            request, ready().change_role(acting(), user_id, scope, given.role, given.credential)
        )

    @app.post("/api/members/{user_id}/disable/options", dependencies=guarded)
    async def disable_options(user_id: UUID) -> StepUpOptions:
        return StepUpOptions(options=await stored(ready().disable_options(acting(), user_id)))

    @app.post("/api/members/{user_id}/disable", dependencies=guarded)
    async def disable(request: Request, user_id: UUID, signed: SignedIn) -> MembersOut:
        return await changed(request, ready().disable(acting(), user_id, signed.credential))

    @app.post("/api/invites/accept/options", dependencies=guarded)
    async def accept_options(given: AcceptStartIn) -> AcceptOptionsOut:
        return AcceptOptionsOut(options=await stored(ready().accept_options(given.token, given.display_name)))

    @app.post("/api/invites/accept", dependencies=guarded)
    async def accept(given: AcceptIn, request: Request, response: Response) -> AcceptedOut:
        user_id = await stored(ready().accept(given.token, given.credential))
        if session is None:
            return AcceptedOut(signed_in=False)
        await session.start(request, response, user_id)
        return AcceptedOut(signed_in=True)
