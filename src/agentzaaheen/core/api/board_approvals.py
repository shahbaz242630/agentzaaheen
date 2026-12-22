"""A project's "Board approvals" switch on the dashboard (ADR-051 slice 1, ADR-SEC-023).

Every route sits behind the workspace door (``/api/workspaces/{slug}/...``) and
names the person acting, so every one is a POST:

- ``.../board-approvals/read``: the switch (on or off), its daily cap and how
  many results the Board accepted today, whether a Claude key is saved, what
  this person may do with it, and this week's measure: decision points closed
  by the Board and by people, what waits now, and the share closed without a
  person; email replies decided by people on their own line;
- ``.../board-approvals/options``: Windows Hello options to sign exactly one
  switch and cap here (switching on, or a higher cap);
- ``.../board-approvals``: a change. Switching on or raising the cap is the
  owner's, with their passkey (``board.needs_passkey`` until it is signed),
  and refused while no Claude key is saved; switching off or lowering the cap
  is an admin's or the owner's, at once. Any refusal is a 409 with its code.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.api.principal import acting
from agentzaaheen.core.api.workspaces import InWorkspace
from agentzaaheen.core.auth import PasskeyError
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.board_approvals import BoardVerdict, BoardView
from agentzaaheen.core.store import StoreError, WorkspaceRow

_OK = frozenset({BoardVerdict.SAVED, BoardVerdict.UNCHANGED})


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SwitchIn(_View):
    """The switch a person wants, and the daily cap (unchanged when left out)."""

    on: bool
    daily_cap: int | None = None  # checked by the policy (0 to MAX_DAILY_CAP): a refusal says board.bad_cap


class ChangeIn(SwitchIn):
    """A change, with Windows Hello's signed answer when it switches on or raises the cap."""

    credential: dict[str, Any] | None = None


class WeekOut(_View):
    """This week's decision points: closed by the Board, by people, and what waits now."""

    since: datetime
    by_board: int = Field(ge=0)
    by_people: int = Field(ge=0)
    waiting: int = Field(ge=0)
    share_without_person: float | None = Field(default=None, ge=0, le=1)
    email_replies_by_people: int = Field(ge=0)


class BoardApprovalsOut(_View):
    """The switch as the page shows it."""

    on: bool
    daily_cap: int
    accepted_today: int = Field(ge=0)  # its decisions today: accepted, and each one sent back
    claude_key: bool
    may_switch_on: bool
    may_switch_off: bool
    changed_at: datetime | None
    week: WeekOut


class StepUpOptionsOut(_View):
    """WebAuthn options for signing exactly one switch."""

    options: dict[str, Any]


class BoardApprovalsApi(Protocol):
    """The switch's rules (``policy.BoardApprovals`` in real use)."""

    async def read(self, workspace_id: UUID, principal: Principal) -> BoardView:
        """The switch and the measure."""
        ...

    async def options(self, workspace_id: UUID, *, on: bool, daily_cap: int) -> dict[str, object]:
        """Windows Hello options for exactly this switch."""
        ...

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
        ...


def board_out(view: BoardView) -> BoardApprovalsOut:
    """The switch and the measure as the page shows them."""
    week = view.week
    return BoardApprovalsOut(
        on=view.settings.on,
        daily_cap=view.settings.daily_cap,
        accepted_today=view.accepted_today,
        claude_key=view.claude_key,
        may_switch_on=view.may_switch_on,
        may_switch_off=view.may_switch_off,
        changed_at=view.settings.changed_at,
        week=WeekOut(
            since=view.week_since,
            by_board=week.by_board,
            by_people=week.by_people,
            waiting=week.waiting,
            share_without_person=week.share_without_person,
            email_replies_by_people=week.email_replies,
        ),
    )


def board_approval_routes(
    app: FastAPI, board: BoardApprovalsApi | None, refuse_foreign: Callable[..., Any]
) -> None:
    """The Board switch's routes, every one behind the workspace door."""

    def ready() -> BoardApprovalsApi:
        if board is None:
            raise HTTPException(status_code=503, detail="board.read_only")
        return board

    async def stored[T](call: Awaitable[T]) -> T:
        try:
            return await call
        except StoreError:
            raise HTTPException(status_code=503, detail="board.store_unavailable") from None
        except PasskeyError as exc:
            raise HTTPException(status_code=409, detail=exc.code) from None

    async def shown(workspace: WorkspaceRow) -> BoardApprovalsOut:
        return board_out(await stored(ready().read(workspace.workspace_id, acting())))

    @app.post("/api/workspaces/{slug}/board-approvals/read", dependencies=[Depends(refuse_foreign)])
    async def read_board_approvals(workspace: InWorkspace) -> BoardApprovalsOut:
        return await shown(workspace)

    @app.post("/api/workspaces/{slug}/board-approvals/options", dependencies=[Depends(refuse_foreign)])
    async def board_approvals_options(workspace: InWorkspace, wanted: SwitchIn) -> StepUpOptionsOut:
        view = await stored(ready().read(workspace.workspace_id, acting()))
        cap = view.settings.daily_cap if wanted.daily_cap is None else wanted.daily_cap
        options = await stored(ready().options(workspace.workspace_id, on=wanted.on, daily_cap=cap))
        return StepUpOptionsOut(options=options)

    @app.post("/api/workspaces/{slug}/board-approvals", dependencies=[Depends(refuse_foreign)])
    async def change_board_approvals(workspace: InWorkspace, change: ChangeIn) -> BoardApprovalsOut:
        verdict = await stored(
            ready().change(
                workspace.workspace_id,
                on=change.on,
                daily_cap=change.daily_cap,
                credential=change.credential,
                principal=acting(),
            )
        )
        if verdict not in _OK:
            raise HTTPException(status_code=409, detail=verdict.value)
        return await shown(workspace)


__all__ = [
    "BoardApprovalsApi",
    "BoardApprovalsOut",
    "ChangeIn",
    "SwitchIn",
    "WeekOut",
    "board_approval_routes",
    "board_out",
]
