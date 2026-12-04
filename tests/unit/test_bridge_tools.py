"""The Folder Bridge's named tools: list, read, search, walk; limits and the status (ADR-SEC-012, F18 1a)."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from agentzaaheen.core.bridge import (
    MAX_FILE_BYTES,
    MAX_LISTED,
    MAX_READ_BYTES,
    SENTENCES,
    BridgeCode,
    DenyList,
    EntryKind,
    FolderRoot,
    FolderSetting,
    FolderState,
    FolderStatus,
    Listing,
    Refusal,
    Search,
    TextFile,
    WalkTally,
    limits,
    list_dir,
    query_words,
    read_text,
    search_words,
    setting_refusal,
    text_encoding,
    tools,
    walk_for_index,
)
from agentzaaheen.core.bridge.limits import cut_text, online_only

WINDOWS = sys.platform == "win32"
DENY = DenyList()
FAKE_KEY = "sk-ant-api03-" + "A" * 40  # looks like a real key to the secret scan


@pytest.fixture
def work(tmp_path: Path) -> Path:
    folder = tmp_path / "Work"
    folder.mkdir()
    return folder


@pytest.fixture
def root(work: Path, tmp_path: Path) -> FolderRoot:
    picked = FolderRoot.pick(str(work), home=tmp_path / "home", refused=())
    assert isinstance(picked, FolderRoot)
    return picked


def _code(result: object) -> BridgeCode:
    assert isinstance(result, Refusal), result
    return result.code


def _read(root: FolderRoot, name: str, deny: DenyList = DENY) -> TextFile:
    found = read_text(root, name, deny)
    assert isinstance(found, TextFile), found
    return found


# ---- read


def test_reads_plain_text(root: FolderRoot, work: Path) -> None:
    (work / "notes.md").write_text("hello world", encoding="utf-8")
    found = _read(root, "notes.md")
    assert found == TextFile(name="notes.md", text="hello world", cut=False)


def test_reads_utf16_with_a_bom(root: FolderRoot, work: Path) -> None:
    (work / "w.txt").write_bytes("caf\u00e9 text".encode("utf-16"))
    assert _read(root, "w.txt").text == "caf\u00e9 text"


def test_reads_utf8_with_a_bom(root: FolderRoot, work: Path) -> None:
    (work / "b.txt").write_bytes(b"\xef\xbb\xbfhi")
    assert _read(root, "b.txt").text == "hi"


@pytest.mark.parametrize(
    "data",
    [
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR",
        b"MZ\x90\x00\x03",
        b"\xff\xfe\x00\x00h\x00\x00\x00",
        b"\xc3\x28 bad",
    ],
)
def test_binary_is_not_read(root: FolderRoot, work: Path, data: bytes) -> None:
    (work / "file.bin").write_bytes(data)
    assert _code(read_text(root, "file.bin", DENY)) is BridgeCode.BINARY


def test_a_utf8_file_broken_after_the_sniff_is_binary(root: FolderRoot, work: Path) -> None:
    (work / "late.txt").write_bytes(b"a" * (limits.SNIFF_BYTES + 10) + b"\xff\xfe")
    assert _code(read_text(root, "late.txt", DENY)) is BridgeCode.BINARY


def test_one_megabyte_is_read_one_more_byte_is_too_big(root: FolderRoot, work: Path) -> None:
    (work / "ok.txt").write_bytes(b"a" * MAX_FILE_BYTES)
    (work / "big.txt").write_bytes(b"a" * (MAX_FILE_BYTES + 1))
    assert len(_read(root, "ok.txt").text.encode()) == MAX_READ_BYTES  # a read returns at most 64 KB
    assert _code(read_text(root, "big.txt", DENY)) is BridgeCode.TOO_BIG


def test_a_read_returns_at_most_64_kb_and_says_it_was_cut(root: FolderRoot, work: Path) -> None:
    (work / "long.txt").write_text("\u00e9" * MAX_READ_BYTES, encoding="utf-8")
    found = _read(root, "long.txt")
    assert found.cut
    assert len(found.text.encode()) <= MAX_READ_BYTES
    whole = read_text(root, "long.txt", DENY, max_bytes=MAX_FILE_BYTES)
    assert isinstance(whole, TextFile)
    assert not whole.cut


def test_a_file_that_grows_while_read_is_too_big(
    root: FolderRoot, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = work / "grow.txt"
    target.write_text("small")
    real_open = tools._open

    def grow_then_open(path: str) -> int:
        with open(path, "ab") as f:
            f.write(b"a" * (MAX_FILE_BYTES + 1))
        return real_open(path)

    monkeypatch.setattr(tools, "_open", grow_then_open)
    assert _code(read_text(root, "grow.txt", DENY)) is BridgeCode.TOO_BIG


def test_a_secret_inside_an_ordinary_file_is_refused(root: FolderRoot, work: Path) -> None:
    (work / "readme.md").write_text(f"setup: export KEY={FAKE_KEY}\n", encoding="utf-8")
    assert _code(read_text(root, "readme.md", DENY)) is BridgeCode.SECRET_IN_FILE


def test_a_blocked_name_is_refused_before_reading(
    root: FolderRoot, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (work / ".env").write_text("A=1")

    def no_open(_path: str) -> int:
        raise AssertionError("opened a blocked file")

    monkeypatch.setattr(tools, "_open", no_open)
    assert _code(read_text(root, ".env", DENY)) is BridgeCode.BLOCKED_NAME
    assert _code(read_text(root, ".ENV", DENY)) is BridgeCode.BLOCKED_NAME


def test_an_unblocked_file_is_read_but_still_scanned(root: FolderRoot, work: Path) -> None:
    (work / ".env.example").write_text("A=changeme")
    (work / ".env").write_text(f"KEY={FAKE_KEY}")
    lifted = DenyList(unblocked=frozenset({".env.example", ".env"}))
    assert _read(root, ".env.example", lifted).text == "A=changeme"
    assert _code(read_text(root, ".env", lifted)) is BridgeCode.SECRET_IN_FILE


def test_a_folder_or_missing_file_is_refused(root: FolderRoot, work: Path) -> None:
    (work / "sub").mkdir()
    assert _code(read_text(root, "sub", DENY)) is BridgeCode.NOT_A_FILE
    assert _code(read_text(root, "nope.txt", DENY)) is BridgeCode.NOT_FOUND
    assert _code(read_text(root, "../x", DENY)) is BridgeCode.PARENT_PART


def test_a_file_swapped_between_the_check_and_the_open_is_refused(
    root: FolderRoot, work: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (work / "a.txt").write_text("checked file")
    other = tmp_path / "other.txt"
    other.write_text("a different file")
    real_open = tools._open

    def swap_then_open(path: str) -> int:
        os.replace(other, path)  # another file takes its place after the checks
        return real_open(path)

    monkeypatch.setattr(tools, "_open", swap_then_open)
    assert _code(read_text(root, "a.txt", DENY)) is BridgeCode.CHANGED_WHILE_READING


def test_a_file_swapped_for_a_link_out_is_refused(
    root: FolderRoot, work: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (work / "a.txt").write_text("checked")
    secret = tmp_path / "outside.txt"
    secret.write_text("outside words")
    try:
        (tmp_path / "probe").symlink_to(secret)
    except OSError:
        pytest.skip("this account may not make symlinks")
    real_open = tools._open

    def link_then_open(path: str) -> int:
        os.remove(path)
        os.symlink(secret, path)
        return real_open(path)

    monkeypatch.setattr(tools, "_open", link_then_open)
    result = read_text(root, "a.txt", DENY)
    assert _code(result) in {BridgeCode.CHANGED_WHILE_READING, BridgeCode.UNREADABLE}


def test_an_open_or_read_error_is_unreadable(
    root: FolderRoot, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (work / "a.txt").write_text("x")

    def refuse(_path: str) -> int:
        raise PermissionError(13, "denied")

    monkeypatch.setattr(tools, "_open", refuse)
    assert _code(read_text(root, "a.txt", DENY)) is BridgeCode.UNREADABLE
    monkeypatch.undo()

    def broken_read(_fd: int, _n: int) -> bytes:
        raise OSError(5, "I/O error")

    monkeypatch.setattr(os, "read", broken_read)
    assert _code(read_text(root, "a.txt", DENY)) is BridgeCode.UNREADABLE


def test_a_stat_error_is_unreadable(root: FolderRoot, work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (work / "a.txt").write_text("x")
    real_stat = os.stat

    def odd_stat(path: Any, *a: Any, **k: Any) -> os.stat_result:
        if str(path).endswith("a.txt"):
            raise PermissionError(13, "denied")
        return real_stat(path, *a, **k)

    monkeypatch.setattr(os, "stat", odd_stat)
    assert _code(read_text(root, "a.txt", DENY)) is BridgeCode.UNREADABLE


def test_a_file_gone_after_the_path_check_is_not_found(
    root: FolderRoot, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (work / "a.txt").write_text("x")
    real_stat = os.stat

    def gone(path: Any, *a: Any, **k: Any) -> os.stat_result:
        if str(path).endswith("a.txt"):
            raise FileNotFoundError(2, "gone")
        return real_stat(path, *a, **k)

    monkeypatch.setattr(os, "stat", gone)
    assert _code(read_text(root, "a.txt", DENY)) is BridgeCode.NOT_FOUND


def test_an_online_only_file_is_not_downloaded(
    root: FolderRoot, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (work / "cloud.txt").write_text("x")
    monkeypatch.setattr(tools, "online_only", lambda _s: True)
    assert _code(read_text(root, "cloud.txt", DENY)) is BridgeCode.ONLINE_ONLY


def test_online_only_reads_the_windows_attributes() -> None:
    assert online_only(SimpleNamespace(st_file_attributes=0x400000))  # type: ignore[arg-type]
    assert online_only(SimpleNamespace(st_file_attributes=0x1000))  # type: ignore[arg-type]
    assert not online_only(SimpleNamespace(st_file_attributes=0x20))  # type: ignore[arg-type]
    assert not online_only(SimpleNamespace())  # type: ignore[arg-type]


def _short_name(path: Path) -> str | None:
    buffer = ctypes.create_unicode_buffer(1024)
    got = ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, 1024)  # type: ignore[attr-defined,unused-ignore]
    return buffer.value if got and buffer.value != str(path) else None


@pytest.mark.skipif(not WINDOWS, reason="needs a real Windows file system")
@pytest.mark.windows
def test_a_short_name_cannot_dodge_the_deny_list(root: FolderRoot, work: Path) -> None:
    blocked = work / "node_modules"
    blocked.mkdir()
    (blocked / "a.txt").write_text("x")
    short = _short_name(blocked)
    if short is None:
        pytest.skip("8.3 short names are off on this volume")
    assert _code(read_text(root, f"{Path(short).name}/a.txt", DENY)) is BridgeCode.BLOCKED_NAME


@pytest.mark.skipif(not WINDOWS, reason="needs a real Windows file system")
@pytest.mark.windows
def test_a_real_data_stream_is_never_read(root: FolderRoot, work: Path) -> None:
    (work / "a.txt").write_text("plain")
    with open(work / "a.txt:hidden", "w", encoding="utf-8") as stream:
        stream.write("hidden words")
    assert _code(read_text(root, "a.txt:hidden", DENY)) is BridgeCode.ADS
    listing = list_dir(root, "", DENY)
    assert isinstance(listing, Listing)
    assert [e.name for e in listing.entries] == ["a.txt"]
    assert _read(root, "a.txt").text == "plain"


# ---- list


def test_lists_a_folder_sorted_with_what_would_be_refused(root: FolderRoot, work: Path) -> None:
    (work / "b.txt").write_text("b")
    (work / "A.md").write_text("a")
    (work / ".env").write_text("x")
    (work / "sub").mkdir()
    (work / "big.log").write_bytes(b"a" * (MAX_FILE_BYTES + 1))
    listing = list_dir(root, "", DENY)
    assert isinstance(listing, Listing)
    assert not listing.cut
    by_name = {e.name: e for e in listing.entries}
    assert [e.name for e in listing.entries] == [".env", "A.md", "b.txt", "big.log", "sub"]
    assert by_name[".env"].refused is BridgeCode.BLOCKED_NAME
    assert by_name["A.md"].kind is EntryKind.FILE
    assert by_name["A.md"].size == 1
    assert by_name["A.md"].refused is None
    assert by_name["sub"].kind is EntryKind.FOLDER
    assert by_name["big.log"].refused is BridgeCode.TOO_BIG


def test_a_listing_stops_at_500_and_says_so(root: FolderRoot, work: Path) -> None:
    for n in range(MAX_LISTED + 1):
        (work / f"f{n:04}.txt").write_text("x")
    listing = list_dir(root, "", DENY)
    assert isinstance(listing, Listing)
    assert len(listing.entries) == MAX_LISTED
    assert listing.cut


def test_listing_a_blocked_folder_or_a_file_is_refused(root: FolderRoot, work: Path) -> None:
    (work / ".git").mkdir()
    (work / "f.txt").write_text("x")
    assert _code(list_dir(root, ".git", DENY)) is BridgeCode.BLOCKED_NAME
    assert _code(list_dir(root, "f.txt", DENY)) is BridgeCode.NOT_A_FOLDER
    assert _code(list_dir(root, "C:\\Windows", DENY)) is BridgeCode.NOT_RELATIVE


def test_a_listing_names_the_folder_inside(root: FolderRoot, work: Path) -> None:
    (work / "sub").mkdir()
    (work / "sub" / "x.txt").write_text("x")
    listing = list_dir(root, "sub", DENY)
    assert isinstance(listing, Listing)
    assert listing.folder == "sub"
    assert [e.name for e in listing.entries] == ["x.txt"]


def test_a_listing_that_cannot_be_read_is_unreadable(
    root: FolderRoot, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_path: str) -> Any:
        raise PermissionError(13, "denied")

    monkeypatch.setattr(os, "scandir", refuse)
    assert _code(list_dir(root, "", DENY)) is BridgeCode.UNREADABLE


def test_links_in_a_listing(root: FolderRoot, work: Path, tmp_path: Path) -> None:
    outside = tmp_path / "out.txt"
    outside.write_text("x")
    (work / "real.txt").write_text("y")
    (work / "keys.txt").write_text("z")
    try:
        (work / "zout").symlink_to(outside)
    except OSError:
        pytest.skip("this account may not make symlinks")
    (work / "zin").symlink_to(work / "real.txt")
    (work / "zloop").symlink_to(work / "zloop")
    listing = list_dir(root, "", DenyList(own=("real*",)))
    assert isinstance(listing, Listing)
    by_name = {e.name: e for e in listing.entries}
    assert by_name["zout"].kind is EntryKind.LINK_NOT_FOLLOWED
    assert by_name["zout"].refused is BridgeCode.REPARSE_OUTSIDE
    assert by_name["zin"].kind is EntryKind.FILE
    assert by_name["zin"].refused is BridgeCode.BLOCKED_NAME  # judged on where it leads
    assert by_name["zloop"].kind is EntryKind.LINK_NOT_FOLLOWED


def test_an_entry_with_an_odd_name_or_stat_error(monkeypatch: pytest.MonkeyPatch, root: FolderRoot) -> None:
    odd = SimpleNamespace(name="con.txt")
    assert tools._entry(root, "con.txt", odd, DENY).refused is BridgeCode.RESERVED_NAME  # type: ignore[arg-type]

    class Broken:
        name = "x.txt"

        def is_symlink(self) -> bool:
            return False

        def is_junction(self) -> bool:
            return False

        def is_dir(self, *, follow_symlinks: bool = True) -> bool:
            raise PermissionError(13, "denied")

    entry = tools._entry(root, "x.txt", Broken(), DENY)  # type: ignore[arg-type]
    assert entry.refused is BridgeCode.UNREADABLE

    class Device(Broken):
        def is_dir(self, *, follow_symlinks: bool = True) -> bool:
            return False

        def is_file(self, *, follow_symlinks: bool = True) -> bool:
            return False

    assert tools._entry(root, "x.txt", Device(), DENY).kind is EntryKind.OTHER  # type: ignore[arg-type]

    class Cloud(Device):
        def is_file(self, *, follow_symlinks: bool = True) -> bool:
            return True

        def stat(self, *, follow_symlinks: bool = True) -> Any:
            return SimpleNamespace(st_size=3, st_file_attributes=0x400000)

    assert tools._entry(root, "x.txt", Cloud(), DENY).refused is BridgeCode.ONLINE_ONLY  # type: ignore[arg-type]


@pytest.mark.skipif(not WINDOWS, reason="needs a real Windows file system")
@pytest.mark.windows
def test_a_junction_out_is_listed_as_not_followed(root: FolderRoot, work: Path, tmp_path: Path) -> None:
    import _winapi  # noqa: PLC0415  # Windows only

    outside = tmp_path / "Outside"
    outside.mkdir()
    _winapi.CreateJunction(str(outside), str(work / "jout"))  # type: ignore[attr-defined,unused-ignore]  # Windows only
    listing = list_dir(root, "", DENY)
    assert isinstance(listing, Listing)
    assert listing.entries[0].kind is EntryKind.LINK_NOT_FOLLOWED
    tally = WalkTally()
    assert list(walk_for_index(root, DENY, tally)) == []
    assert tally.links_not_followed == 1


# ---- walk


def test_walk_reads_text_and_counts_the_rest(root: FolderRoot, work: Path) -> None:
    (work / "a.md").write_text("alpha")
    (work / "sub").mkdir()
    (work / "sub" / "b.txt").write_text("beta")
    (work / ".git").mkdir()
    (work / ".git" / "config").write_text("x")
    (work / "pic.png").write_bytes(b"\x89PNG\x00\x00")
    (work / "big.txt").write_bytes(b"a" * (MAX_FILE_BYTES + 1))
    (work / "leak.md").write_text(f"KEY={FAKE_KEY}")
    (work / "huge.md").write_text("b" * (MAX_READ_BYTES + 10))
    tally = WalkTally()
    found = {f.name: f for f in walk_for_index(root, DENY, tally)}
    assert set(found) == {"a.md", "sub/b.txt", "huge.md"}
    assert not found["huge.md"].cut  # the index gets the whole file, up to 1 MB
    assert (tally.indexed, tally.blocked, tally.binary, tally.too_big) == (3, 2, 1, 1)
    assert not tally.cut


def test_walk_never_follows_links(root: FolderRoot, work: Path, tmp_path: Path) -> None:
    outside = tmp_path / "Outside"
    outside.mkdir()
    (outside / "x.txt").write_text("outside")
    (work / "in.txt").write_text("in")
    try:
        (work / "lout").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("this account may not make symlinks")
    (work / "lin").symlink_to(work / "in.txt")
    tally = WalkTally()
    assert [f.name for f in walk_for_index(root, DENY, tally)] == ["in.txt"]
    assert tally.links_not_followed == 2


def test_walk_stops_at_the_depth_limit(root: FolderRoot, work: Path) -> None:
    deep = work
    for n in range(13):
        deep /= f"d{n}"
    deep.mkdir(parents=True)
    (deep.parent / "near.txt").write_text("x")
    (work / "d0" / "top.txt").write_text("y")
    tally = WalkTally()
    names = [f.name for f in walk_for_index(root, DENY, tally)]
    assert names == ["d0/top.txt"]
    assert tally.too_deep == 1


def test_walk_stops_at_the_file_limit(root: FolderRoot, work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for n in range(5):
        (work / f"f{n}.txt").write_text("x")
    monkeypatch.setattr(tools, "MAX_FILES", 3)
    tally = WalkTally()
    assert len(list(walk_for_index(root, DENY, tally))) == 3
    assert tally.cut


def test_walk_counts_an_unreadable_folder_and_odd_files(
    root: FolderRoot, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (work / "a.txt").write_text("x")
    monkeypatch.setattr(tools, "_sorted_entries", lambda _p: Refusal(BridgeCode.UNREADABLE))
    tally = WalkTally()
    assert list(walk_for_index(root, DENY, tally)) == []
    assert tally.unreadable == 1


def test_walk_counts_a_file_refused_for_another_reason(
    root: FolderRoot, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (work / "a.txt").write_text("x")
    (work / "b.txt").write_text("x")
    monkeypatch.setattr(tools, "online_only", lambda _s: True)
    tally = WalkTally()
    assert list(walk_for_index(root, DENY, tally)) == []
    assert tally.online_only == 2
    tally.refused(BridgeCode.CHANGED_WHILE_READING)
    assert tally.unreadable == 1


def test_walk_skips_reserved_names_and_non_files(monkeypatch: pytest.MonkeyPatch, root: FolderRoot) -> None:
    class Odd:
        def __init__(self, name: str, *, is_file: bool) -> None:
            self.name = name
            self.path = name
            self._file = is_file

        def is_symlink(self) -> bool:
            return False

        def is_junction(self) -> bool:
            return False

        def is_dir(self, *, follow_symlinks: bool = True) -> bool:
            return False

        def is_file(self, *, follow_symlinks: bool = True) -> bool:
            return self._file

    monkeypatch.setattr(
        tools, "_sorted_entries", lambda _p: [Odd("nul", is_file=True), Odd("fifo", is_file=False)]
    )
    tally = WalkTally()
    assert list(walk_for_index(root, DENY, tally)) == []
    assert tally.unreadable == 1


# ---- search


def test_search_finds_lines_with_every_word(root: FolderRoot, work: Path) -> None:
    (work / "a.md").write_text("first line\nThe Sign-in page is slow\nsign in again\n")
    (work / ".env").write_text("sign page")
    found = search_words(root, DENY, "SIGN page")
    assert isinstance(found, Search)
    assert [(h.name, h.line) for h in found.hits] == [("a.md", 2)]
    assert found.hits[0].text == "The Sign-in page is slow"
    assert not found.cut


def test_search_never_returns_a_blocked_or_secret_file(root: FolderRoot, work: Path) -> None:
    (work / "keys").mkdir()
    (work / "keys" / "a.txt").write_text("needle")
    (work / "s.md").write_text(f"needle {FAKE_KEY}")
    found = search_words(root, DENY, "needle")
    assert isinstance(found, Search)
    assert found.hits == ()


def test_search_stops_at_50_hits(root: FolderRoot, work: Path) -> None:
    (work / "a.txt").write_text("hit\n" * 60)
    found = search_words(root, DENY, "hit")
    assert isinstance(found, Search)
    assert len(found.hits) == tools.MAX_HITS
    assert found.cut


@pytest.mark.parametrize("query", ["", "   ", "a b c d e f g h i j k", "x" * 41, "drop;table", "a/b"])
def test_odd_searches_are_refused(query: str, root: FolderRoot) -> None:
    assert _code(query_words(query)) is BridgeCode.BAD_QUERY
    assert _code(search_words(root, DENY, query)) is BridgeCode.BAD_QUERY


def test_query_words_fold_case() -> None:
    assert query_words("Sign PAGE") == ("sign", "page")


# ---- limits helpers


def test_text_encoding_rules() -> None:
    assert text_encoding(b"plain") == "utf-8"
    assert text_encoding(b"caf\xc3") == "utf-8"  # a character cut at the end of the sniff is fine
    assert text_encoding(b"\xff\xfeh\x00") == "utf-16"
    assert text_encoding(b"\xfe\xff\x00h") == "utf-16"
    assert text_encoding(b"\xef\xbb\xbfx") == "utf-8-sig"
    assert text_encoding(b"\x00\x00\xfe\xff") is None
    assert text_encoding(b"a\x00b") is None


def test_cut_text_keeps_whole_characters() -> None:
    assert cut_text("abc", 10) == ("abc", False)
    text, cut = cut_text("\u00e9\u00e9\u00e9", 5)
    assert (text, cut) == ("\u00e9\u00e9", True)


# ---- what may leave: the status, and the settings


def test_status_from_a_walk(root: FolderRoot, work: Path) -> None:
    (work / "a.md").write_text("x")
    (work / ".env").write_text("x")
    tally = WalkTally()
    list(walk_for_index(root, DENY, tally))
    status = FolderStatus.from_tally(FolderSetting.LOCAL_ONLY, tally)
    assert status.state is FolderState.READY
    assert (status.indexed, status.blocked) == (1, 1)
    assert FolderStatus.from_tally(FolderSetting.OFF, tally).state is FolderState.OFF


def test_the_status_can_hold_no_words_at_all() -> None:
    allowed = {int, bool, FolderState, FolderSetting}
    for name, field in FolderStatus.model_fields.items():
        assert field.annotation in allowed, f"{name} could carry free text"
    with pytest.raises(ValidationError):
        FolderStatus(state=FolderState.READY, setting=FolderSetting.LOCAL_ONLY, note="a file name")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        FolderStatus(state="secret.txt", setting=FolderSetting.LOCAL_ONLY)
    with pytest.raises(ValidationError):
        FolderStatus(state=FolderState.READY, setting=FolderSetting.LOCAL_ONLY, indexed=-1)


def test_only_off_and_local_only_are_built() -> None:
    assert setting_refusal(FolderSetting.OFF) is None
    assert setting_refusal(FolderSetting.LOCAL_ONLY) is None
    assert _code(setting_refusal(FolderSetting.OUR_SERVER)) is BridgeCode.MODE_NOT_BUILT
    assert _code(setting_refusal(FolderSetting.CLOUD)) is BridgeCode.MODE_NOT_BUILT


def test_every_code_has_a_plain_english_sentence() -> None:
    assert set(SENTENCES) == set(BridgeCode)
    for code, sentence in SENTENCES.items():
        assert sentence.endswith("."), code
        assert code.value.startswith("bridge.")


def test_a_file_deeper_than_the_limit_is_refused(
    root: FolderRoot, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (work / "a.txt").write_text("x")
    monkeypatch.setattr(tools, "MAX_DEPTH", 0)
    assert _code(read_text(root, "a.txt", DENY)) is BridgeCode.TOO_DEEP
