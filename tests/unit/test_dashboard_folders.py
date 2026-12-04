"""The laptop's folder index, without a database (F18 slice 1b).

A file's words are kept as its distinct words (smaller than its text, enough to
find it); a folder whose words grow past the limit is cut and says so; the walk
reads only through the bridge (a blocked or secret file is never indexed).
"""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from agentzaaheen.core.api.workspaces import WorkspaceDirectory
from agentzaaheen.core.bridge import DenyList, FolderRoot
from agentzaaheen.core.store import FolderRow, StoreError, StoreErrorCode, WorkspaceRow
from tools import dashboard_folders
from tools.dashboard_folders import FolderIndex, walk, words_of

KEY = "ghp_" + "Q" * 36  # the shape of a GitHub token, never a real one


def _root(tmp_path: Path) -> FolderRoot:
    folder = tmp_path / "work"
    folder.mkdir()
    (folder / "a.md").write_text("Orchid orchid PLAN plan", encoding="utf-8")
    (folder / "b.txt").write_text("garden", encoding="utf-8")
    (folder / "id_rsa").write_text("not read", encoding="utf-8")
    (folder / "c.md").write_text(f"token {KEY}", encoding="utf-8")
    root = FolderRoot.pick(str(folder), home=tmp_path / "home", refused=())
    assert isinstance(root, FolderRoot)
    return root


def test_a_files_words_are_its_distinct_words_in_lower_case() -> None:
    assert words_of("Orchid orchid PLAN plan, plan!") == "orchid plan"
    assert len(words_of(" ".join(f"w{n}" for n in range(50_000)))) <= dashboard_folders.MAX_WORDS_CHARS


def test_the_walk_keeps_readable_files_only(tmp_path: Path) -> None:
    files, tally = walk(_root(tmp_path), DenyList())
    assert sorted((f.name, f.text) for f in files) == [("a.md", "orchid plan"), ("b.txt", "garden")]
    assert (tally.indexed, tally.blocked, tally.cut) == (2, 2, False)


def test_a_folder_with_too_many_words_is_cut(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dashboard_folders, "MAX_TOTAL_CHARS", 12)
    files, tally = walk(_root(tmp_path), DenyList())
    assert tally.cut
    assert len(files) == 1


@pytest.mark.parametrize(
    "parts", [(".ssh",), ("project", "secrets"), (".config", "gcloud"), ("keys", "inner")]
)
def test_a_sensitive_folder_itself_cannot_be_connected(tmp_path: Path, parts: tuple[str, ...]) -> None:
    """Review finding: the deny-list judges the picked folder and the ones it sits in, not only files."""
    folder = tmp_path.joinpath(*parts)
    folder.mkdir(parents=True)
    found = FolderRoot.pick(str(folder), home=tmp_path / "home", refused=())
    assert not isinstance(found, FolderRoot)
    assert found.code.value == "bridge.folder_refused"


def test_a_tree_of_empty_folders_stops_at_the_folder_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentzaaheen.core.bridge import tools as bridge_tools  # noqa: PLC0415  # only to lower its limit

    root = _root(tmp_path)
    for n in range(5):
        (Path(root.path) / f"empty{n}").mkdir()
    monkeypatch.setattr(bridge_tools, "MAX_FOLDERS", 3)
    _files, tally = walk(root, DenyList())
    assert tally.cut


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows'")
def test_a_short_path_leading_to_a_too_long_real_path_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review finding: the real path (after links) must fit too, or the database would refuse it later."""
    import _winapi  # noqa: PLC0415  # Windows only

    from agentzaaheen.core.bridge import paths  # noqa: PLC0415  # only to lower its limit

    long = tmp_path / ("a-rather-long-folder-name-" * 3)
    long.mkdir()
    short = tmp_path / "j"
    _winapi.CreateJunction(str(long), str(short))  # type: ignore[attr-defined,unused-ignore]
    monkeypatch.setattr(paths, "MAX_PATH_CHARS", len(str(short)) + 1)
    found = FolderRoot.pick(str(short), home=tmp_path / "home", refused=())
    assert not isinstance(found, FolderRoot)
    assert found.code.value == "bridge.too_long"


class _Rows:
    """A folder's rows that fail to save."""

    async def replace_index(self, *_args: object, **_kw: object) -> None:
        raise StoreError(StoreErrorCode.UNAVAILABLE, "down")


class _Control:
    def __init__(self, folders: list[FolderRow] | None) -> None:
        self._folders = folders

    async def folders(self, _workspace: WorkspaceRow) -> list[FolderRow]:
        if self._folders is None:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return self._folders

    def rows(self, _workspace: WorkspaceRow) -> _Rows:
        return _Rows()


EVA = WorkspaceRow(uuid4(), "eva", "Eva")
NOW = datetime(2026, 12, 4, 5, 0, tzinfo=UTC)
OFF = FolderRow(uuid4(), "abcdef12", "C:/x", "off", NOW, NOW, NOW, None, None)


def _index(control: object, tmp_path: Path, *, every_s: float = 900.0) -> FolderIndex:
    async def opened() -> object:
        if control is None:
            raise StoreError(StoreErrorCode.UNAVAILABLE, "down")
        return control

    return FolderIndex(opened, WorkspaceDirectory([EVA]), home=tmp_path, env={}, clock=lambda: NOW,  # type: ignore[arg-type]
                       every_s=every_s)  # fmt: skip


def test_an_unreachable_database_reads_no_folder_and_never_raises(tmp_path: Path) -> None:
    assert asyncio.run(_index(None, tmp_path).index_all()) == 0  # cannot open
    assert asyncio.run(_index(_Control(None), tmp_path).index_all()) == 0  # cannot list
    assert asyncio.run(_index(_Control([OFF]), tmp_path).index_all()) == 0  # cannot save


def test_the_passes_start_and_stop(tmp_path: Path) -> None:
    async def body() -> None:
        index = _index(_Control([]), tmp_path, every_s=0.01)
        await index.start()
        await asyncio.sleep(0.05)
        await index.close()
        await index.close()  # twice is fine

    asyncio.run(body())
