"""The Folder Bridge's path check: only inside the picked folder, on the real path (ADR-SEC-012, F18 1a)."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agentzaaheen.core.bridge import BridgeCode, FolderRoot, Refusal, relative_code, system_places
from agentzaaheen.core.bridge.paths import name_code

WINDOWS = sys.platform == "win32"
on_windows = pytest.mark.skipif(not WINDOWS, reason="needs a real Windows file system")


def _root(tmp_path: Path) -> FolderRoot:
    folder = tmp_path / "Work"
    folder.mkdir(exist_ok=True)
    picked = FolderRoot.pick(str(folder), home=tmp_path / "home", refused=())
    assert isinstance(picked, FolderRoot)
    return picked


def _code(result: object) -> BridgeCode:
    assert isinstance(result, Refusal), result
    return result.code


def _can_symlink(tmp_path: Path) -> bool:
    try:
        (tmp_path / "probe-link").symlink_to(tmp_path)
    except OSError:
        return False
    (tmp_path / "probe-link").unlink()
    return True


# ---- step 1: judged as text, before any lookup


@pytest.mark.parametrize(
    ("relative", "code"),
    [
        ("..\\..\\x", BridgeCode.PARENT_PART),
        ("a/../../x", BridgeCode.PARENT_PART),
        ("/..", BridgeCode.NOT_RELATIVE),
        ("/etc/passwd", BridgeCode.NOT_RELATIVE),
        ("\\Windows\\win.ini", BridgeCode.NOT_RELATIVE),
        ("C:x", BridgeCode.NOT_RELATIVE),
        ("C:\\Windows", BridgeCode.NOT_RELATIVE),
        ("\\\\?\\C:\\Windows", BridgeCode.DEVICE_PATH),
        ("//?/C:/Windows", BridgeCode.DEVICE_PATH),
        ("\\\\.\\PhysicalDrive0", BridgeCode.DEVICE_PATH),
        ("\\??\\C:\\x", BridgeCode.DEVICE_PATH),
        ("\\\\server\\share\\x", BridgeCode.DEVICE_PATH),
        ("//server/share", BridgeCode.DEVICE_PATH),
        ("notes.txt:hidden", BridgeCode.ADS),
        ("notes.txt::$DATA", BridgeCode.ADS),
        ("sub/notes.txt:zone.identifier", BridgeCode.ADS),
        ("CON", BridgeCode.RESERVED_NAME),
        ("con.txt", BridgeCode.RESERVED_NAME),
        ("sub/NUL.md", BridgeCode.RESERVED_NAME),
        ("Com1.log", BridgeCode.RESERVED_NAME),
        ("lpt9", BridgeCode.RESERVED_NAME),
        ("COM\u00b9", BridgeCode.RESERVED_NAME),
        ("aux .txt", BridgeCode.RESERVED_NAME),
        ("file.", BridgeCode.BAD_NAME),
        ("file ", BridgeCode.BAD_NAME),
        ("sub./x", BridgeCode.BAD_NAME),
        ("a\x00b", BridgeCode.BAD_NAME),
        ("a\nb", BridgeCode.BAD_NAME),
        ("a" * 261, BridgeCode.TOO_LONG),
        ("/".join(["d"] * 13), BridgeCode.TOO_DEEP),
    ],
)
def test_text_refusals(relative: str, code: BridgeCode) -> None:
    assert relative_code(relative) is code


@pytest.mark.parametrize(
    "relative",
    ["", ".", "notes.txt", "sub/notes.txt", "sub\\notes.txt", "./a/./b", "console.txt", "comma.txt"],
)
def test_ordinary_paths_pass_the_text_check(relative: str) -> None:
    assert relative_code(relative) is None


def test_twelve_parts_are_fine_thirteen_are_not() -> None:
    assert relative_code("/".join(["d"] * 12)) is None


def test_name_code_judges_one_part() -> None:
    assert name_code("readme.md") is None
    assert name_code("..") is BridgeCode.PARENT_PART
    assert name_code("prn.anything.here") is BridgeCode.RESERVED_NAME


def test_text_refusal_comes_before_any_lookup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _root(tmp_path)

    def no_lookup(*_a: object, **_k: object) -> str:
        raise AssertionError("looked up a path that should have been refused as text")

    monkeypatch.setattr(os.path, "realpath", no_lookup)
    assert _code(root.resolve("notes.txt:hidden")) is BridgeCode.ADS
    assert _code(root.resolve("..\\x")) is BridgeCode.PARENT_PART


# ---- step 2: the real path


def test_a_file_inside_resolves(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (tmp_path / "Work" / "sub").mkdir()
    (tmp_path / "Work" / "sub" / "a.txt").write_text("x")
    real = root.resolve("sub/a.txt")
    assert isinstance(real, str)
    assert Path(real) == (tmp_path / "Work" / "sub" / "a.txt").resolve()
    assert root.relative_name(real) == "sub/a.txt"
    assert root.depth(real) == 2
    assert root.resolve("") == root.path


def test_missing_is_not_found(tmp_path: Path) -> None:
    assert _code(_root(tmp_path).resolve("nope.txt")) is BridgeCode.NOT_FOUND


def test_a_sibling_with_the_same_prefix_is_not_inside(tmp_path: Path) -> None:
    root = _root(tmp_path)
    old = tmp_path / "Work-old"
    old.mkdir()
    (old / "x.txt").write_text("x")
    link = tmp_path / "Work" / "to-old"
    if not _can_symlink(tmp_path):
        pytest.skip("this account may not make symlinks")
    link.symlink_to(old, target_is_directory=True)
    assert _code(root.resolve("to-old/x.txt")) is BridgeCode.REPARSE_OUTSIDE


def test_a_symlink_out_is_refused_and_one_inside_is_followed(tmp_path: Path) -> None:
    if not _can_symlink(tmp_path):
        pytest.skip("this account may not make symlinks")
    root = _root(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret-ish")
    (tmp_path / "Work" / "out.txt").symlink_to(outside)
    (tmp_path / "Work" / "real.txt").write_text("fine")
    (tmp_path / "Work" / "in.txt").symlink_to(tmp_path / "Work" / "real.txt")
    assert _code(root.resolve("out.txt")) is BridgeCode.REPARSE_OUTSIDE
    inside = root.resolve("in.txt")
    assert isinstance(inside, str)
    assert root.relative_name(inside) == "real.txt"


def test_a_link_loop_is_refused_not_hung(tmp_path: Path) -> None:
    if not _can_symlink(tmp_path):
        pytest.skip("this account may not make symlinks")
    root = _root(tmp_path)
    work = tmp_path / "Work"
    (work / "a").symlink_to(work / "b")
    (work / "b").symlink_to(work / "a")
    assert _code(root.resolve("a")) in {BridgeCode.LINK_LOOP, BridgeCode.UNREADABLE, BridgeCode.NOT_FOUND}


def test_a_link_loop_error_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _root(tmp_path)

    def loop(*_a: object, **_k: object) -> str:
        raise OSError(40, "Too many levels of symbolic links")

    monkeypatch.setattr(os.path, "realpath", loop)
    assert _code(root.resolve("a")) is BridgeCode.LINK_LOOP

    def denied(*_a: object, **_k: object) -> str:
        raise PermissionError(13, "denied")

    monkeypatch.setattr(os.path, "realpath", denied)
    assert _code(root.resolve("a")) is BridgeCode.UNREADABLE


@on_windows
@pytest.mark.windows
def test_case_does_not_matter_on_windows(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (tmp_path / "Work" / "Sub").mkdir()
    (tmp_path / "Work" / "Sub" / "A.txt").write_text("x")
    upper = FolderRoot(root.path.upper())
    real = upper.resolve("sub/a.TXT")
    assert isinstance(real, str)
    assert upper.relative_name(real).lower() == "sub/a.txt"


@on_windows
@pytest.mark.windows
def test_a_junction_out_is_refused_and_one_inside_is_followed(tmp_path: Path) -> None:
    import _winapi  # noqa: PLC0415  # Windows only

    root = _root(tmp_path)
    outside = tmp_path / "Outside"
    outside.mkdir()
    (outside / "x.txt").write_text("x")
    inner = tmp_path / "Work" / "inner"
    inner.mkdir()
    (inner / "y.txt").write_text("y")
    _winapi.CreateJunction(str(outside), str(tmp_path / "Work" / "jout"))  # type: ignore[attr-defined,unused-ignore]  # Windows only
    _winapi.CreateJunction(str(inner), str(tmp_path / "Work" / "jin"))  # type: ignore[attr-defined,unused-ignore]  # Windows only
    assert _code(root.resolve("jout/x.txt")) is BridgeCode.REPARSE_OUTSIDE
    followed = root.resolve("jin/y.txt")
    assert isinstance(followed, str)
    assert root.relative_name(followed) == "inner/y.txt"


def _short_name(path: Path) -> str | None:
    buffer = ctypes.create_unicode_buffer(1024)
    got = ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, 1024)  # type: ignore[attr-defined,unused-ignore]
    return buffer.value if got and buffer.value != str(path) else None


@on_windows
@pytest.mark.windows
def test_a_short_name_resolves_to_the_long_name(tmp_path: Path) -> None:
    root = _root(tmp_path)
    long_dir = tmp_path / "Work" / "node_modules_long_folder"
    long_dir.mkdir()
    (long_dir / "a.txt").write_text("x")
    short = _short_name(long_dir)
    if short is None:
        pytest.skip("8.3 short names are off on this volume")
    real = root.resolve(f"{Path(short).name}/a.txt")
    assert isinstance(real, str)
    assert root.relative_name(real) == "node_modules_long_folder/a.txt"


@on_windows
@pytest.mark.windows
def test_a_real_data_stream_is_refused(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (tmp_path / "Work" / "a.txt").write_text("plain")
    with open(tmp_path / "Work" / "a.txt:hidden", "w", encoding="utf-8") as stream:
        stream.write("hidden words")
    assert _code(root.resolve("a.txt:hidden")) is BridgeCode.ADS
    assert isinstance(root.resolve("a.txt"), str)


# ---- picking a folder


def test_picking_a_folder(tmp_path: Path) -> None:
    root = _root(tmp_path)
    assert Path(root.path) == (tmp_path / "Work").resolve()


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ("relative/folder", BridgeCode.NOT_ABSOLUTE),
        ("\\\\?\\C:\\Work", BridgeCode.DEVICE_PATH),
        ("\\\\server\\share", BridgeCode.DEVICE_PATH if WINDOWS else BridgeCode.NOT_ABSOLUTE),
        ("C:\\Work\x00", BridgeCode.BAD_NAME),
    ],
)
def test_picking_refuses_odd_forms(raw: str, code: BridgeCode, tmp_path: Path) -> None:
    assert _code(FolderRoot.pick(raw, home=tmp_path, refused=())) is code


def test_picking_refuses_a_stream_and_a_long_path(tmp_path: Path) -> None:
    assert _code(FolderRoot.pick(f"{tmp_path}{os.sep}a:b", home=tmp_path / "h", refused=())) is BridgeCode.ADS
    long = f"{tmp_path}{os.sep}{'x' * 260}"
    assert _code(FolderRoot.pick(long, home=tmp_path / "h", refused=())) is BridgeCode.TOO_LONG


def test_picking_a_file_or_nothing(tmp_path: Path) -> None:
    (tmp_path / "f.txt").write_text("x")
    home = tmp_path / "h"
    assert _code(FolderRoot.pick(str(tmp_path / "f.txt"), home=home, refused=())) is BridgeCode.NOT_A_FOLDER
    assert _code(FolderRoot.pick(str(tmp_path / "none"), home=home, refused=())) is BridgeCode.NOT_FOUND


def test_picking_a_drive_root_is_refused(tmp_path: Path) -> None:
    anchor = Path(tmp_path.anchor)
    assert _code(FolderRoot.pick(str(anchor), home=tmp_path / "h", refused=())) is BridgeCode.FOLDER_REFUSED


def test_picking_home_or_above_it_is_refused_below_it_is_fine(tmp_path: Path) -> None:
    home = tmp_path / "Users" / "me"
    (home / "Projects").mkdir(parents=True)
    assert _code(FolderRoot.pick(str(home), home=home, refused=())) is BridgeCode.FOLDER_REFUSED
    assert _code(FolderRoot.pick(str(tmp_path / "Users"), home=home, refused=())) is BridgeCode.FOLDER_REFUSED
    assert isinstance(FolderRoot.pick(str(home / "Projects"), home=home, refused=()), FolderRoot)


def test_picking_a_system_place_or_inside_it_is_refused(tmp_path: Path) -> None:
    home = tmp_path / "Users" / "me"
    appdata = home / "AppData" / "Local" / "Thing"
    appdata.mkdir(parents=True)
    programs = tmp_path / "Program Files" / "App"
    programs.mkdir(parents=True)
    refused = system_places({"ProgramFiles": str(tmp_path / "Program Files")}, home)
    assert _code(FolderRoot.pick(str(appdata), home=home, refused=refused)) is BridgeCode.FOLDER_REFUSED
    assert _code(FolderRoot.pick(str(programs), home=home, refused=refused)) is BridgeCode.FOLDER_REFUSED
    sibling = tmp_path / "Program Files-mine"
    sibling.mkdir()
    assert isinstance(FolderRoot.pick(str(sibling), home=home, refused=refused), FolderRoot)


def test_system_places_name_the_system_folders(tmp_path: Path) -> None:
    places = system_places({"SystemRoot": "C:\\Windows", "ProgramData": "C:\\ProgramData"}, tmp_path)
    assert tmp_path / "AppData" in places
    assert Path("C:\\Windows") in places
    if not WINDOWS:
        assert Path("/etc") in places


@on_windows
@pytest.mark.windows
def test_the_real_windows_folders_are_refused() -> None:
    home = Path.home()
    refused = system_places(os.environ, home)
    for folder in (os.environ.get("SYSTEMROOT", "C:\\Windows"), "C:\\Program Files", str(home / "AppData")):
        if os.path.isdir(folder):
            assert _code(FolderRoot.pick(folder, home=home, refused=refused)) is BridgeCode.FOLDER_REFUSED
    assert _code(FolderRoot.pick("C:\\", home=home, refused=refused)) is BridgeCode.FOLDER_REFUSED
    assert _code(FolderRoot.pick(str(home), home=home, refused=refused)) is BridgeCode.FOLDER_REFUSED


# ---- property: whatever is accepted sits inside the folder

_PART = st.sampled_from(["a", "b", "..", ".", "sub", "x.txt", "C:", "con", "a:b", "", "\\", "/", " ", "~1"])


@settings(max_examples=300, deadline=None)
@given(st.lists(_PART, max_size=8))
def test_anything_accepted_is_inside_the_folder(
    tmp_path_factory: pytest.TempPathFactory, parts: list[str]
) -> None:
    base = tmp_path_factory.getbasetemp() / "prop"
    work = base / "Work"
    (work / "a" / "b").mkdir(parents=True, exist_ok=True)
    (work / "sub").mkdir(exist_ok=True)
    (work / "x.txt").write_text("x")
    root = FolderRoot.pick(str(work), home=base / "home", refused=())
    assert isinstance(root, FolderRoot)
    result = root.resolve("/".join(parts))
    if isinstance(result, str):
        root_parts = Path(os.path.normcase(root.path)).parts
        assert Path(os.path.normcase(result)).parts[: len(root_parts)] == root_parts


def test_a_name_with_a_hidden_character_is_refused() -> None:
    assert name_code("a\x01b") is BridgeCode.BAD_NAME
    assert name_code("a\x7fb") is BridgeCode.BAD_NAME


def test_a_drive_root_is_named_as_one(tmp_path: Path) -> None:
    from agentzaaheen.core.bridge.paths import is_drive_root  # noqa: PLC0415

    assert is_drive_root(tmp_path.anchor)
    assert not is_drive_root(str(tmp_path))
    if WINDOWS:
        assert is_drive_root("D:\\")
