"""The mailbox reader hands the names senders gave to the customer-name check (white label G24).

Only the names, only from emails read this round, and only to the hook; a hook that fails is said in
plain English and never stops reading. No hook (the check is not wired): nothing happens.
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

import pytest

from agentzaaheen.core.sdk.email import MailMessage
from tests.unit.test_runner_email_poll import WORKSPACE, _Gmail, _Store, mail, poller, run


def named(message_id: str, name: str | None) -> MailMessage:
    return mail(message_id).model_copy(update={"sender_name": name})


def made_up(n: int) -> str:
    return "Zq" + "v" * n + "ra Plimbett"  # made-up names, built at run time


def test_the_names_senders_gave_go_to_the_check_and_nowhere_else(capsys: pytest.CaptureFixture[str]) -> None:
    handed: list[tuple[UUID, list[str]]] = []

    async def seen(workspace_id: UUID, names: Sequence[str]) -> int:
        handed.append((workspace_id, list(names)))
        return len(names)

    gmail = _Gmail(messages={"m1": named("m1", made_up(1)), "m2": named("m2", None)})
    store = _Store()
    run(poller(store, gmail=gmail, sender_names=seen).round())
    assert handed == [(WORKSPACE, [made_up(1)])]
    assert made_up(1) not in capsys.readouterr().err


def test_no_names_means_no_call_and_no_hook_means_nothing() -> None:
    calls: list[object] = []

    async def seen(workspace_id: UUID, names: Sequence[str]) -> int:
        calls.append(names)
        return 0

    run(poller(_Store(), sender_names=seen).round())  # the default emails carry no name
    run(poller(_Store(), gmail=_Gmail(messages={"m1": named("m1", made_up(2))})).round())
    assert calls == []


def test_a_check_that_fails_is_said_and_reading_goes_on(capsys: pytest.CaptureFixture[str]) -> None:
    async def broken(workspace_id: UUID, names: Sequence[str]) -> int:
        raise RuntimeError("database away")

    store = _Store()
    run(poller(store, gmail=_Gmail(messages={"m1": named("m1", made_up(3))}), sender_names=broken).round())
    assert len(store.saved) == 1  # the email itself was kept
    err = capsys.readouterr().err
    assert "email_sender_names_failed" in err
    assert made_up(3) not in err
