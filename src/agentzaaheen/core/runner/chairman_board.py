"""The Chairman's own messages on the board (ADR-038, F14 slice 2b).

The Chairman posts from the dashboard into any channel of a project, or answers
a conversation. His words pass the same leak check as an agent's (a secret,
customer details or one of our customers' names are never kept): a channel may
be read by a Claude-based head. An answer stays in its conversation's channel
and reopens it for agents (the database counts the turn limit again from his
message). Every message, kept or held back, is logged and audited; the log
never holds the words.

The message and its audit entry name the person who wrote it, ``user:<uuid>``
(ADR-042); any member of the tenant may post (it switches nothing on), a viewer
may not.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from agentzaaheen.core.llm_gateway import KnownNames, NameSource
from agentzaaheen.core.policy import AuditDraft, AuditOutcome, Ledger, Operation, Principal, may_on_dashboard
from agentzaaheen.core.runner.leak import leak_check
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Board, BoardChannel, BoardKind, BoardMessage, Database


class PostVerdict(StrEnum):
    """What became of the Chairman's message. Safe to log and show."""

    POSTED = "board.posted"
    HELD_BACK = "board.held_back"  # it held a secret, customer details or a customer's name
    NO_SUCH_MESSAGE = "board.no_such_message"  # the conversation it answers is not in this project
    NOT_ALLOWED = "board.not_allowed"  # this person's role may not post (a viewer)


@dataclass(frozen=True)
class ChairmanPost:
    """The verdict, and the message when it was kept."""

    verdict: PostVerdict
    message: BoardMessage | None = None


class ChairmanBoard:
    """Keeps a person's own messages, after the leak check, with a log line and an audit entry."""

    def __init__(
        self,
        db: Database,
        tenant_id: UUID,
        clock: Callable[[], datetime],
        *,
        names: NameSource | None = None,
    ) -> None:
        self._db = db
        self._tenant = tenant_id
        self._clock = clock
        self._names = names
        self._ledger = Ledger(db, tenant_id)
        self._log = get_logger("agentzaaheen.board")

    async def post(  # noqa: PLR0913  # where, which channel, what kind, the words, who, what it answers
        self,
        workspace_id: UUID,
        *,
        channel: BoardChannel,
        kind: BoardKind,
        body: str,
        principal: Principal,
        reply_to: UUID | None = None,
    ) -> ChairmanPost:
        """Keep ``principal``'s message in ``channel`` (or ``reply_to``'s thread) unless it is private."""
        now = self._clock()
        if not may_on_dashboard(principal.role, Operation.POST_MESSAGE, now):
            await self._audit(
                PostVerdict.NOT_ALLOWED, workspace_id, now, {"channel": channel.value}, principal
            )
            return ChairmanPost(PostVerdict.NOT_ALLOWED)
        board = Board(self._db.scoped(self._tenant, workspace_id))
        thread: UUID | None = None
        if reply_to is not None:
            answered = await board.get(reply_to, now=now)
            if answered is None:
                return ChairmanPost(PostVerdict.NO_SUCH_MESSAGE)
            channel, thread = answered.channel, answered.thread
        if leak_check([body], await self._known_names()).hits:
            say(self._log, "board_message_by_chairman_held_back", channel=channel.value)
            await self._audit(PostVerdict.HELD_BACK, workspace_id, now, {"channel": channel.value}, principal)
            return ChairmanPost(PostVerdict.HELD_BACK)
        message_id = uuid4()
        message = BoardMessage(
            id=message_id,
            tenant_id=self._tenant,
            project_id=workspace_id,
            author=principal.actor,
            kind=kind,
            body=body,
            posted_at=now,
            channel=channel,
            thread_id=thread or message_id,
        )
        await board.add(message)
        say(self._log, "board_message_by_chairman", channel=channel.value, kind=kind.value)
        extra = {"message_id": str(message_id), "channel": channel.value, "thread_id": str(message.thread)}
        await self._audit(PostVerdict.POSTED, workspace_id, now, extra, principal)
        return ChairmanPost(PostVerdict.POSTED, message)

    async def _known_names(self) -> KnownNames | None:
        if self._names is None:
            return None
        try:
            return await self._names.known_names()
        except Exception:  # noqa: BLE001  # the other nets still run, as for agents' messages
            say(self._log, "leak_names_unreadable")
            return None

    async def _audit(  # what became of it, where, when, the details, and who
        self,
        verdict: PostVerdict,
        workspace_id: UUID,
        now: datetime,
        details: dict[str, str],
        principal: Principal,
    ) -> None:
        kept = verdict is PostVerdict.POSTED
        await self._ledger.record(
            AuditDraft(
                at=now,
                actor=principal.actor,
                action="board.message_posted" if kept else "board.message_held_back",
                outcome=AuditOutcome.ALLOW if kept else AuditOutcome.DENY,
                reason_code=verdict.value,
                correlation_id=uuid4(),
                project_id=workspace_id,
                target_ref=f"workspace:{workspace_id}",
                details=dict(details),
            )
        )
