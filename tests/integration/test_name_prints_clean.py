"""Names that were never customers' taken off the customer-name list, in the real database (14 Dec 2026).

- The app may now delete a print (migration 0062), but only the exact ones named, made with that key, in
  its own workspace (the wall holds).
- The server's command (``tools.name_prints_clean``) finds the names given on mail no customer wrote
  (automated, list, our own domain) and our own people's names, and takes them off every project; a
  person's name stays. ``--dry-run`` changes and audits nothing; a real run is audited with counts only
  by ``system:ops-terminal``; nothing it prints or audits holds a name.

Every name is made up. No network.
"""

from __future__ import annotations

import io
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import SecretStr

from agentzaaheen.core.llm_gateway import PrintKind, prints_of
from agentzaaheen.core.policy.name_check import REMOVED, TERMINAL
from agentzaaheen.core.store import AuditRows, NamePrints, UserRows
from agentzaaheen.core.store.email import AllEmail, EmailMessages, start_in
from agentzaaheen.core.vault import NamePrinter, load_master_key
from tests.integration.conftest import ScratchDb, connect_as, open_db, run
from tests.integration.test_email_store import (
    NOW,
    OTHER_WORKSPACE,
    PROJECT,
    TENANT,
    _connect,
    _workspaces,  # noqa: F401  # the autouse fixture: both tenants' workspaces exist before each test
    message,
)
from tools import name_prints_clean as cli
from tools.name_prints import make_key

PERSON = "Grace Example"
MEMBER = "Rafa Owner"
PERSONAL = "Rafa Personal"  # the owner writing from his personal mailbox, connected in another project
LEARNED = ["Octohub", "Acme Alerts", "Ines Colleague", PERSON, MEMBER, PERSONAL]
Pairs = set[tuple[str, bytes]]


@pytest.fixture
def printer(tmp_path: Path) -> NamePrinter:
    assert make_key(tmp_path / "names.key")
    return NamePrinter(load_master_key(tmp_path / "names.key"))


def _all(names: list[str], printer: NamePrinter) -> Pairs:
    return {(p.kind.value, p.print) for p in prints_of(names, printer)}


def _whole(names: list[str], printer: NamePrinter) -> Pairs:
    return {(p.kind.value, p.print) for p in prints_of(names, printer) if p.kind is not PrintKind.FIRST}


async def _held(url: str, workspace: UUID, key_id: str) -> Pairs:
    conn = await connect_as(url, TENANT, workspace)
    try:
        rows = await conn.fetch(
            "SELECT kind, print FROM agentzaaheen.customer_name_prints WHERE key_id = $1", key_id
        )
    finally:
        await conn.close()
    return {(r["kind"], bytes(r["print"])) for r in rows}


def test_only_the_named_prints_of_this_key_and_this_workspace_are_removed(
    test_db: ScratchDb, printer: NamePrinter
) -> None:
    async def body() -> None:
        url = test_db.app_url
        async with open_db(url) as db:
            here = NamePrints(db.scoped(TENANT, PROJECT))
            there = NamePrints(db.scoped(TENANT, OTHER_WORKSPACE))
            names = _all(["Octohub", PERSON], printer)
            for rows in (here, there):
                await rows.add(names, key_id=printer.key_id, at=NOW)
                await rows.add(names, key_id="an-older-key", at=NOW)
            octohub = _all(["Octohub"], printer)
            assert await here.held(octohub, key_id=printer.key_id) == 1
            assert await here.remove(octohub, key_id=printer.key_id) == 1
            assert await here.remove(octohub, key_id=printer.key_id) == 0  # already gone
            assert await here.held(octohub, key_id=printer.key_id) == 0
            with pytest.raises(ValueError, match="full, first or single"):
                await here.remove({("other", bytes(32))}, key_id=printer.key_id)
        assert await _held(url, PROJECT, printer.key_id) == _all([PERSON], printer)
        assert await _held(url, PROJECT, "an-older-key") == names  # another key's: untouched
        assert await _held(url, OTHER_WORKSPACE, printer.key_id) == names  # behind its own wall

    run(body())


def test_the_server_command_removes_names_no_customer_gave_and_keeps_a_persons(
    test_db: ScratchDb, tmp_path: Path, printer: NamePrinter, capsys: pytest.CaptureFixture[str]
) -> None:
    url = test_db.app_url

    async def setup() -> None:
        async with open_db(url) as db:
            await _connect(db)  # the mailbox support@example.com
            other = db.scoped(TENANT, OTHER_WORKSPACE)  # his personal mailbox, in the other project
            async with other.write("mailbox") as conn:
                await start_in(conn, other, "gmail", address="rafa@gmail.com", since=NOW, history_id="1")
            assert await AllEmail(db.scoped(TENANT)).addresses() == {"support@example.com", "rafa@gmail.com"}
            emails = [
                message("m1", sender="noreply@octohub.example", sender_name="Octohub", list_id=None),
                message(
                    "m2", sender="news@acme.example", sender_name="Acme Alerts", list_id="<news.acme.example>"
                ),
                message(
                    "m3", sender="ines@example.com", sender_name="Ines Colleague", list_id=None
                ),  # our domain
                message("m4", sender="grace@client.example", sender_name=PERSON, list_id=None),  # a person
                message("m5", sender="no-reply@billing.example", sender_name=PERSON, list_id=None),
                message("m6", sender="rafa@gmail.com", sender_name=PERSONAL, list_id=None),
            ]
            await EmailMessages(db.scoped(TENANT, PROJECT)).save_poll(
                "gmail", emails, history_id=None, code="email.read_ok", at=NOW, audit=None
            )
            await UserRows(db.scoped(TENANT)).add_owner(
                UUID("0f0f0f0f-0000-4000-8000-00000000c1ea"), MEMBER, by="system:test", at=NOW
            )
            for workspace in (PROJECT, OTHER_WORKSPACE):  # learned before the reader left them out
                await NamePrints(db.scoped(TENANT, workspace)).add(
                    _all(LEARNED, printer), key_id=printer.key_id, at=NOW
                )

    async def state() -> tuple[Pairs, Pairs, list[str], list[str]]:
        async with open_db(url) as db:
            rows = [r for r in await AuditRows(db.scoped(TENANT)).all_rows() if r.action == REMOVED]
        here = await _held(url, PROJECT, printer.key_id)
        there = await _held(url, OTHER_WORKSPACE, printer.key_id)
        return here, there, [repr(r.details) for r in rows], [r.actor for r in rows]

    async def prepared() -> SecretStr:
        return SecretStr(url)

    run(setup())
    key = ["--names-key", str(tmp_path / "names.key")]
    every = _all(LEARNED, printer)
    assert cli.main(["--automated-senders", "--dry-run", *key], prepare=prepared, tenant=TENANT) == 0
    shown = capsys.readouterr().out
    assert run(state()) == (every, every, [], [])  # a dry run changes and audits nothing
    assert "would go" in shown
    assert "would be removed (dry run: nothing changed) across 2 project(s)" in shown

    assert cli.main(["--automated-senders", *key], prepare=prepared, tenant=TENANT) == 0
    shown += capsys.readouterr().out
    here, there, details, actors = run(state())
    # Where the emails are, only the person's name stays (with every first-word hint, which alone never
    # matches); the other project kept no emails, so only our own person's name went there.
    assert here == every - _whole(["Octohub", "Acme Alerts", "Ines Colleague", MEMBER, PERSONAL], printer)
    assert there == every - _whole([MEMBER], printer)
    assert len(details) == 2
    assert set(actors) == {TERMINAL}
    assert "'removed': 5" in "".join(details)

    stdin = io.StringIO("Octohub\nAcme Alerts\n\n")
    assert cli.main(["--names-from-stdin", *key], prepare=prepared, tenant=TENANT, stdin=stdin) == 0
    shown += capsys.readouterr().out
    here_after, there, details, _ = run(state())
    assert here_after == here  # nothing more to take there
    assert there == every - _whole([MEMBER, "Octohub", "Acme Alerts"], printer)
    for name in LEARNED:
        assert name not in shown
        assert name not in "".join(details)
