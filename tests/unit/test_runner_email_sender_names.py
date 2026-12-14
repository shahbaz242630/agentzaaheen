"""The mailbox reader hands the names senders gave to the customer-name check (white label G24).

Only the names, only from emails read this round, and only to the hook; a hook that fails is said in
plain English and never stops reading. No hook (the check is not wired): nothing happens. Only people
outside our team (14 Dec 2026): never the name on automated or list mail, nor on our own domain.
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

import pytest

from agentzaaheen.core.sdk.email import MailMessage
from tests.unit.test_runner_email_poll import WORKSPACE, _Gmail, _Ids, _Store, mail, poller, row, run


def named(message_id: str, name: str | None, **update: object) -> MailMessage:
    """An email from a person outside our team (the mailbox is on example.com), unless ``update`` says so."""
    return mail(message_id).model_copy(
        update={"sender": "someone@customer.example", "sender_name": name, **update}
    )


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


def test_only_people_outside_our_team_are_handed_over() -> None:
    handed: list[str] = []

    async def seen(workspace_id: UUID, names: Sequence[str]) -> int:
        handed.extend(names)
        return len(names)

    messages = {
        "m1": named("m1", "Octohub", sender="noreply@octohub.example"),  # a no-reply notice
        "m2": named("m2", "Acme Billing", sender="billing-noreply@acme.example"),  # -noreply ending
        "m3": named("m3", "Status Desk", auto_submitted="auto-generated"),  # automated
        "m4": named("m4", "Acme News", list_id="<news.acme.example>"),  # a mailing list
        "m5": named("m5", "Acme Offers", precedence="bulk"),  # bulk mail
        "m6": named("m6", "Ines Colleague", sender="ines@example.com"),  # our own domain
        "m7": named("m7", "Support Desk", sender="support@example.com"),  # our own mailbox
        "m8": named("m8", made_up(4)),  # a person: handed over
        "m9": named("m9", made_up(5), auto_submitted="no"),  # "no" is a person's email
        "m10": named("m10", made_up(6), list_id="<team.example.com>"),  # via a group of ours: a person
    }
    gmail = _Gmail(history=_Ids(tuple(messages), "120"), messages=dict(messages))
    run(poller(_Store(), gmail=gmail, sender_names=seen).round())
    assert sorted(handed) == sorted([made_up(4), made_up(5), made_up(6)])


def test_a_sender_at_any_of_the_tenants_mailboxes_is_never_handed_over_and_they_are_read_once_a_round() -> (
    None
):
    handed: list[str] = []

    async def seen(workspace_id: UUID, names: Sequence[str]) -> int:
        handed.extend(names)
        return len(names)

    messages = {
        "m1": named("m1", "Rafa Owner", sender="owner@gmail.com"),  # his personal mailbox, another workspace
        "m2": named("m2", made_up(7), sender="grace@gmail.com"),  # a stranger on the same public domain
    }
    store = _Store(rows=[row(), row()], ours=frozenset({"support@example.com", "owner@gmail.com"}))
    gmail = _Gmail(history=_Ids(tuple(messages), "120"), messages=dict(messages))
    run(poller(store, gmail=gmail, sender_names=seen).round())
    assert set(handed) == {made_up(7)}
    assert store.ours_read == 1  # once a round, not once a mailbox or an email


def test_when_our_own_addresses_cannot_be_read_no_name_is_learned_and_reading_goes_on(
    capsys: pytest.CaptureFixture[str],
) -> None:
    handed: list[str] = []

    async def seen(workspace_id: UUID, names: Sequence[str]) -> int:
        handed.extend(names)
        return len(names)

    store = _Store(ours_fail=True)
    run(poller(store, gmail=_Gmail(messages={"m1": named("m1", made_up(8))}), sender_names=seen).round())
    assert handed == []
    assert len(store.saved) == 1  # the email itself was kept
    assert "list our own addresses" in capsys.readouterr().err
    run(poller(_Store()).round())  # no hook: the addresses are not even read
