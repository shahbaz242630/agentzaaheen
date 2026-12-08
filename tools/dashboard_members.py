"""The Members page's and the invite door's view of the laptop database (ADR-042 slice 4).

Each call opens the database on first use and goes to ``policy.Members``; the
routes pass who is acting. An invite's link starts at the address the
dashboard is opened at (the passkeys' own origin), until a site address can be
set (ADR-042 slice 5).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agentzaaheen.core.policy import InviteMade, MemberList, MemberVerdict, Principal
from tools.dashboard_switches import LaptopSwitches


class LaptopMembers:
    """``api.members.MembersApi`` over the laptop database."""

    def __init__(self, switches: LaptopSwitches) -> None:
        self._switches = switches

    @property
    def site_origin(self) -> str:
        """Where the dashboard is opened: the start of every invite's link."""
        return self._switches.site.origin

    async def listed(self, by: Principal) -> MemberList:
        """The people and invites ``by`` may see."""
        return await (await self._switches.members()).listed(by)

    async def invite_options(self, by: Principal, role: str, project_id: UUID | None) -> dict[str, Any]:
        """Options for the step-up that makes exactly this invite."""
        return await (await self._switches.members()).invite_options(by, role, project_id)

    async def invite(
        self, by: Principal, role: str, project_id: UUID | None, credential: dict[str, Any] | None
    ) -> InviteMade:
        """Make the invite once signed."""
        return await (await self._switches.members()).invite(by, role, project_id, credential)

    async def revoke_invite(self, by: Principal, invite_id: UUID) -> MemberVerdict:
        """Revoke a pending invite."""
        return await (await self._switches.members()).revoke_invite(by, invite_id)

    async def role_options(
        self, by: Principal, user_id: UUID, project_id: UUID | None, role: str | None
    ) -> dict[str, Any]:
        """Options for the step-up that changes exactly this role."""
        return await (await self._switches.members()).role_options(by, user_id, project_id, role)

    async def change_role(
        self,
        by: Principal,
        user_id: UUID,
        project_id: UUID | None,
        role: str | None,
        credential: dict[str, Any] | None,
    ) -> MemberVerdict:
        """Change one person's role in one scope."""
        return await (await self._switches.members()).change_role(by, user_id, project_id, role, credential)

    async def disable_options(self, by: Principal, user_id: UUID) -> dict[str, Any]:
        """Options for the step-up that disables exactly this person."""
        return await (await self._switches.members()).disable_options(by, user_id)

    async def disable(self, by: Principal, user_id: UUID, credential: dict[str, Any] | None) -> MemberVerdict:
        """Disable one person for good."""
        return await (await self._switches.members()).disable(by, user_id, credential)

    async def accept_options(self, token: str, display_name: str) -> dict[str, Any]:
        """Options to make the new person's passkey, if the token names a good invite."""
        return await (await self._switches.members()).accept_options(token, display_name)

    async def accept(self, token: str, credential: dict[str, Any]) -> UUID:
        """Use the invite; the new person's id."""
        return await (await self._switches.members()).accept(token, credential)
