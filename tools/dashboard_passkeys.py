"""The "Your passkeys" routes' view of the laptop database (ADR-042 slice 3).

Each call opens the database on first use and goes to the signed-in person's
own passkeys (``policy.OwnPasskeys``); the routes pass who that person is.
"""

from __future__ import annotations

from typing import Any

from agentzaaheen.core.policy import PasskeyList, PasskeyVerdict, Principal
from tools.dashboard_switches import LaptopSwitches


class LaptopPasskeys:
    """``api.passkeys.YourPasskeys`` over the laptop database."""

    def __init__(self, switches: LaptopSwitches) -> None:
        self._switches = switches

    async def listed(self, by: Principal) -> PasskeyList:
        """``by``'s passkeys."""
        return await (await self._switches.own_passkeys()).listed(by)

    async def add_step_up_options(self, by: Principal) -> dict[str, Any]:
        """Options for the step-up that lets ``by`` add a passkey."""
        return await (await self._switches.own_passkeys()).add_step_up_options(by)

    async def add_options(self, by: Principal, credential: dict[str, Any] | None) -> dict[str, Any]:
        """Options to make the new passkey, once the step-up checks out."""
        return await (await self._switches.own_passkeys()).add_options(by, credential)

    async def add(self, by: Principal, name: str, credential: dict[str, Any]) -> PasskeyVerdict:
        """Keep the new passkey."""
        return await (await self._switches.own_passkeys()).add(by, name, credential)

    async def rename(self, by: Principal, ref: str, name: str) -> PasskeyVerdict:
        """Rename one of ``by``'s passkeys."""
        return await (await self._switches.own_passkeys()).rename(by, ref, name)

    async def remove_options(self, by: Principal, ref: str) -> dict[str, Any]:
        """Options for the step-up that removes one of ``by``'s passkeys."""
        return await (await self._switches.own_passkeys()).remove_options(by, ref)

    async def remove(self, by: Principal, ref: str, credential: dict[str, Any] | None) -> PasskeyVerdict:
        """Remove one of ``by``'s passkeys, once a different one signed for it."""
        return await (await self._switches.own_passkeys()).remove(by, ref, credential)
