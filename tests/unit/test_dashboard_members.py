"""The laptop's Members wiring (ADR-042 slice 4).

The real database is behind ``Members`` in ``tests/integration/test_members.py``; here only that each
route's call reaches the laptop's ``Members`` with what the route was given, that the person acting is
passed on untouched, and that an invite's link starts at the address passkeys work at.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from uuid import UUID

from agentzaaheen.core.auth import Site
from agentzaaheen.core.policy import InviteMade, MemberList, MemberVerdict, Principal
from tests.fixtures.principals import ADMIN, OWNER
from tools.dashboard_members import LaptopMembers
from tools.dashboard_switches import LaptopSwitches

PERSON = UUID("0f0f0f0f-0000-4000-8000-0000000000ee")
EVA = UUID("00000000-0000-4000-8000-00000000e0a1")
INVITE = UUID("0f0f0f0f-0000-4000-8000-0000000000bb")


class FakeMembers:
    """Records each call and answers with something that names the call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    async def listed(self, by: Principal) -> MemberList:
        self.calls.append(("listed", (by,)))
        return MemberList(people=(), invites=(), you=by)

    async def invite_options(self, by: Principal, role: str, project_id: UUID | None) -> dict[str, Any]:
        self.calls.append(("invite_options", (by, role, project_id)))
        return {"challenge": "invite"}

    async def invite(
        self, by: Principal, role: str, project_id: UUID | None, credential: dict[str, Any] | None
    ) -> InviteMade:
        self.calls.append(("invite", (by, role, project_id, credential)))
        return InviteMade(MemberVerdict.NEEDS_PASSKEY)

    async def revoke_invite(self, by: Principal, invite_id: UUID) -> MemberVerdict:
        self.calls.append(("revoke_invite", (by, invite_id)))
        return MemberVerdict.DONE

    async def role_options(
        self, by: Principal, user_id: UUID, project_id: UUID | None, role: str | None
    ) -> dict[str, Any]:
        self.calls.append(("role_options", (by, user_id, project_id, role)))
        return {"challenge": "role"}

    async def change_role(
        self,
        by: Principal,
        user_id: UUID,
        project_id: UUID | None,
        role: str | None,
        credential: dict[str, Any] | None,
    ) -> MemberVerdict:
        self.calls.append(("change_role", (by, user_id, project_id, role, credential)))
        return MemberVerdict.LAST_OWNER

    async def disable_options(self, by: Principal, user_id: UUID) -> dict[str, Any]:
        self.calls.append(("disable_options", (by, user_id)))
        return {"challenge": "disable"}

    async def disable(self, by: Principal, user_id: UUID, credential: dict[str, Any] | None) -> MemberVerdict:
        self.calls.append(("disable", (by, user_id, credential)))
        return MemberVerdict.NOT_YOURSELF

    async def accept_options(self, token: str, display_name: str) -> dict[str, Any]:
        self.calls.append(("accept_options", (token, display_name)))
        return {"challenge": "make"}

    async def accept(self, token: str, credential: dict[str, Any]) -> UUID:
        self.calls.append(("accept", (token, credential)))
        return PERSON


class FakeSwitches:
    def __init__(self) -> None:
        self.members_now = FakeMembers()
        self.site = Site(origin="http://localhost:8765")

    async def members(self) -> FakeMembers:
        return self.members_now


def test_each_route_reaches_the_laptops_members_with_what_it_was_given() -> None:
    fake = FakeSwitches()
    laptop = LaptopMembers(cast(LaptopSwitches, fake))
    signed = {"id": "signed"}

    async def body() -> list[object]:
        return [
            (await laptop.listed(ADMIN)).you,
            await laptop.invite_options(OWNER, "admin", EVA),
            (await laptop.invite(OWNER, "member", None, None)).verdict,
            await laptop.revoke_invite(ADMIN, INVITE),
            await laptop.role_options(OWNER, PERSON, EVA, None),
            await laptop.change_role(OWNER, PERSON, None, "admin", signed),
            await laptop.disable_options(OWNER, PERSON),
            await laptop.disable(OWNER, PERSON, signed),
            await laptop.accept_options("t" * 43, "New Person"),
            await laptop.accept("t" * 43, signed),
        ]

    assert asyncio.run(body()) == [
        ADMIN,
        {"challenge": "invite"},
        MemberVerdict.NEEDS_PASSKEY,
        MemberVerdict.DONE,
        {"challenge": "role"},
        MemberVerdict.LAST_OWNER,
        {"challenge": "disable"},
        MemberVerdict.NOT_YOURSELF,
        {"challenge": "make"},
        PERSON,
    ]
    assert fake.members_now.calls == [
        ("listed", (ADMIN,)),
        ("invite_options", (OWNER, "admin", EVA)),
        ("invite", (OWNER, "member", None, None)),
        ("revoke_invite", (ADMIN, INVITE)),
        ("role_options", (OWNER, PERSON, EVA, None)),
        ("change_role", (OWNER, PERSON, None, "admin", signed)),
        ("disable_options", (OWNER, PERSON)),
        ("disable", (OWNER, PERSON, signed)),
        ("accept_options", ("t" * 43, "New Person")),
        ("accept", ("t" * 43, signed)),
    ]


def test_an_invites_link_starts_where_passkeys_work() -> None:
    assert LaptopMembers(cast(LaptopSwitches, FakeSwitches())).site_origin == "http://localhost:8765"
