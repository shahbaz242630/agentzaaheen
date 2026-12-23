"""The Board's approvals on the laptop database (ADR-051 slice 1). Wiring only.

- :class:`LaptopBoardData`: what the Board reads and writes when it decides a
  chain result (its switch and cap, the reviews, our customers' names, the stop
  switches, the audit log), each behind the workspace's wall.
- :class:`LaptopBoardApprovals`: a project's "Board approvals" switch for the
  dashboard's routes; switching on, a higher cap or a kind put back is signed
  with the person's own passkey, and switching on is refused while no Claude
  key is saved. It also reads the morning briefing's Board part (slice 3).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from uuid import UUID

from agentzaaheen.core.api.board_digest import BoardDigest, read_board_digest
from agentzaaheen.core.llm_gateway.route import NameSource
from agentzaaheen.core.policy import AuditDraft, Principal
from agentzaaheen.core.policy.board_approvals import BoardApprovals, BoardVerdict, BoardView
from agentzaaheen.core.store import BoardFixes, ChainReviews, WorkspaceRow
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

    async def board_fixes(self, workspace_id: UUID) -> BoardFixes:
        """The Board's own versions of a workspace's results (0079), behind its wall."""
        return BoardFixes((await self._switches.database()).scoped(LAPTOP_TENANT, workspace_id))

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

    async def control(self) -> BoardApprovals:
        """The rules of the switch (opens the database on first use)."""
        db = await self._switches.database()
        return BoardApprovals(
            db, LAPTOP_TENANT, passkeys=self._switches, key_saved=self._key_saved, clock=self._clock
        )

    async def digest(self, workspace: WorkspaceRow, since: datetime) -> BoardDigest | None:
        """What the Board did in a workspace since ``since``; ``None``: off, or nothing happened."""
        scope = (await self._switches.database()).scoped(LAPTOP_TENANT, workspace.workspace_id)
        return await read_board_digest(scope, since=since, now=self._clock())

    async def read(self, workspace_id: UUID, principal: Principal) -> BoardView:
        """The switch and the measure."""
        return await (await self.control()).read(workspace_id, principal)

    async def options(
        self,
        workspace_id: UUID,
        *,
        on: bool | None,
        daily_cap: int | None,
        kinds: Mapping[str, bool] | None,
    ) -> dict[str, object]:
        """Windows Hello options for exactly this change."""
        control = await self.control()
        return await control.options(workspace_id, on=on, daily_cap=daily_cap, kinds=kinds)

    async def change(  # noqa: PLR0913  # the workspace, each part of the change, the signature and who
        self,
        workspace_id: UUID,
        *,
        on: bool | None,
        daily_cap: int | None,
        kinds: Mapping[str, bool] | None,
        credential: dict[str, object] | None,
        principal: Principal,
    ) -> BoardVerdict:
        """Keep this change, if this person may."""
        control = await self.control()
        return await control.change(
            workspace_id, on=on, daily_cap=daily_cap, kinds=kinds, credential=credential, principal=principal
        )
