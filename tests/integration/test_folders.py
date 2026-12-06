"""Laptop folders against the real database and a real folder (ADR-040, ADR-SEC-012, F18 slice 1b).

The walls keep a folder in its workspace; the database refuses Cloud (not
built yet) and any change to the "what left" record; picking, Local only and
unblocking each need Windows Hello for exactly that change (a signature for another
folder, setting or file does nothing); the audit never holds a path or a file name;
the index job reads only through the bridge (a blocked or secret file is never
indexed, a folder set to Off keeps no words); search shows lines from readable files only.
"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import pytest
from fastapi import HTTPException

from agentzaaheen.core.api.folders import (
    LaptopFolders,
    PickIn,
    RefusedError,
    SignedPickIn,
    SignedSettingIn,
    SignedUnblockIn,
    UnblockIn,
)
from agentzaaheen.core.bridge import BridgeCode
from agentzaaheen.core.policy import Principal
from agentzaaheen.core.policy.folders import FolderControl, FolderVerdict
from agentzaaheen.core.store import AuditRows, Database, LeftLaptop, LocalFolders, WorkspaceRow
from tests.fixtures.principals import MEMBER, OWNER, VIEWER
from tests.integration.conftest import ScratchDb, connect_as, open_db, run
from tests.integration.test_runner import EVA, NOW, TENANT, ZAAHEEN, Clock
from tests.integration.test_runner import _workspaces as _workspaces  # noqa: PLC0414  # the same projects
from tools import dashboard_folders
from tools.dashboard_folders import FolderIndex

pytestmark = pytest.mark.usefixtures("acting_owner")  # dashboard parts called outside a request

EVA_ROW = WorkspaceRow(workspace_id=EVA, slug="eva", name="Eva")
ZAAHEEN_ROW = WorkspaceRow(workspace_id=ZAAHEEN, slug="zaaheen", name="Zaaheen")
KEY = "ghp_" + "Q" * 36  # the shape of a GitHub token, never a real one


class Hello:
    """A stand-in for Windows Hello: an answer signs exactly the purpose it names."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def step_up_options(self, purpose: str) -> dict[str, object]:
        self.asked.append(purpose)
        return {"challenge": purpose}

    async def step_up(self, purpose: str, answer: dict[str, object], *, by: Principal) -> datetime | None:
        return NOW if answer.get("signs") == purpose else None


def _folder(tmp_path: Path) -> Path:
    """A real project folder: two readable notes, a blocked key file, a secret inside a note, a sub-folder."""
    root = tmp_path / "project"
    (root / "docs").mkdir(parents=True)
    (root / "notes.md").write_text("The launch plan for the orchid release.\nOther line.\n", encoding="utf-8")
    (root / "docs" / "guide.txt").write_text("How the orchid garden grows.\n", encoding="utf-8")
    (root / ".env").write_text(f"GITHUB_TOKEN={KEY} orchid\n", encoding="utf-8")
    (root / "leak.md").write_text(f"orchid token {KEY}\n", encoding="utf-8")
    (root / "old.bak").write_text("orchid backup, blocked by its name only\n", encoding="utf-8")
    return root


def _laptop(db: Database, tmp_path: Path, hello: Hello) -> tuple[LaptopFolders, FolderControl]:
    control = FolderControl(db, TENANT, hello, Clock())

    async def opened() -> FolderControl:
        return control

    home = tmp_path / "home"  # not the folder's parent: a home folder (or above it) is refused
    return LaptopFolders(opened, home=home, env={}), control


async def _signed_pick(
    laptop: LaptopFolders, hello: Hello, root: Path, workspace: WorkspaceRow = EVA_ROW
) -> UUID:
    await laptop.pick_options(workspace, PickIn(path=str(root)))
    picked = await laptop.pick(workspace, SignedPickIn(path=str(root), credential={"signs": hello.asked[-1]}))
    return picked.id


async def _audit(db: Database) -> list[tuple[str, str, str, str]]:
    rows = await AuditRows(db.scoped(TENANT)).all_rows()
    return [(r.action, r.reason_code, r.target_ref or "", str(r.details)) for r in rows]


# ---- picking, with Windows Hello


def test_a_folder_is_picked_only_with_a_signature_for_exactly_it(test_db: ScratchDb, tmp_path: Path) -> None:
    root = _folder(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    hello = Hello()

    async def body() -> tuple[list[str], int, list[tuple[str, str, str, str]]]:
        async with open_db(test_db.app_url) as db:
            laptop, control = _laptop(db, tmp_path, hello)
            codes = []
            for credential in (None, {"signs": "step:something-else"}):
                try:
                    await laptop.pick(EVA_ROW, SignedPickIn(path=str(root), credential=credential))
                except HTTPException as exc:
                    codes.append(str(exc.detail))
            await laptop.pick_options(EVA_ROW, PickIn(path=str(other)))  # signs the other folder
            try:
                await laptop.pick(
                    EVA_ROW, SignedPickIn(path=str(root), credential={"signs": hello.asked[-1]})
                )
            except HTTPException as exc:
                codes.append(str(exc.detail))
            await _signed_pick(laptop, hello, root)
            return codes, len(await control.folders(EVA_ROW)), await _audit(db)

    codes, kept, audit = run(body())
    assert codes == ["folders.needs_passkey", "folders.passkey_failed", "folders.passkey_failed"]
    assert kept == 1
    assert [a[0] for a in audit] == ["folder.pick_refused", "folder.pick_refused", "folder.picked"]
    assert all(str(tmp_path) not in str(a) and "project" not in a[3] for a in audit)


def test_a_folder_already_picked_is_said(test_db: ScratchDb, tmp_path: Path) -> None:
    root = _folder(tmp_path)
    hello = Hello()

    async def body() -> str:
        async with open_db(test_db.app_url) as db:
            laptop, _ = _laptop(db, tmp_path, hello)
            await _signed_pick(laptop, hello, root)
            try:
                await _signed_pick(laptop, hello, root)
            except HTTPException as exc:
                return str(exc.detail)
            return "kept twice"

    assert run(body()) == "folders.already_picked"


@pytest.mark.parametrize("setting", ["cloud"])
def test_settings_not_built_are_refused_in_code(test_db: ScratchDb, tmp_path: Path, setting: str) -> None:
    root = _folder(tmp_path)

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            laptop, _ = _laptop(db, tmp_path, Hello())
            await laptop.pick_options(EVA_ROW, PickIn(path=str(root), setting=setting))

    with pytest.raises(RefusedError) as caught:
        run(body())
    assert caught.value.code is BridgeCode.MODE_NOT_BUILT


@pytest.mark.parametrize("where", ["home", "inside_home", "missing"])
def test_the_home_folder_and_missing_folders_are_refused(
    test_db: ScratchDb, tmp_path: Path, where: str
) -> None:
    home = tmp_path / "home"
    (home / "work").mkdir(parents=True)
    raw = {"home": home, "inside_home": home / "AppData", "missing": tmp_path / "nope"}[where]
    if where == "inside_home":
        raw.mkdir()

    async def body() -> None:
        async with open_db(test_db.app_url) as db:
            laptop, _ = _laptop(db, tmp_path, Hello())
            await laptop.pick_options(EVA_ROW, PickIn(path=str(raw)))

    with pytest.raises(RefusedError):
        run(body())


# ---- the database's own rules


async def _raw_folder(url: str, setting: str, workspace: UUID = EVA) -> UUID:
    folder_id = uuid4()
    conn = await connect_as(url, TENANT, workspace)
    try:
        await conn.execute(
            "INSERT INTO agentzaaheen.local_folders (id, tenant_id, project_id, short_id, path, setting,"
            " added_at, changed_at, signed_at) VALUES ($1, $2, $3, $4, $5, $6, $7, $7, $7)",
            folder_id, TENANT, workspace, folder_id.hex[:8], f"C:\\x\\{folder_id}", setting, NOW,
        )  # fmt: skip
    finally:
        await conn.close()
    return folder_id


@pytest.mark.parametrize("setting", ["cloud", "anything"])
def test_the_database_refuses_settings_not_built(test_db: ScratchDb, setting: str) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        run(_raw_folder(test_db.app_url, setting))


def test_a_folder_stays_behind_its_workspaces_wall(test_db: ScratchDb) -> None:
    run(_raw_folder(test_db.app_url, "local_only"))

    async def body() -> tuple[int, int]:
        async with open_db(test_db.app_url) as db:
            mine = await LocalFolders(db.scoped(TENANT, EVA)).all()
            theirs = await LocalFolders(db.scoped(TENANT, ZAAHEEN)).all()
            return len(mine), len(theirs)

    assert run(body()) == (1, 0)


def test_what_left_the_laptop_is_never_changed_or_removed(test_db: ScratchDb) -> None:
    async def body(sql: str, *values: object) -> None:
        conn = await connect_as(test_db.app_url, TENANT, EVA)
        try:
            await conn.execute(sql, *values)
        finally:
            await conn.close()

    run(
        body(
            "INSERT INTO agentzaaheen.left_laptop (id, tenant_id, project_id, folder_short_id, kind,"
            " destination, why, approved_by, scan, at) VALUES ($1, $2, $3, 'abcdef12', 'folder_status',"
            " 'our_server', 'folder.status', 'user:chairman', 'clean', now())",
            uuid4(),
            TENANT,
            EVA,
        )
    )
    for sql in (
        "UPDATE agentzaaheen.left_laptop SET scan = 'blocked'",
        "DELETE FROM agentzaaheen.left_laptop",
    ):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            run(body(sql))


# ---- settings, unblocking, removing


def test_local_only_needs_a_signature_and_off_does_not(test_db: ScratchDb, tmp_path: Path) -> None:
    root = _folder(tmp_path)
    hello = Hello()

    async def body() -> tuple[list[str], str]:
        async with open_db(test_db.app_url) as db:
            laptop, control = _laptop(db, tmp_path, hello)
            folder = await _signed_pick(laptop, hello, root)
            await laptop.set_setting(EVA_ROW, folder, SignedSettingIn(setting="off"))  # less access: no Hello
            codes = []
            try:
                await laptop.set_setting(EVA_ROW, folder, SignedSettingIn(setting="local_only"))
            except HTTPException as exc:
                codes.append(str(exc.detail))
            await laptop.setting_options(EVA_ROW, folder, SignedSettingIn(setting="local_only"))
            await laptop.set_setting(
                EVA_ROW, folder, SignedSettingIn(setting="local_only", credential={"signs": hello.asked[-1]})
            )
            found = await control.folder(EVA_ROW, folder)
            return codes, found.setting if found else "gone"

    assert run(body()) == (["folders.needs_passkey"], "local_only")


def test_only_a_file_is_unblocked_with_a_signature_for_exactly_it(test_db: ScratchDb, tmp_path: Path) -> None:
    root = _folder(tmp_path)
    hello = Hello()

    async def body() -> tuple[list[str], frozenset[str], list[tuple[str, str, str, str]]]:
        async with open_db(test_db.app_url) as db:
            laptop, control = _laptop(db, tmp_path, hello)
            folder = await _signed_pick(laptop, hello, root)
            codes = []
            try:
                await laptop.unblock_options(EVA_ROW, folder, UnblockIn(name="docs"))
            except RefusedError as exc:
                codes.append(exc.code.value)
            await laptop.unblock_options(EVA_ROW, folder, UnblockIn(name="notes.md"))  # signs another file
            try:
                await laptop.unblock(
                    EVA_ROW, folder, SignedUnblockIn(name=".env", credential={"signs": hello.asked[-1]})
                )
            except HTTPException as exc:
                codes.append(str(exc.detail))
            await laptop.unblock_options(EVA_ROW, folder, UnblockIn(name=".env"))
            await laptop.unblock(
                EVA_ROW, folder, SignedUnblockIn(name=".env", credential={"signs": hello.asked[-1]})
            )
            return codes, await control.rows(EVA_ROW).unblocked(folder), await _audit(db)

    codes, unblocked, audit = run(body())
    assert codes == ["bridge.not_a_file", "folders.passkey_failed"]
    assert unblocked == frozenset({".env"})
    assert all(".env" not in str(a) for a in audit)  # the audit holds the name's hash only


def test_an_unblocked_file_is_read_but_a_secret_inside_is_still_refused(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    root = _folder(tmp_path)
    (root / "plain.env").write_bytes(b"COLOUR=blue\n")
    hello = Hello()

    async def body() -> tuple[str, list[str]]:
        async with open_db(test_db.app_url) as db:
            laptop, _ = _laptop(db, tmp_path, hello)
            folder = await _signed_pick(laptop, hello, root)
            codes = []
            for name in ("plain.env", ".env"):
                await laptop.unblock_options(EVA_ROW, folder, UnblockIn(name=name))
                await laptop.unblock(
                    EVA_ROW, folder, SignedUnblockIn(name=name, credential={"signs": hello.asked[-1]})
                )
            text = (await laptop.read(EVA_ROW, folder, "plain.env")).text
            for name in (
                ".env",
                "leak.md",
            ):  # both hold a token: unblocking a name never lifts the content scan
                try:
                    await laptop.read(EVA_ROW, folder, name)
                except RefusedError as exc:
                    codes.append(exc.code.value)
            return text, codes

    text, codes = run(body())
    assert text == "COLOUR=blue\n"
    assert codes == ["bridge.secret_in_file", "bridge.secret_in_file"]


def test_removing_a_folder_forgets_its_words_and_unblocked_files(test_db: ScratchDb, tmp_path: Path) -> None:
    root = _folder(tmp_path)
    hello = Hello()

    async def body() -> tuple[int, int, frozenset[str]]:
        async with open_db(test_db.app_url) as db:
            laptop, control = _laptop(db, tmp_path, hello)
            folder = await _signed_pick(laptop, hello, root)
            await laptop.unblock_options(EVA_ROW, folder, UnblockIn(name=".env"))
            await laptop.unblock(
                EVA_ROW, folder, SignedUnblockIn(name=".env", credential={"signs": hello.asked[-1]})
            )
            await _index(db, tmp_path, control)
            before = await control.rows(EVA_ROW).indexed(folder)
            await laptop.remove(EVA_ROW, folder)
            return (
                before,
                await control.rows(EVA_ROW).indexed(folder),
                await control.rows(EVA_ROW).unblocked(folder),
            )

    before, after, unblocked = run(body())
    assert (before > 0, after, unblocked) == (True, 0, frozenset())


# ---- the index and search


async def _index(db: Database, tmp_path: Path, control: FolderControl) -> int:
    async def opened() -> FolderControl:
        return control

    from agentzaaheen.core.api.workspaces import WorkspaceDirectory  # noqa: PLC0415  # only here

    index = FolderIndex(opened, WorkspaceDirectory([EVA_ROW, ZAAHEEN_ROW]), home=tmp_path / "home", env={},
                        clock=Clock())  # fmt: skip
    return await index.index_all()


def test_the_index_reads_only_through_the_bridge_and_search_shows_readable_lines(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    root = _folder(tmp_path)
    hello = Hello()

    async def body() -> tuple[int, dict[str, object] | None, list[tuple[str, int, str]], list[str]]:
        async with open_db(test_db.app_url) as db:
            laptop, control = _laptop(db, tmp_path, hello)
            folder = await _signed_pick(laptop, hello, root)
            done = await _index(db, tmp_path, control)
            found = await control.folder(EVA_ROW, folder)
            hits = (await laptop.search(EVA_ROW, folder, "orchid")).hits
            names = await control.rows(EVA_ROW).search(folder, ["orchid"])
            return done, found.status if found else None, [(h.name, h.line, h.text) for h in hits], names

    done, status, hits, names = run(body())
    assert done == 1
    assert status is not None
    assert (status["state"], status["indexed"], status["blocked"]) == ("ready", 2, 3)
    assert sorted(names) == ["docs/guide.txt", "notes.md"]  # never .env, never leak.md
    assert sorted(hits) == [
        ("docs/guide.txt", 1, "How the orchid garden grows."),
        ("notes.md", 1, "The launch plan for the orchid release."),
    ]


def test_a_folder_set_to_off_keeps_no_words_and_cannot_be_read(test_db: ScratchDb, tmp_path: Path) -> None:
    root = _folder(tmp_path)
    hello = Hello()

    async def body() -> tuple[int, dict[str, object] | None, str]:
        async with open_db(test_db.app_url) as db:
            laptop, control = _laptop(db, tmp_path, hello)
            folder = await _signed_pick(laptop, hello, root)
            await _index(db, tmp_path, control)
            await laptop.set_setting(EVA_ROW, folder, SignedSettingIn(setting="off"))
            await _index(db, tmp_path, control)
            found = await control.folder(EVA_ROW, folder)
            try:
                await laptop.read(EVA_ROW, folder, "notes.md")
            except HTTPException as exc:
                said = str(exc.detail)
            else:
                said = "read"
            return await control.rows(EVA_ROW).indexed(folder), found.status if found else None, said

    indexed, status, said = run(body())
    assert indexed == 0
    assert status is not None
    assert status["state"] == "off"
    assert said == "folders.off"


def test_a_folder_that_moved_is_not_ready_and_keeps_no_words(test_db: ScratchDb, tmp_path: Path) -> None:
    root = _folder(tmp_path)
    hello = Hello()

    async def body() -> tuple[int, dict[str, object] | None]:
        async with open_db(test_db.app_url) as db:
            laptop, control = _laptop(db, tmp_path, hello)
            folder = await _signed_pick(laptop, hello, root)
            await _index(db, tmp_path, control)
            root.rename(tmp_path / "moved")
            await _index(db, tmp_path, control)
            found = await control.folder(EVA_ROW, folder)
            return await control.rows(EVA_ROW).indexed(folder), found.status if found else None

    indexed, status = run(body())
    assert indexed == 0
    assert status is not None
    assert status["state"] == "not_ready"


def test_a_path_outside_the_folder_is_refused_when_browsing(test_db: ScratchDb, tmp_path: Path) -> None:
    root = _folder(tmp_path)
    hello = Hello()

    async def body() -> list[str]:
        async with open_db(test_db.app_url) as db:
            laptop, _ = _laptop(db, tmp_path, hello)
            folder = await _signed_pick(laptop, hello, root)
            codes = []
            for path in ("..", "notes.md:hidden", "C:\\Windows"):
                try:
                    await laptop.browse(EVA_ROW, folder, path)
                except RefusedError as exc:
                    codes.append(exc.code.value)
            listing = await laptop.browse(EVA_ROW, folder, "")
            codes.append(",".join(f"{e.name}={e.refused}" for e in listing.entries if e.refused))
            return codes

    codes = run(body())
    assert codes[:3] == ["bridge.parent_part", "bridge.ads", "bridge.not_relative"]
    assert ".env=bridge.blocked_name" in codes[3]


def test_another_workspaces_folder_cannot_be_reached(test_db: ScratchDb, tmp_path: Path) -> None:
    root = _folder(tmp_path)
    hello = Hello()

    async def body() -> str:
        async with open_db(test_db.app_url) as db:
            laptop, _ = _laptop(db, tmp_path, hello)
            folder = await _signed_pick(laptop, hello, root)
            try:
                await laptop.read(ZAAHEEN_ROW, folder, "notes.md")
            except HTTPException as exc:
                return str(exc.detail)
            return "read"

    assert run(body()) == FolderVerdict.NO_SUCH_FOLDER.value


# ---- review fixes (session 38)


@pytest.mark.skipif(os.name != "nt", reason="junctions are Windows'")
def test_a_folder_replaced_by_a_junction_is_never_followed(test_db: ScratchDb, tmp_path: Path) -> None:
    """Review finding: a signed folder re-pointed elsewhere is never read without a new signature."""
    import _winapi  # noqa: PLC0415  # Windows only

    root = _folder(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "private.md").write_text("orchid elsewhere\n", encoding="utf-8")
    hello = Hello()

    async def body() -> tuple[str, dict[str, object] | None]:
        async with open_db(test_db.app_url) as db:
            laptop, control = _laptop(db, tmp_path, hello)
            folder = await _signed_pick(laptop, hello, root)
            root.rename(tmp_path / "old")
            _winapi.CreateJunction(str(elsewhere), str(root))  # type: ignore[attr-defined,unused-ignore]
            try:
                await laptop.browse(EVA_ROW, folder, "")
            except RefusedError as exc:
                said = exc.code.value
            else:
                said = "listed"
            await _index(db, tmp_path, control)
            found = await control.folder(EVA_ROW, folder)
            return said, found.status if found else None

    said, status = run(body())
    assert said == "bridge.folder_moved"
    assert status is not None
    assert status["state"] == "not_ready"


def test_one_folders_surprise_never_stops_the_others(
    test_db: ScratchDb, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _folder(tmp_path)
    second = tmp_path / "second"
    second.mkdir()
    (second / "a.md").write_text("orchid\n", encoding="utf-8")
    hello = Hello()
    calls: list[str] = []
    real_walk = dashboard_folders.walk

    def walk(root: object, deny: object) -> object:
        calls.append(str(root))
        if len(calls) == 1:
            raise OSError("the disk went away")
        return real_walk(root, deny)  # type: ignore[arg-type]

    monkeypatch.setattr(dashboard_folders, "walk", walk)

    async def body() -> tuple[int, list[str]]:
        async with open_db(test_db.app_url) as db:
            laptop, control = _laptop(db, tmp_path, hello)
            await _signed_pick(laptop, hello, first)
            await _signed_pick(laptop, hello, second)
            done = await _index(db, tmp_path, control)
            states = [str((f.status or {}).get("state")) for f in await control.folders(EVA_ROW)]
            return done, states

    done, states = run(body())
    assert done == 1
    assert sorted(states) == ["not_ready", "ready"]


def test_a_file_that_gains_a_secret_after_indexing_never_shows_in_search(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    root = _folder(tmp_path)
    hello = Hello()

    async def body() -> list[str]:
        async with open_db(test_db.app_url) as db:
            laptop, control = _laptop(db, tmp_path, hello)
            folder = await _signed_pick(laptop, hello, root)
            await _index(db, tmp_path, control)
            (root / "notes.md").write_text(f"orchid now holds {KEY}\n", encoding="utf-8")
            return [h.name for h in (await laptop.search(EVA_ROW, folder, "orchid")).hits]

    assert run(body()) == ["docs/guide.txt"]  # notes.md is still in the index, but is read again and refused


def test_a_file_unblocked_by_name_is_indexed_after_its_signature(test_db: ScratchDb, tmp_path: Path) -> None:
    root = _folder(tmp_path)
    hello = Hello()

    async def body() -> tuple[list[str], list[str]]:
        async with open_db(test_db.app_url) as db:
            laptop, control = _laptop(db, tmp_path, hello)
            folder = await _signed_pick(laptop, hello, root)
            await _index(db, tmp_path, control)
            before = await control.rows(EVA_ROW).search(folder, ["backup"])
            await laptop.unblock_options(EVA_ROW, folder, UnblockIn(name="old.bak"))
            await laptop.unblock(
                EVA_ROW, folder, SignedUnblockIn(name="old.bak", credential={"signs": hello.asked[-1]})
            )
            await _index(db, tmp_path, control)
            return before, await control.rows(EVA_ROW).search(folder, ["backup"])

    assert run(body()) == ([], ["old.bak"])


# ---- what is not there, or not built


def test_the_control_refuses_what_is_not_there_or_not_built(test_db: ScratchDb, tmp_path: Path) -> None:
    root = _folder(tmp_path)
    hello = Hello()
    nowhere = uuid4()

    async def body() -> list[str]:
        async with open_db(test_db.app_url) as db:
            laptop, control = _laptop(db, tmp_path, hello)
            folder = await _signed_pick(laptop, hello, root)
            return [
                (await control.pick(EVA_ROW, str(root), "cloud", {"signs": "x"}, principal=OWNER))[0].value,
                (await control.set_setting(EVA_ROW, folder, "cloud", None, principal=OWNER)).value,
                (await control.set_setting(EVA_ROW, nowhere, "off", None, principal=OWNER)).value,
                (await control.unblock(EVA_ROW, nowhere, ".env", None, principal=OWNER)).value,
                (await control.remove(EVA_ROW, nowhere, principal=OWNER)).value,
            ]

    assert run(body()) == [
        "bridge.mode_not_built",
        "bridge.mode_not_built",
        "folders.no_such_folder",
        "folders.no_such_folder",
        "folders.no_such_folder",
    ]


def test_what_left_the_laptop_is_shown_newest_first(test_db: ScratchDb, tmp_path: Path) -> None:
    async def body() -> list[str]:
        conn = await connect_as(test_db.app_url, TENANT, EVA)
        try:
            for n, at in enumerate((NOW, NOW.replace(hour=NOW.hour + 1))):
                await conn.execute(
                    "INSERT INTO agentzaaheen.left_laptop (id, tenant_id, project_id, folder_short_id, kind,"
                    " destination, why, approved_by, scan, at) VALUES ($1, $2, $3, $4, 'folder_status',"
                    " 'our_server', 'folder.status', 'user:chairman', 'clean', $5)",
                    uuid4(), TENANT, EVA, f"abcdef1{n}", at,
                )  # fmt: skip
        finally:
            await conn.close()
        async with open_db(test_db.app_url) as db:
            laptop, _ = _laptop(db, tmp_path, Hello())
            return [r.folder_short_id for r in (await laptop.left(EVA_ROW)).records]

    assert run(body()) == ["abcdef11", "abcdef10"]


def test_the_store_checks_its_limits(test_db: ScratchDb) -> None:
    async def body() -> list[str]:
        async with open_db(test_db.app_url) as db:
            rows = LocalFolders(db.scoped(TENANT, EVA))
            said = [str(await rows.search(uuid4(), []))]
            for call in (rows.search(uuid4(), ["a"], limit=0), LeftLaptop(db.scoped(TENANT, EVA)).newest(0)):
                try:
                    await call
                except ValueError as exc:
                    said.append(str(exc).split()[0])
            return said

    assert run(body()) == ["[]", "find", "read"]


def test_a_member_may_switch_off_or_remove_but_not_give_access_and_a_viewer_may_do_neither(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    root = _folder(tmp_path)
    hello = Hello()

    async def body() -> tuple[list[str], list[str]]:
        async with open_db(test_db.app_url) as db:
            laptop, control = _laptop(db, tmp_path, hello)
            folder = await _signed_pick(laptop, hello, root)
            signs = {"signs": "anything"}
            verdicts = [
                (await control.pick(EVA_ROW, str(root), "local_only", signs, principal=MEMBER))[0].value,
                (await control.set_setting(EVA_ROW, folder, "local_only", signs, principal=MEMBER)).value,
                (await control.unblock(EVA_ROW, folder, ".env", signs, principal=MEMBER)).value,
                (await control.set_setting(EVA_ROW, folder, "off", None, principal=VIEWER)).value,
                (await control.remove(EVA_ROW, folder, principal=VIEWER)).value,
                (await control.set_setting(EVA_ROW, folder, "off", None, principal=MEMBER)).value,
                (await control.remove(EVA_ROW, folder, principal=MEMBER)).value,
            ]
            refused = [a for a, code, _t, _d in await _audit(db) if code == "folders.not_allowed"]
            return verdicts, refused

    verdicts, refused = run(body())
    assert verdicts == ["folders.not_allowed"] * 5 + ["folders.done"] * 2
    assert refused == [
        "folder.pick_refused",
        "folder.setting_refused",
        "folder.unblock_refused",
        "folder.setting_refused",
        "folder.remove_refused",
    ]
