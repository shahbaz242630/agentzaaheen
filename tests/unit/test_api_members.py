"""The Members page and the invite door over HTTP (ADR-042 slice 4), with a fake behind them.

Every signed-in route acts for the person the gate found and passes them on; workspaces are named by
address and one the person has no role in is 404; accepting an invite is open, same-origin only, and
signs the new person in. The link carries its token after ``#`` only.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentzaaheen.core.api import SamplePortfolio, create_app
from agentzaaheen.core.api.members import MembersApi
from agentzaaheen.core.api.session import COOKIE, SessionGate
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import (
    InviteCode,
    InviteMade,
    MemberList,
    MemberRole,
    MemberVerdict,
    PendingInvite,
    Person,
    Principal,
)
from agentzaaheen.core.store import StoreError, StoreErrorCode
from tests.fixtures.principals import OWNER, OWNER_ID
from tests.unit.test_api_session import NOW, OURS, Clock, FakeSignIns, sign_in

ORIGIN = "http://localhost:8765"
JOINER = UUID("0f0f0f0f-0000-4000-8000-0000000000aa")
INVITE = UUID("0f0f0f0f-0000-4000-8000-0000000000bb")
TOKEN = "A" * 43  # made up: the fake never checks it


class FakeMembers:
    """Answers like ``policy.Members``; records each call; can refuse or fail on demand."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.verdict = MemberVerdict.DONE
        self.refuse: str | None = None
        self.broken = False
        self.workspace: UUID | None = None  # a workspace id the listed person and invite are in

    @property
    def site_origin(self) -> str:
        return ORIGIN

    def _called(self, name: str, *args: object) -> None:
        if self.broken:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        if self.refuse is not None:
            raise PasskeyError(self.refuse)
        self.calls.append((name, args))

    async def listed(self, by: Principal) -> MemberList:
        if self.broken:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        roles = [MemberRole(None, "owner", NOW)]
        if self.workspace is not None:
            roles.append(MemberRole(self.workspace, "member", NOW))
        person = Person(OWNER_ID, "Owner Person", disabled=False, roles=tuple(roles))
        invite = PendingInvite(
            INVITE, "viewer", self.workspace, "Owner Person", NOW, NOW + timedelta(hours=72)
        )
        return MemberList(people=(person,), invites=(invite,), you=by)

    async def invite_options(self, by: Principal, role: str, project_id: UUID | None) -> dict[str, Any]:
        self._called("invite_options", by, role, project_id)
        return {"challenge": "invite"}

    async def invite(
        self, by: Principal, role: str, project_id: UUID | None, credential: dict[str, Any] | None
    ) -> InviteMade:
        self._called("invite", by, role, project_id, credential)
        if self.verdict is not MemberVerdict.DONE:
            return InviteMade(self.verdict)
        return InviteMade(MemberVerdict.DONE, INVITE, TOKEN, NOW + timedelta(hours=72))

    async def revoke_invite(self, by: Principal, invite_id: UUID) -> MemberVerdict:
        self._called("revoke_invite", by, invite_id)
        return self.verdict

    async def role_options(
        self, by: Principal, user_id: UUID, project_id: UUID | None, role: str | None
    ) -> dict[str, Any]:
        self._called("role_options", by, user_id, project_id, role)
        return {"challenge": "role"}

    async def change_role(
        self,
        by: Principal,
        user_id: UUID,
        project_id: UUID | None,
        role: str | None,
        credential: dict[str, Any] | None,
    ) -> MemberVerdict:
        self._called("change_role", by, user_id, project_id, role, credential)
        return self.verdict

    async def disable_options(self, by: Principal, user_id: UUID) -> dict[str, Any]:
        self._called("disable_options", by, user_id)
        return {"challenge": "disable"}

    async def disable(self, by: Principal, user_id: UUID, credential: dict[str, Any] | None) -> MemberVerdict:
        self._called("disable", by, user_id, credential)
        return self.verdict

    async def accept_options(self, token: str, display_name: str) -> dict[str, Any]:
        self._called("accept_options", token, display_name)
        return {"challenge": "make"}

    async def accept(self, token: str, credential: dict[str, Any]) -> UUID:
        self._called("accept", token, credential)
        return JOINER


class JoinerSignIns(FakeSignIns):
    """Also knows the person an invite just added, as a member of one workspace only."""

    def __init__(self, workspace: UUID | None = None) -> None:
        super().__init__()
        self.workspace = workspace

    async def principal(self, user_id: UUID) -> Principal | None:
        if user_id == JOINER and self.workspace is not None:
            return workspace_member(self.workspace)
        return await super().principal(user_id)


def workspace_member(workspace: UUID, role: str = "member") -> Principal:
    from agentzaaheen.core.policy import Role  # noqa: PLC0415

    return Principal(
        role=Role.VIEWER, user_id=JOINER, tenant_role=None, workspace_roles=((workspace, Role(role)),)
    )


def build(
    tmp_path: Path, members: MembersApi | None, *, sign_ins: FakeSignIns | None = None
) -> tuple[FastAPI, TestClient]:
    (tmp_path / "index.html").write_text("<!doctype html><title>Agent Zaaheen</title>", encoding="utf-8")
    app = create_app(
        SamplePortfolio(NOW),
        static_dir=tmp_path,
        members=members,
        session=SessionGate(sign_ins or FakeSignIns(), Clock()),
    )
    return app, TestClient(app, base_url=ORIGIN)


def workspace_id(app: FastAPI, slug: str) -> UUID:
    found = app.state.workspaces.find(slug)
    assert found is not None
    return found.workspace_id  # type: ignore[no-any-return]


def test_the_page_lists_people_with_their_roles_per_workspace_by_name(tmp_path: Path) -> None:
    members = FakeMembers()
    app, client = build(tmp_path, members)
    members.workspace = workspace_id(app, "eva")
    sign_in(client)
    page = client.get("/api/members").json()
    assert page["switches"] is True
    assert page["tenant_role"] == "owner"
    assert page["people"] == [
        {
            "ref": str(OWNER_ID),
            "name": "Owner Person",
            "disabled": False,
            "you": True,
            "roles": [
                {"workspace": None, "workspace_name": None, "role": "owner"},
                {"workspace": "eva", "workspace_name": "Eva", "role": "member"},
            ],
        }
    ]
    assert page["invites"][0]["workspace"] == "eva"
    assert "token" not in str(page)
    assert {w["slug"] for w in page["workspaces"]} >= {"eva", "zaaheen"}  # an owner: every workspace


def test_without_a_database_the_page_is_empty_and_changes_are_refused(tmp_path: Path) -> None:
    _, client = build(tmp_path, None)
    sign_in(client)
    page = client.get("/api/members").json()
    assert (page["switches"], page["people"]) == (False, [])
    refused = client.post("/api/members/invites", json={"role": "viewer"}, headers=OURS)
    assert (refused.status_code, refused.json()) == (503, {"detail": "members.read_only"})


def test_an_invite_asks_for_a_passkey_then_gives_its_link_once_with_the_token_after_the_hash(
    tmp_path: Path,
) -> None:
    members = FakeMembers()
    app, client = build(tmp_path, members)
    sign_in(client)
    options = client.post(
        "/api/members/invites/options", json={"role": "member", "workspace": "eva"}, headers=OURS
    )
    assert options.json() == {"options": {"challenge": "invite"}}
    made = client.post(
        "/api/members/invites",
        json={"role": "member", "workspace": "eva", "credential": {"id": "signed"}},
        headers=OURS,
    )
    assert made.status_code == 200
    assert made.json()["link"] == f"{ORIGIN}/invite#{TOKEN}"
    assert members.calls[-1] == ("invite", (OWNER, "member", workspace_id(app, "eva"), {"id": "signed"}))
    members.verdict = MemberVerdict.NEEDS_PASSKEY
    again = client.post("/api/members/invites", json={"role": "member"}, headers=OURS)
    assert (again.status_code, again.json()) == (409, {"detail": "members.needs_passkey"})
    members.verdict = MemberVerdict.NOT_ALLOWED
    assert client.post("/api/members/invites", json={"role": "admin"}, headers=OURS).status_code == 403


def test_an_unknown_workspace_is_not_found_and_nothing_is_asked(tmp_path: Path) -> None:
    members = FakeMembers()
    _, client = build(tmp_path, members)
    sign_in(client)
    answer = client.post(
        "/api/members/invites", json={"role": "viewer", "workspace": "nowhere"}, headers=OURS
    )
    assert (answer.status_code, answer.json()) == (404, {"detail": "workspace.not_found"})
    assert members.calls == []


@pytest.mark.parametrize(
    ("path", "body", "call"),
    [
        (f"/api/members/invites/{INVITE}/revoke", {}, ("revoke_invite", (OWNER, INVITE))),
        (f"/api/members/{JOINER}/role", {"role": None}, ("change_role", (OWNER, JOINER, None, None, None))),
        (
            f"/api/members/{JOINER}/disable",
            {"credential": {"id": "s"}},
            ("disable", (OWNER, JOINER, {"id": "s"})),
        ),
    ],
)
def test_each_change_acts_for_the_signed_in_person_and_answers_the_page(
    tmp_path: Path, path: str, body: dict[str, Any], call: tuple[str, tuple[object, ...]]
) -> None:
    members = FakeMembers()
    _, client = build(tmp_path, members)
    sign_in(client)
    answer = client.post(path, json=body, headers=OURS)
    assert answer.status_code == 200
    assert answer.json()["people"][0]["name"] == "Owner Person"
    assert members.calls == [call]


def test_the_last_owner_refusal_comes_back_as_its_own_code(tmp_path: Path) -> None:
    members = FakeMembers()
    members.verdict = MemberVerdict.LAST_OWNER
    _, client = build(tmp_path, members)
    sign_in(client)
    answer = client.post(f"/api/members/{OWNER_ID}/role", json={"role": "admin"}, headers=OURS)
    assert (answer.status_code, answer.json()) == (409, {"detail": "members.last_owner"})


def test_changes_need_our_own_page_and_a_database_that_answers(tmp_path: Path) -> None:
    members = FakeMembers()
    _, client = build(tmp_path, members)
    sign_in(client)
    foreign = client.post(
        f"/api/members/{JOINER}/disable", json={}, headers={**OURS, "Origin": "https://evil.test"}
    )
    assert foreign.status_code == 403
    members.broken = True
    down = client.get("/api/members")
    assert (down.status_code, down.json()) == (503, {"detail": "members.store_unavailable"})


def test_accepting_an_invite_is_open_signs_the_new_person_in_and_puts_them_in_their_workspace_only(
    tmp_path: Path,
) -> None:
    members = FakeMembers()
    sign_ins = JoinerSignIns()
    app, client = build(tmp_path, members, sign_ins=sign_ins)
    sign_ins.workspace = workspace_id(app, "eva")
    start = client.post(
        "/api/invites/accept/options", json={"token": TOKEN, "display_name": "New Person"}, headers=OURS
    )
    assert start.json() == {"options": {"challenge": "make"}}
    done = client.post(
        "/api/invites/accept", json={"token": TOKEN, "credential": {"id": "new"}}, headers=OURS
    )
    assert done.json() == {"signed_in": True}
    assert COOKIE in done.headers["set-cookie"]
    assert [w["id"] for w in client.get("/api/workspaces").json()] == ["eva"]


@pytest.mark.parametrize(("code", "status"), [(InviteCode.NOT_VALID, 409), (InviteCode.WAIT, 429)])
def test_a_bad_invite_gets_one_plain_answer_and_no_session(
    tmp_path: Path, code: InviteCode, status: int
) -> None:
    members = FakeMembers()
    members.refuse = code.value
    _, client = build(tmp_path, members)
    answer = client.post("/api/invites/accept", json={"token": TOKEN, "credential": {}}, headers=OURS)
    assert (answer.status_code, answer.json()) == (status, {"detail": code.value})
    assert "set-cookie" not in answer.headers


def test_accepting_needs_our_own_page(tmp_path: Path) -> None:
    members = FakeMembers()
    _, client = build(tmp_path, members)
    answer = client.post(
        "/api/invites/accept/options",
        json={"token": TOKEN, "display_name": "x"},
        headers={**OURS, "Origin": "https://evil.test"},
    )
    assert answer.status_code == 403
    assert members.calls == []


def test_the_invite_link_opens_the_page_without_a_session(tmp_path: Path) -> None:
    _, client = build(tmp_path, FakeMembers())
    page = client.get("/invite")
    assert page.status_code == 200
    assert "Agent Zaaheen" in page.text
    assert page.headers["Referrer-Policy"] == "no-referrer"


def test_the_invite_id_and_person_id_must_be_ids(tmp_path: Path) -> None:
    _, client = build(tmp_path, FakeMembers())
    sign_in(client)
    assert client.post("/api/members/not-an-id/disable", json={}, headers=OURS).status_code == 422


def test_a_workspace_member_names_only_their_workspaces_and_archived_ones_are_left_out(
    tmp_path: Path,
) -> None:
    members = FakeMembers()
    members.workspace = UUID("00000000-0000-4000-8000-0000000000ee")  # not in the server's list: archived
    sign_ins = JoinerSignIns()
    app, client = build(tmp_path, members, sign_ins=sign_ins)
    sign_ins.workspace = workspace_id(app, "eva")
    client.post("/api/invites/accept", json={"token": TOKEN, "credential": {"id": "new"}}, headers=OURS)
    page = client.get("/api/members").json()
    assert page["tenant_role"] is None
    assert page["workspaces"] == [{"slug": "eva", "name": "Eva", "role": "member"}]
    assert page["people"][0]["roles"] == [{"workspace": None, "workspace_name": None, "role": "owner"}]
    assert page["invites"] == []
    other = client.post("/api/members/invites", json={"role": "viewer", "workspace": "zaaheen"}, headers=OURS)
    assert (other.status_code, other.json()) == (404, {"detail": "workspace.not_found"})
