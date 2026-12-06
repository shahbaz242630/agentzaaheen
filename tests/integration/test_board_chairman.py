"""The Chairman's own messages on the board, in the real database (ADR-038, F14 slice 2b).

His words pass the same leak check as an agent's; an answer stays in its conversation's channel,
takes its customer-side mark, and reopens it for agents; every message is audited.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest

from agentzaaheen.core.llm_gateway import KnownNames
from agentzaaheen.core.runner.chairman_board import ChairmanBoard, PostVerdict
from agentzaaheen.core.store import (
    AuditRows,
    Board,
    BoardChannel,
    BoardKind,
    BoardMessage,
    Database,
)
from tests.fixtures.principals import OWNER, VIEWER
from tests.integration.conftest import ScratchDb, open_db, run
from tests.integration.test_board_channels import _raw, _thread
from tests.integration.test_runner import EVA, NOW, TENANT, ZAAHEEN, Clock
from tests.integration.test_runner import _workspaces as _workspaces  # noqa: PLC0414  # the same projects

TOKEN = "ghp_" + "Q" * 36  # the shape of a GitHub token, never a real one
CHAIRMAN = OWNER.actor  # the person who posts, by id (ADR-042)


class Names:
    def __init__(self, broken: bool = False) -> None:
        self.broken = broken

    async def known_names(self) -> KnownNames:
        if self.broken:
            raise RuntimeError("the name list is unreadable")
        return KnownNames.of(["Fatima Al Mansoori"], lambda text: text.encode())


def _chairman(db: Database, clock: Clock | None = None, names: Names | None = None) -> ChairmanBoard:
    return ChairmanBoard(db, TENANT, clock or Clock(), names=names or Names())


async def _all(db: Database) -> list[BoardMessage]:
    return await Board(db.scoped(TENANT, EVA)).newest(50, now=NOW)


async def _audit(db: Database) -> list[tuple[str, str, str]]:
    rows = await AuditRows(db.scoped(TENANT)).all_rows()
    return [(r.actor, r.action, r.reason_code) for r in rows]


def test_the_chairman_starts_a_conversation_in_any_channel(test_db: ScratchDb) -> None:
    async def body() -> tuple[object, list[BoardMessage], list[tuple[str, str, str]]]:
        async with open_db(test_db.app_url) as db:
            done = await _chairman(db).post(
                EVA,
                channel=BoardChannel.BOARD,
                kind=BoardKind.REQUEST,
                body="Heads: a weekly number?",
                principal=OWNER,
            )
            return done, await _all(db), await _audit(db)

    done, (kept,), audit = run(body())
    assert done.verdict is PostVerdict.POSTED  # type: ignore[attr-defined]
    assert (kept.author, kept.run_id, kept.channel, kept.kind) == (
        CHAIRMAN,
        None,
        BoardChannel.BOARD,
        BoardKind.REQUEST,
    )
    assert (kept.is_answer, kept.customer_side) == (False, False)
    assert (CHAIRMAN, "board.message_posted", "board.posted") in audit


@pytest.mark.parametrize(
    "words", [f"the key is {TOKEN}", "write to fatima@example.com", "Fatima Al Mansoori called."]
)
def test_the_chairmans_private_words_are_never_kept(test_db: ScratchDb, words: str) -> None:
    async def body() -> tuple[object, list[BoardMessage], list[tuple[str, str, str]]]:
        async with open_db(test_db.app_url) as db:
            done = await _chairman(db).post(
                EVA, channel=BoardChannel.PROJECT, kind=BoardKind.DISCUSSION, body=words, principal=OWNER
            )
            return done, await _all(db), await _audit(db)

    done, kept, audit = run(body())
    assert done.verdict is PostVerdict.HELD_BACK  # type: ignore[attr-defined]
    assert kept == []
    assert (CHAIRMAN, "board.message_held_back", "board.held_back") in audit


def test_an_unreadable_name_list_still_checks_secrets(test_db: ScratchDb) -> None:
    async def body() -> tuple[object, object]:
        async with open_db(test_db.app_url) as db:
            chairman = _chairman(db, names=Names(broken=True))
            secret = await chairman.post(
                EVA,
                channel=BoardChannel.PROJECT,
                kind=BoardKind.DISCUSSION,
                body=f"key {TOKEN}",
                principal=OWNER,
            )
            fine = await chairman.post(
                EVA, channel=BoardChannel.PROJECT, kind=BoardKind.DISCUSSION, body="Hi.", principal=OWNER
            )
            return secret, fine

    secret, fine = run(body())
    assert secret.verdict is PostVerdict.HELD_BACK  # type: ignore[attr-defined]
    assert fine.verdict is PostVerdict.POSTED  # type: ignore[attr-defined]


def test_without_a_name_list_secrets_and_customer_details_are_still_checked(test_db: ScratchDb) -> None:
    async def body() -> tuple[object, object]:
        async with open_db(test_db.app_url) as db:
            chairman = ChairmanBoard(db, TENANT, Clock())  # the laptop has no name key today
            email = await chairman.post(
                EVA,
                channel=BoardChannel.PROJECT,
                kind=BoardKind.DISCUSSION,
                body="mail fatima@example.com",
                principal=OWNER,
            )
            named = await chairman.post(
                EVA,
                channel=BoardChannel.PROJECT,
                kind=BoardKind.DISCUSSION,
                body="Fatima Al Mansoori called.",
                principal=OWNER,
            )
            return email, named

    email, named = run(body())
    assert email.verdict is PostVerdict.HELD_BACK  # type: ignore[attr-defined]
    assert named.verdict is PostVerdict.POSTED  # type: ignore[attr-defined]  # no list: names are not known


def test_the_chairmans_answer_stays_in_its_conversation_and_reopens_it(test_db: ScratchDb) -> None:
    root = _thread(test_db.app_url, 10)  # closed to agents: 10 messages

    async def body() -> tuple[object, list[BoardMessage]]:
        async with open_db(test_db.app_url) as db:
            done = await _chairman(db, Clock()).post(
                EVA,
                channel=BoardChannel.HELP,
                kind=BoardKind.DISCUSSION,
                body="Carry on.",
                reply_to=root,
                principal=OWNER,
            )
            return done, await _all(db)

    done, messages = run(body())
    assert done.verdict is PostVerdict.POSTED  # type: ignore[attr-defined]
    answer = messages[0]
    assert (answer.author, answer.thread, answer.channel) == (CHAIRMAN, root, BoardChannel.PROJECT)
    assert not answer.thread_closed  # open to agents again
    run(_raw(test_db.app_url, thread=root, at=NOW + timedelta(minutes=1)))  # an agent may answer now


def test_an_answer_takes_its_conversations_customer_side_mark(test_db: ScratchDb) -> None:
    root = run(_raw(test_db.app_url, channel="help", customer_side=True))

    async def body() -> list[BoardMessage]:
        async with open_db(test_db.app_url) as db:
            await _chairman(db).post(
                EVA,
                channel=BoardChannel.PROJECT,
                kind=BoardKind.DISCUSSION,
                body="Thanks.",
                reply_to=root,
                principal=OWNER,
            )
            return await _all(db)

    answer = run(body())[0]
    assert (answer.channel, answer.customer_side) == (BoardChannel.HELP, True)


@pytest.mark.parametrize("where", ["another project", "nowhere"])
def test_an_answer_to_a_message_not_in_this_project_is_refused(test_db: ScratchDb, where: str) -> None:
    other = run(_raw(test_db.app_url, workspace=ZAAHEEN)) if where == "another project" else uuid4()

    async def body() -> tuple[object, list[BoardMessage]]:
        async with open_db(test_db.app_url) as db:
            done = await _chairman(db).post(
                EVA,
                channel=BoardChannel.PROJECT,
                kind=BoardKind.DISCUSSION,
                body="Hi.",
                reply_to=other,
                principal=OWNER,
            )
            return done, await _all(db)

    done, kept = run(body())
    assert done.verdict is PostVerdict.NO_SUCH_MESSAGE  # type: ignore[attr-defined]
    assert kept == []


def test_the_store_keeps_only_the_chairmans_own_messages_here(test_db: ScratchDb) -> None:
    def made(**change: object) -> BoardMessage:
        mid = uuid4()
        fields: dict[str, object] = {
            "id": mid,
            "tenant_id": TENANT,
            "project_id": EVA,
            "author": CHAIRMAN,
            "kind": BoardKind.DISCUSSION,
            "body": "Hi.",
            "posted_at": NOW,
            "thread_id": mid,
        }
        return BoardMessage.model_validate({**fields, **change})

    agent: dict[str, object] = {"author": f"agent:{uuid4()}", "role": "monitoring", "run_id": uuid4()}

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            board = Board(db.scoped(TENANT, EVA))
            with pytest.raises(ValueError, match="only a person's own"):
                await board.add(made(**agent))
            with pytest.raises(ValueError, match="own workspace"):
                await board.add(made(project_id=ZAAHEEN))
            await board.add(made())

    run(body())


def test_a_viewer_may_not_post(test_db: ScratchDb) -> None:
    async def body() -> tuple[object, list[BoardMessage], list[tuple[str, str, str]]]:
        async with open_db(test_db.app_url) as db:
            done = await _chairman(db).post(
                EVA, channel=BoardChannel.PROJECT, kind=BoardKind.DISCUSSION, body="Hi.", principal=VIEWER
            )
            return done, await _all(db), await _audit(db)

    done, kept, audit = run(body())
    assert done.verdict is PostVerdict.NOT_ALLOWED  # type: ignore[attr-defined]
    assert kept == []
    assert (VIEWER.actor, "board.message_held_back", "board.not_allowed") in audit
