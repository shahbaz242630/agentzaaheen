"""The Board's approvals on the laptop database (ADR-051 slice 1). Wiring only.

- :class:`LaptopBoardData`: what the Board reads and writes when it decides a
  chain result (its switch and cap, the reviews, our customers' names, the stop
  switches, the audit log), each behind the workspace's wall.
- :class:`LaptopBoardApprovals`: a project's "Board approvals" switch for the
  dashboard's routes; switching on is signed with the person's own passkey and
  refused while no Claude key is saved.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from agentzaaheen.core.llm_gateway.route import NameSource
from agentzaaheen.core.policy import AuditDraft, Principal
from agentzaaheen.core.policy.board_approvals import BoardApprovals, BoardVerdict, BoardView
from agentzaaheen.core.store import ChainReviews
from agentzaaheen.core.store.board_settings import BoardSettingsRows
from agentzaaheen.core.store.switches import EngagedSwitch
from tools.dashboard_switches import LAPTOP_TENANT, LaptopSwitches


class LaptopBoardData:
    """The Board's reads and writes on the laptop database (``BoardData``; opens it on first use)."""

    def __init__(self, switches: LaptopSwitches) -> None:
        self._switches = switches

    async def board_settings(self, workspace_id: UUID) -> BoardSettingsRows:
        """A workspace's Board switch and records (0074), behind its wall."""
        return BoardSettingsRows((await self._switches.database()).scoped(LAPTOP_TENANT, workspace_id))

    async def chain_reviews(self, workspace_id: UUID) -> ChainReviews:
        """A workspace's chain results' reviews, behind its wall."""
        return await self._switches.chain_reviews(workspace_id)

    async def name_source(self) -> NameSource:
        """Our customers' names for the name check, read fresh."""
        return await self._switches.name_source()

    async def stop_switches(self) -> list[EngagedSwitch]:
        """Every stop switch that is on."""
        return await self._switches.stop_switches()

    async def record(self, draft: AuditDraft) -> None:
        """Append one decision to the audit log."""
        await self._switches.record(draft)


class LaptopBoardApprovals:
    """A project's Board switch in the laptop database (``BoardApprovalsApi``; opens it on first use)."""

    def __init__(self, switches: LaptopSwitches, *, clock: Callable[[], datetime]) -> None:
        self._switches = switches
        self._clock = clock

    async def _key_saved(self) -> bool:
        return (await (await self._switches.claude_key_control()).status()).saved

    async def _control(self) -> BoardApprovals:
        db = await self._switches.database()
        return BoardApprovals(
            db, LAPTOP_TENANT, passkeys=self._switches, key_saved=self._key_saved, clock=self._clock
        )

    async def read(self, workspace_id: UUID, principal: Principal) -> BoardView:
        """The switch and the measure."""
        return await (await self._control()).read(workspace_id, principal)

    async def options(self, workspace_id: UUID, *, on: bool, daily_cap: int) -> dict[str, object]:
        """Windows Hello options for exactly this switch."""
        return await (await self._control()).options(workspace_id, on=on, daily_cap=daily_cap)

    async def change(  # the workspace, the switch, the cap, the signature and who
        self,
        workspace_id: UUID,
        *,
        on: bool,
        daily_cap: int | None,
        credential: dict[str, object] | None,
        principal: Principal,
    ) -> BoardVerdict:
        """Keep this switch, if this person may."""
        control = await self._control()
        return await control.change(
            workspace_id, on=on, daily_cap=daily_cap, credential=credential, principal=principal
        )
