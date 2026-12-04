"""The laptop's folder index, without a database (F18 slice 1b).

A file's words are kept as its distinct words (smaller than its text, enough to
find it); a folder whose words grow past the limit is cut and says so; the walk
reads only through the bridge (a blocked or secret file is never indexed).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from agentzaaheen.core.bridge import DenyList, FolderRoot
from tools import dashboard_folders
from tools.dashboard_folders import walk, words_of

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
