"""Workspace-scoped roles at the door, walked over every route (ADR-042 slice 4).

A workspace a person has no role in does not exist for them: it is not listed and every one of its routes
answers 404, exactly like an unknown address. Inside a workspace a person acts with the higher of their
tenant role and their role there. A person with workspace roles only reaches no tenant-wide route but their
own account and the Members page. The walks below go over the app's real route list, so a new route that
names a workspace without the door, or a new tenant-wide route, is caught here.
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.session import ANY_MEMBER_ROUTES, NOT_HERE, OPEN_ROUTES, SessionGate
from agentzaaheen.core.api.workspaces import InWorkspace, uses_door
from agentzaaheen.core.policy import Principal, Role
from tests.unit.test_api_session import ACTIVE, NOW, Clock, FakeSignIns, filled, sign_in

PERSON = UUID("0f0f0f0f-0000-4000-8000-0000000000cc")
WHO = "/api/workspaces/{slug}/test-whoami"


class ScopedSignIns(FakeSignIns):
    """Signs ``PERSON`` in with whatever principal the test sets."""

    def __init__(self) -> None:
        super().__init__()
        self.person: Principal | None = None

    async def sign_in(self, credential: dict[str, object]) -> UUID | None:
        return PERSON if self.person is not None else await super().sign_in(credential)

    async def principal(self, user_id: UUID) -> Principal | None:
        return self.person if user_id == PERSON else await super().principal(user_id)


def build(tmp_path: Path, sign_ins: FakeSignIns) -> tuple[FastAPI, TestClient]:
    # No page files: a route added after them would sit behind their catch-all.
    del tmp_path
    app = create_app(SamplePortfolio(NOW), session=SessionGate(sign_ins, Clock()))

    @app.get(WHO)
    async def whoami(workspace: InWorkspace) -> dict[str, str]:
        return {"role": acting().role.value, "workspace": workspace.slug}

    return app, TestClient(app, base_url="http://localhost:8765")


def ws(app: FastAPI, slug: str) -> UUID:
    found = app.state.workspaces.find(slug)
    assert found is not None
    return found.workspace_id  # type: ignore[no-any-return]


def person(*roles: tuple[UUID, Role], tenant: Role | None = None) -> Principal:
    return Principal(role=tenant or Role.VIEWER, user_id=PERSON, tenant_role=tenant, workspace_roles=roles)


def _api_routes(app: FastAPI) -> list[tuple[str, APIRoute]]:
    return [
        (method, route)
        for route in app.routes
        if isinstance(route, APIRoute) and route.path.startswith("/api/")
        for method in sorted(route.methods or ())
    ]


def test_every_route_that_names_a_workspace_goes_through_the_door(tmp_path: Path) -> None:
    app, _ = build(tmp_path, FakeSignIns())
    naming = [
        r for _, r in _api_routes(app) if "{slug}" in r.path and not r.path.startswith("/api/archived/")
    ]
    assert len(naming) > 40
    assert [r.path for r in naming if not uses_door(r)] == []
    # Archived workspaces have their own door and are tenant-wide work (restore, erase): never a member's.
    assert not any(path.startswith("/api/archived/") for _, path in ANY_MEMBER_ROUTES)


def test_a_workspace_without_a_role_is_not_listed_and_every_one_of_its_routes_is_not_found(
    tmp_path: Path,
) -> None:
    sign_ins = ScopedSignIns()
    app, client = build(tmp_path, sign_ins)
    sign_ins.person = person((ws(app, "eva"), Role.MEMBER))
    sign_in(client)
    assert [w["id"] for w in client.get("/api/workspaces").json()] == ["eva"]
    checked = 0
    for method, route in _api_routes(app):
        if not uses_door(route) or (method, route.path) in OPEN_ROUTES:
            continue
        answer = client.request(method, filled(route.path), json={}, headers=ACTIVE)  # "zaaheen": not theirs
        assert (answer.status_code, answer.json()) == (404, {"detail": "workspace.not_found"}), route.path
        checked += 1
    assert checked > 40


def test_a_person_with_workspace_roles_only_reaches_no_tenant_wide_route(tmp_path: Path) -> None:
    sign_ins = ScopedSignIns()
    app, client = build(tmp_path, sign_ins)
    sign_ins.person = person((ws(app, "zaaheen"), Role.ADMIN))
    sign_in(client)
    checked = 0
    for method, route in _api_routes(app):
        key = (method, route.path)
        if uses_door(route) or key in OPEN_ROUTES or key in ANY_MEMBER_ROUTES:
            continue
        answer = client.request(method, filled(route.path), json={}, headers=ACTIVE)
        assert (answer.status_code, answer.json()) == (404, {"detail": NOT_HERE}), route.path
        checked += 1
    assert checked > 30
    assert client.get("/api/passkeys").status_code == 200  # their own account stays theirs


def test_the_members_page_and_own_account_routes_exist(tmp_path: Path) -> None:
    app, _ = build(tmp_path, FakeSignIns())
    paths = {(method, route.path) for method, route in _api_routes(app)}
    assert paths >= ANY_MEMBER_ROUTES  # no stale entry that would open a route nobody meant


@pytest.mark.parametrize(
    ("tenant", "there", "acts_as"),
    [
        (None, Role.MEMBER, "member"),
        (Role.VIEWER, Role.ADMIN, "admin"),  # the workspace role is higher
        (Role.ADMIN, Role.VIEWER, "admin"),  # the tenant role is higher
        (Role.OWNER, None, "owner"),  # a tenant role reaches every workspace
    ],
)
def test_inside_a_workspace_a_person_acts_with_the_higher_of_their_two_roles(
    tmp_path: Path, tenant: Role | None, there: Role | None, acts_as: str
) -> None:
    sign_ins = ScopedSignIns()
    app, client = build(tmp_path, sign_ins)
    roles = () if there is None else ((ws(app, "eva"), there),)
    sign_ins.person = person(*roles, tenant=tenant)
    sign_in(client)
    answer = client.get("/api/workspaces/eva/test-whoami")
    assert answer.json() == {"role": acts_as, "workspace": "eva"}


def test_the_owner_still_sees_every_workspace(tmp_path: Path) -> None:
    sign_ins = FakeSignIns()
    _, client = build(tmp_path, sign_ins)
    sign_in(client)
    assert len(client.get("/api/workspaces").json()) == 5
    assert client.get("/api/workspaces/zaaheen/test-whoami").json()["role"] == "owner"


def test_a_principal_knows_its_role_per_scope() -> None:
    eva, other = UUID(int=1), UUID(int=2)
    p = person((eva, Role.ADMIN))
    assert (p.role_in(None), p.role_in(eva), p.role_in(other)) == (None, Role.ADMIN, None)
    assert (p.sees(eva), p.sees(other)) == (True, False)
    assert p.in_workspace(eva).role is Role.ADMIN
    assert p.in_workspace(eva).tenant_role is None  # still no tenant role inside
    with pytest.raises(ValueError, match="no role"):
        p.in_workspace(other)
    tenant_wide = Principal(role=Role.MEMBER, user_id=PERSON)
    assert tenant_wide.tenant_role is Role.MEMBER  # as before workspace roles: role is the tenant role
    assert tenant_wide.sees(other)
    system = Principal.system(Role.AI_OPERATOR)
    assert (system.role_in(None), system.sees(eva), system.in_workspace(eva)) == (None, True, system)
    with pytest.raises(ValueError, match="workspace role"):
        person((eva, Role.OWNER))
