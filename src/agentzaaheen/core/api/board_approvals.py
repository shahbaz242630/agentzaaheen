"""A project's "Board approvals" switch on the dashboard (ADR-051 slice 1, ADR-SEC-023).

Every route sits behind the workspace door (``/api/workspaces/{slug}/...``) and
names the person acting, so every one is a POST:

- ``.../board-approvals/read``: the switch (on or off), its daily cap and how
  many results the Board accepted today, each kind of work on the code's list
  and whether the Board may decide it here, whether a Claude key is saved, what
  this person may do with it, and this week's measure: decision points closed
  by the Board and by people, what waits now, and the share closed without a
  person; email replies decided by people on their own line;
- ``.../board-approvals/options``: Windows Hello options to sign exactly one
  change here (switching on, a higher cap, a kind put back);
- ``.../board-approvals``: a change of the switch, the cap or the kinds; what it
  leaves out stays. Switching on, raising the cap or putting a kind back is the
  owner's, with their passkey (``board.needs_passkey`` until it is signed), and
  switching on is refused while no Claude key is saved; switching off, lowering
  the cap or taking a kind off is an admin's or the owner's, at once. A kind not
  on the code's list is refused. Any refusal is a 409 with its code.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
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
from agentzaaheen.core.policy.board_list import BOARD_LIST
from agentzaaheen.core.store import StoreError, WorkspaceRow

_OK = frozenset({BoardVerdict.SAVED, BoardVerdict.UNCHANGED})


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SwitchIn(_View):
    """What a person wants changed: the switch, the daily cap, kinds of work. Left out: unchanged."""

    on: bool | None = None
    daily_cap: int | None = None  # checked by the policy (0 to MAX_DAILY_CAP): a refusal says board.bad_cap
    # Whether the Board may decide each kind named; checked by the policy: a refusal says board.unknown_kind.
    kinds: dict[str, bool] | None = Field(default=None, max_length=20)


class ChangeIn(SwitchIn):
    """A change, with Windows Hello's signed answer when it needs the passkey."""

    credential: dict[str, Any] | None = None


class WeekOut(_View):
    """This week's decision points: closed by the Board, by people, and what waits now."""

    since: datetime
    by_board: int = Field(ge=0)
    by_people: int = Field(ge=0)
    waiting: int = Field(ge=0)
    share_without_person: float | None = Field(default=None, ge=0, le=1)
    email_replies_by_people: int = Field(ge=0)


class KindOut(_View):
    """A kind of work on the code's list, and whether the Board may decide it here."""

    kind: str
    on: bool


class BoardApprovalsOut(_View):
    """The switch as the page shows it."""

    on: bool
    daily_cap: int
    accepted_today: int = Field(ge=0)  # its decisions today: accepted, and each one sent back
    claude_key: bool
    may_switch_on: bool
    may_switch_off: bool
    may_raise_cap: bool
    may_lower_cap: bool
    kinds: tuple[KindOut, ...]
    may_put_kind_back: bool
    may_take_kind_off: bool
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

    async def options(
        self,
        workspace_id: UUID,
        *,
        on: bool | None,
        daily_cap: int | None,
        kinds: Mapping[str, bool] | None,
    ) -> dict[str, object]:
        """Windows Hello options for exactly this change."""
        ...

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
        may_raise_cap=view.may_raise_cap,
        may_lower_cap=view.may_lower_cap,
        kinds=tuple(KindOut(kind=k.value, on=k.value not in view.settings.kinds_off) for k in BOARD_LIST),
        may_put_kind_back=view.may_put_kind_back,
        may_take_kind_off=view.may_take_kind_off,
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
        options = await stored(
            ready().options(
                workspace.workspace_id, on=wanted.on, daily_cap=wanted.daily_cap, kinds=wanted.kinds
            )
        )
        return StepUpOptionsOut(options=options)

    @app.post("/api/workspaces/{slug}/board-approvals", dependencies=[Depends(refuse_foreign)])
    async def change_board_approvals(workspace: InWorkspace, change: ChangeIn) -> BoardApprovalsOut:
        verdict = await stored(
            ready().change(
                workspace.workspace_id,
                on=change.on,
                daily_cap=change.daily_cap,
                kinds=change.kinds,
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
    "KindOut",
    "SwitchIn",
    "WeekOut",
    "board_approval_routes",
    "board_out",
]
