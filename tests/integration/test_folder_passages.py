"""Our server folders against the real database and a real folder (F18 slice 3a, ADR-SEC-012).

Our server is picked or switched on only with Windows Hello for exactly that
setting; the index job reads it like Local only; a project's question gets
passages from its Our server folders only (never Local only, Off, another
project's, a blocked or secret file, or a folder that moved); each passage is
recorded under What left this laptop *before* it is sent, and if that record
cannot be written nothing is sent; a passage the secret scan stops never leaves
and is recorded as stopped. Nothing recorded holds a path, a file name or a word.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from uuid import UUID

import pytest
from fastapi import HTTPException

from agentzaaheen.core.api import folder_passages
from agentzaaheen.core.api.folder_passages import FolderPassages
from agentzaaheen.core.api.folders import LaptopFolders, PickIn, Setting, SignedPickIn, SignedSettingIn
from agentzaaheen.core.api.knowledge import Documents
from agentzaaheen.core.policy.folders import BY_SETTING, FolderControl
from agentzaaheen.core.store import Database, LeftLaptop, StoreError, StoreErrorCode, WorkspaceRow
from tests.integration.conftest import ScratchDb, open_db, run
from tests.integration.test_folders import EVA_ROW, KEY, ZAAHEEN_ROW, Hello, _folder
from tests.integration.test_runner import TENANT, Clock
from tests.integration.test_runner import _workspaces as _workspaces  # noqa: PLC0414  # the same projects
from tools.dashboard_folders import FolderIndex

pytestmark = pytest.mark.usefixtures("acting_owner")  # dashboard parts called outside a request

QUESTION = "When is the orchid launch plan?"


class _Directory:
    def __init__(self, *rows: WorkspaceRow) -> None:
        self._rows = rows

    def all(self) -> tuple[WorkspaceRow, ...]:
        return self._rows


def _set_up(
    db: Database, tmp_path: Path, hello: Hello
) -> tuple[LaptopFolders, FolderControl, FolderPassages]:
    control = FolderControl(db, TENANT, hello, Clock())

    async def opened() -> FolderControl:
        return control

    home = tmp_path / "home"
    laptop = LaptopFolders(opened, home=home, env={})
    return laptop, control, FolderPassages(opened, home=home, env={}, clock=Clock())


async def _pick(
    laptop: LaptopFolders, hello: Hello, root: Path, setting: Setting, workspace: WorkspaceRow = EVA_ROW
) -> UUID:
    await laptop.pick_options(workspace, PickIn(path=str(root), setting=setting))
    picked = await laptop.pick(
        workspace, SignedPickIn(path=str(root), setting=setting, credential={"signs": hello.asked[-1]})
    )
    return picked.id


async def _indexed(control: FolderControl, tmp_path: Path, *rows: WorkspaceRow) -> None:
    async def opened() -> FolderControl:
        return control

    index = FolderIndex(opened, _Directory(*rows), home=tmp_path / "home", env={}, clock=Clock())  # type: ignore[arg-type]
    await index.index_all()


async def _left(db: Database, workspace: UUID) -> list[tuple[str, str, str, str, str]]:
    rows = await LeftLaptop(db.scoped(TENANT, workspace)).newest()
    return [(r.kind, r.destination, r.why, r.approved_by, r.scan) for r in rows]


# ---- the setting, with Windows Hello


def test_our_server_is_picked_and_switched_on_only_with_a_signature_for_exactly_it(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    root = _folder(tmp_path)
    hello = Hello()

    async def body() -> tuple[str, list[str], str]:
        async with open_db(test_db.app_url) as db:
            laptop, control, _ = _set_up(db, tmp_path, hello)
            folder = await _pick(laptop, hello, root, "local_only")
            codes = []
            await laptop.setting_options(EVA_ROW, folder, SignedSettingIn(setting="local_only"))
            for credential in (None, {"signs": hello.asked[-1]}):  # a Local only signature
                try:
                    await laptop.set_setting(
                        EVA_ROW, folder, SignedSettingIn(setting="our_server", credential=credential)
                    )
                except HTTPException as exc:
                    codes.append(str(exc.detail))
            await laptop.setting_options(EVA_ROW, folder, SignedSettingIn(setting="our_server"))
            listed = await laptop.set_setting(
                EVA_ROW, folder, SignedSettingIn(setting="our_server", credential={"signs": hello.asked[-1]})
            )
            other = tmp_path / "other"
            other.mkdir()
            picked = await _pick(laptop, hello, other, "our_server")
            row = await control.folder(EVA_ROW, picked)
            assert row is not None
            return listed.folders[0].setting, codes, row.setting

    switched, codes, picked = run(body())
    assert switched == "our_server"
    assert codes == ["folders.needs_passkey", "folders.passkey_failed"]
    assert picked == "our_server"


# ---- passages


def test_a_question_gets_passages_from_our_server_folders_only_and_each_is_recorded_first(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    ours, local, off, theirs = (tmp_path / n for n in ("ours", "local", "off", "theirs"))
    for root in (ours, local, off, theirs):
        shutil.copytree(_folder(tmp_path / f"src-{root.name}"), root)
    hello = Hello()

    async def body() -> tuple[
        Documents, list[tuple[str, str, str, str, str]], list[tuple[str, str, str, str, str]]
    ]:
        async with open_db(test_db.app_url) as db:
            laptop, control, passages = _set_up(db, tmp_path, hello)
            await _pick(laptop, hello, ours, "our_server")
            await _pick(laptop, hello, local, "local_only")
            await _pick(laptop, hello, off, "off")
            await _pick(laptop, hello, theirs, "our_server", ZAAHEEN_ROW)
            await _indexed(control, tmp_path, EVA_ROW, ZAAHEEN_ROW)
            found = await passages.search(EVA_ROW, QUESTION)
            return found, await _left(db, EVA_ROW.workspace_id), await _left(db, ZAAHEEN_ROW.workspace_id)

    found, left, theirs_left = run(body())
    assert "[notes.md]\nThe launch plan for the orchid release." in found.text
    assert "[docs/guide.txt]" in found.text  # "orchid" alone also matches
    # One folder only: Local only, Off and Zaaheen's folders are never searched.
    assert found.text.count("[notes.md]") == 1
    for never in (".env", "leak.md", "old.bak", "ghp_", str(tmp_path)):
        assert never not in found.text
    assert found.labels == ("Folder file: notes.md", "Folder file: docs/guide.txt")
    assert left == [("passage", "our_server", "chat.question", BY_SETTING, "clean")] * 2
    assert theirs_left == []
    assert all(isinstance(r, tuple) and "notes" not in str(r) for r in left)


def test_only_the_passages_that_fit_the_room_are_sent_and_recorded(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    root = _folder(tmp_path)
    hello = Hello()

    async def body() -> tuple[Documents, Documents, int]:
        async with open_db(test_db.app_url) as db:
            laptop, control, passages = _set_up(db, tmp_path, hello)
            await _pick(laptop, hello, root, "our_server")
            await _indexed(control, tmp_path, EVA_ROW)
            both = await passages.search(EVA_ROW, QUESTION)
            room = both.text.index("\n\n[docs/guide.txt]")  # the first passage, whole, and no more
            one = await passages.search(EVA_ROW, QUESTION, room=room)
            return both, one, len(await _left(db, EVA_ROW.workspace_id))

    both, one, recorded = run(body())
    assert both.labels == ("Folder file: notes.md", "Folder file: docs/guide.txt")
    assert one.labels == ("Folder file: notes.md",)
    assert both.text.startswith(one.text)
    assert recorded == 3  # two, then one: the passage that did not fit was never recorded as leaving


def test_a_question_without_telling_words_or_matches_sends_and_records_nothing(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    root = _folder(tmp_path)
    hello = Hello()

    async def body() -> tuple[Documents, Documents, int]:
        async with open_db(test_db.app_url) as db:
            laptop, control, passages = _set_up(db, tmp_path, hello)
            await _pick(laptop, hello, root, "our_server")
            await _indexed(control, tmp_path, EVA_ROW)
            small = await passages.search(EVA_ROW, "what is it?")
            none = await passages.search(EVA_ROW, "zebra quantum")
            return small, none, len(await _left(db, EVA_ROW.workspace_id))

    assert run(body()) == (Documents(), Documents(), 0)


def test_a_folder_that_moved_sends_nothing(test_db: ScratchDb, tmp_path: Path) -> None:
    root = _folder(tmp_path)
    hello = Hello()

    async def body() -> Documents:
        async with open_db(test_db.app_url) as db:
            laptop, control, passages = _set_up(db, tmp_path, hello)
            await _pick(laptop, hello, root, "our_server")
            await _indexed(control, tmp_path, EVA_ROW)
            shutil.rmtree(root)  # gone (or replaced): never read from wherever its path leads now
            return await passages.search(EVA_ROW, QUESTION)

    assert run(body()) == Documents()


def test_a_passage_the_secret_scan_stops_never_leaves_and_is_recorded_as_stopped(
    test_db: ScratchDb, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _folder(tmp_path)
    hello = Hello()
    monkeypatch.setattr(folder_passages, "contains_secret", lambda text: "orchid release" in text)

    async def body() -> tuple[Documents, list[tuple[str, str, str, str, str]]]:
        async with open_db(test_db.app_url) as db:
            laptop, control, passages = _set_up(db, tmp_path, hello)
            await _pick(laptop, hello, root, "our_server")
            await _indexed(control, tmp_path, EVA_ROW)
            return await passages.search(EVA_ROW, QUESTION), await _left(db, EVA_ROW.workspace_id)

    found, left = run(body())
    assert "orchid release" not in found.text
    assert found.labels == ("Folder file: docs/guide.txt",)
    assert sorted(r[4] for r in left) == ["blocked", "clean"]


def test_nothing_is_sent_when_it_cannot_be_recorded(
    test_db: ScratchDb, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _folder(tmp_path)
    hello = Hello()

    async def refused(*_: object, **__: object) -> None:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "the database is busy")

    async def body() -> Documents:
        async with open_db(test_db.app_url) as db:
            laptop, control, passages = _set_up(db, tmp_path, hello)
            await _pick(laptop, hello, root, "our_server")
            await _indexed(control, tmp_path, EVA_ROW)
            monkeypatch.setattr(LeftLaptop, "record", refused)
            return await passages.search(EVA_ROW, QUESTION)

    assert run(body()) == Documents()


def test_the_index_job_reads_an_our_server_folder_like_local_only(test_db: ScratchDb, tmp_path: Path) -> None:
    root = _folder(tmp_path)
    hello = Hello()

    async def body() -> dict[str, object] | None:
        async with open_db(test_db.app_url) as db:
            laptop, control, _ = _set_up(db, tmp_path, hello)
            folder = await _pick(laptop, hello, root, "our_server")
            await _indexed(control, tmp_path, EVA_ROW)
            row = await control.folder(EVA_ROW, folder)
            assert row is not None
            return row.status

    status = run(body())
    assert status is not None
    assert (status["state"], status["setting"], status["indexed"]) == ("ready", "our_server", 2)


def test_a_file_that_holds_a_secret_since_it_was_indexed_is_never_sent(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    root = _folder(tmp_path)
    hello = Hello()

    async def body() -> Documents:
        async with open_db(test_db.app_url) as db:
            laptop, control, passages = _set_up(db, tmp_path, hello)
            await _pick(laptop, hello, root, "our_server")
            await _indexed(control, tmp_path, EVA_ROW)
            notes = root / "notes.md"
            notes.write_text(notes.read_text(encoding="utf-8") + f"token {KEY}\n", encoding="utf-8")
            return await passages.search(EVA_ROW, QUESTION)

    found = run(body())
    assert "[notes.md]" not in found.text
    assert KEY not in found.text
    assert found.labels == ("Folder file: docs/guide.txt",)


@pytest.mark.skipif(os.name != "nt", reason="junctions are Windows'")
def test_a_folder_replaced_by_a_junction_sends_nothing_from_where_it_now_leads(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    import _winapi  # noqa: PLC0415  # Windows only

    root = _folder(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "notes.md").write_text("The orchid launch plan, private copy.\n", encoding="utf-8")
    hello = Hello()

    async def body() -> Documents:
        async with open_db(test_db.app_url) as db:
            laptop, control, passages = _set_up(db, tmp_path, hello)
            await _pick(laptop, hello, root, "our_server")
            await _indexed(control, tmp_path, EVA_ROW)
            root.rename(tmp_path / "old")
            _winapi.CreateJunction(str(elsewhere), str(root))  # type: ignore[attr-defined,unused-ignore]
            return await passages.search(EVA_ROW, QUESTION)

    assert run(body()) == Documents()


def test_at_most_three_passages_go_with_a_question(test_db: ScratchDb, tmp_path: Path) -> None:
    root = tmp_path / "many"
    root.mkdir()
    for n in range(6):
        (root / f"plan{n}.md").write_text(f"The orchid launch plan, part {n}.\n", encoding="utf-8")
    second = tmp_path / "second"
    second.mkdir()
    (second / "more.md").write_text("The orchid launch plan, again.\n", encoding="utf-8")
    hello = Hello()

    async def body() -> tuple[Documents, int]:
        async with open_db(test_db.app_url) as db:
            laptop, control, passages = _set_up(db, tmp_path, hello)
            await _pick(laptop, hello, root, "our_server")
            await _pick(laptop, hello, second, "our_server")
            await _indexed(control, tmp_path, EVA_ROW)
            found = await passages.search(EVA_ROW, QUESTION)
            return found, len(await _left(db, EVA_ROW.workspace_id))

    found, recorded = run(body())
    assert len(found.labels) == 3
    assert found.text.count("orchid launch plan") == 3
    assert recorded == 3


def test_a_file_swapped_for_a_link_out_of_the_folder_since_it_was_indexed_is_never_sent(
    test_db: ScratchDb, tmp_path: Path
) -> None:
    root = _folder(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_text("The orchid launch plan: a private note outside the folder.\n", encoding="utf-8")
    hello = Hello()

    async def body() -> Documents:
        async with open_db(test_db.app_url) as db:
            laptop, control, passages = _set_up(db, tmp_path, hello)
            await _pick(laptop, hello, root, "our_server")
            await _indexed(control, tmp_path, EVA_ROW)
            notes = root / "notes.md"
            notes.unlink()
            try:
                notes.symlink_to(outside)
            except OSError:  # pragma: no cover  # Windows without Developer Mode
                pytest.skip("this account may not make symbolic links")
            return await passages.search(EVA_ROW, QUESTION)

    found = run(body())
    assert "private note outside" not in found.text
    assert found.labels == ("Folder file: docs/guide.txt",)
