"""The page is told who wrote each board message: an agent, the Chairman or the Secretary (F14 slice 3)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from agentzaaheen.core.api.board import _out
from agentzaaheen.core.store import LEGACY_PERSON, SECRETARY, BoardChannel, BoardKind, BoardMessage
from tests.fixtures.principals import OWNER

AT = datetime(2026, 10, 26, 1, 0, tzinfo=UTC)


def _message(author: str, **more: object) -> BoardMessage:
    return BoardMessage.model_validate(
        {
            "id": uuid4(),
            "tenant_id": uuid4(),
            "project_id": uuid4(),
            "author": author,
            "kind": BoardKind.DISCUSSION,
            "body": "Words.",
            "posted_at": AT,
            "channel": BoardChannel.BOARD,
            **more,
        }
    )


def test_each_author_is_named_for_the_page() -> None:
    agent = _message(f"agent:{uuid4()}", role="cpo", run_id=uuid4())
    assert _out(agent).author == "agent"
    assert _out(_message(OWNER.actor)).author == "chairman"  # a person by id (ADR-042)
    assert _out(_message(LEGACY_PERSON)).author == "chairman"  # an old row keeps user:chairman
    minutes = _out(_message(SECRETARY))
    assert (minutes.author, minutes.role, minutes.answers) == ("secretary", None, False)
