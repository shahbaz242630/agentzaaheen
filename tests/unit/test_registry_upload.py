"""Reading an uploaded plugin zip in memory (ADR-041 slice 4a): what is shown, what is refused."""

import hashlib
import io
import json
import struct
import zipfile
from collections.abc import Mapping

import pytest

from agentzaaheen.core.registry import FileKind, Invocation, Layout, McpKind, read_upload
from agentzaaheen.core.registry import upload as upload_module
from agentzaaheen.core.registry.files import ItemError

MANIFEST = ".claude-plugin/plugin.json"
SKILL = "---\nname: tidy-notes\ndescription: Tidy a set of notes.\n---\n# Tidy\n\nSteps.\n"


def zipped(files: Mapping[str, bytes | str], *, method: int = zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=method) as archive:
        for path, content in files.items():
            info = zipfile.ZipInfo(path)
            info.filename = path  # as given: on Windows ZipInfo would turn a backslash into '/'
            info.compress_type = method
            archive.writestr(info, content.encode("utf-8") if isinstance(content, str) else content)
    return buffer.getvalue()


def manifest(**fields: object) -> str:
    return json.dumps({"name": "note-tools", "description": "Tools for notes.", "version": "1.2.0", **fields})


def bundle(**extra: bytes | str) -> dict[str, bytes | str]:
    return {MANIFEST: manifest(), "skills/tidy-notes/SKILL.md": SKILL, **extra}


def refused(data: bytes) -> ItemError:
    with pytest.raises(ItemError) as caught:
        read_upload(data)
    return caught.value


# ---------------------------------------------------------------- what is shown


def test_a_plain_bundle_is_read_with_its_skill_and_every_file() -> None:
    found = read_upload(zipped(bundle(**{"README.md": "# Notes\n"})))
    assert (found.name, found.description, found.version, found.layout) == (
        "note-tools",
        "Tools for notes.",
        "1.2.0",
        Layout.CLAUDE,
    )
    assert [f.path for f in found.files] == [MANIFEST, "README.md", "skills/tidy-notes/SKILL.md"]
    kinds = {f.path: f.kind for f in found.files}
    assert kinds == {
        MANIFEST: FileKind.MANIFEST,
        "README.md": FileKind.TEXT,
        "skills/tidy-notes/SKILL.md": FileKind.SKILL,
    }
    readme = next(f for f in found.files if f.path == "README.md")
    assert readme.text == "# Notes\n"
    assert readme.sha256 == hashlib.sha256(b"# Notes\n").hexdigest()
    assert readme.size == len(b"# Notes\n")
    (skill,) = found.skills
    assert (skill.folder, skill.id, skill.invocation, skill.problem) == (
        "skills/tidy-notes",
        "tidy-notes",
        Invocation.AUTO,
        None,
    )
    assert skill.fingerprint is not None
    assert (found.hooks, found.scripts, found.mcp_servers) == (False, 0, ())


def test_a_zip_of_the_folder_itself_is_read_from_inside_it() -> None:
    inner = read_upload(zipped({f"note-tools/{path}": content for path, content in bundle().items()}))
    assert inner.name == "note-tools"
    assert [f.path for f in inner.files] == [MANIFEST, "skills/tidy-notes/SKILL.md"]
    assert inner.fingerprint == read_upload(zipped(bundle())).fingerprint


def test_codex_and_cursor_layouts_are_read() -> None:
    for layout in (Layout.CODEX, Layout.CURSOR):
        found = read_upload(zipped({f".{layout.value}-plugin/plugin.json": manifest()}))
        assert found.layout is layout


def test_the_fingerprint_changes_with_any_byte() -> None:
    first = read_upload(zipped(bundle(**{"a.txt": "one"}))).fingerprint
    assert read_upload(zipped(bundle(**{"a.txt": "one"}))).fingerprint == first
    assert read_upload(zipped(bundle(**{"a.txt": "two"}))).fingerprint != first
    assert read_upload(zipped(bundle(**{"b.txt": "one"}))).fingerprint != first


def test_hooks_scripts_commands_and_agents_are_shown_for_what_they_are() -> None:
    extra: dict[str, bytes | str] = {
        "hooks/hooks.json": '{"hooks": {}}',
        "scripts/run.sh": "#!/bin/sh\necho hi\n",
        "tool.py": "print('hi')\n",
        "bin/tool": "#!/usr/bin/env python\n",
        "commands/tidy.md": "# Tidy\n",
        "agents/helper.md": "# Helper\n",
        "skills/tidy-notes/helper.ps1": "Write-Host hi\n",
        "logo.png": b"\x89PNG\r\n\x1a\n\x00\x00",
    }
    found = read_upload(zipped(bundle(**extra)))
    kinds = {f.path: f.kind for f in found.files}
    assert kinds["hooks/hooks.json"] is FileKind.HOOK
    assert kinds["scripts/run.sh"] is FileKind.SCRIPT
    assert kinds["tool.py"] is FileKind.SCRIPT
    assert kinds["bin/tool"] is FileKind.SCRIPT  # a #! line makes it code, whatever its name
    assert kinds["skills/tidy-notes/helper.ps1"] is FileKind.SCRIPT  # code inside a skill is still code
    assert kinds["commands/tidy.md"] is FileKind.COMMAND
    assert kinds["agents/helper.md"] is FileKind.AGENT
    assert kinds["logo.png"] is FileKind.BINARY
    assert next(f for f in found.files if f.path == "logo.png").text is None
    assert found.hooks is True
    assert found.scripts == 4


def test_hooks_named_only_in_the_manifest_count() -> None:
    found = read_upload(zipped({MANIFEST: manifest(hooks="./my-hooks.json"), "my-hooks.json": "{}"}))
    assert found.hooks is True


def test_mcp_servers_are_shown_by_kind_never_called() -> None:
    servers = {
        "mcpServers": {
            "docs": {"type": "http", "url": "https://mcp.example.com/mcp"},
            "local": {"command": "npx", "args": ["-y", "some-server"]},
            "odd": {"something": "else"},
            "list": ["not", "a", "mapping"],
        }
    }
    found = read_upload(zipped(bundle(**{".mcp.json": json.dumps(servers)})))
    shown = {s.name: (s.kind, s.url, s.command) for s in found.mcp_servers}
    assert shown == {
        "docs": (McpKind.WEB, "https://mcp.example.com/mcp", None),
        "local": (McpKind.COMMAND, None, "npx -y some-server"),
        "odd": (McpKind.UNKNOWN, None, None),
        "list": (McpKind.UNKNOWN, None, None),
    }
    assert {f.path: f.kind for f in found.files}[".mcp.json"] is FileKind.MCP


def test_mcp_servers_inline_or_in_a_named_file() -> None:
    inline = read_upload(zipped({MANIFEST: manifest(mcpServers={"docs": {"url": "https://a.example/mcp"}})}))
    assert [s.name for s in inline.mcp_servers] == ["docs"]
    named = read_upload(
        zipped(
            {
                MANIFEST: manifest(mcpServers="./servers.json"),
                "servers.json": json.dumps({"mcpServers": {"x": {"url": "https://b.example"}}}),
            }
        )
    )
    assert [s.name for s in named.mcp_servers] == ["x"]
    assert {f.path: f.kind for f in named.files}["servers.json"] is FileKind.MCP
    missing = read_upload(zipped({MANIFEST: manifest(mcpServers="./nowhere.json")}))
    assert missing.mcp_servers == ()


def test_a_bad_skill_is_shown_with_why_and_the_rest_still_reads() -> None:
    found = read_upload(
        zipped(
            bundle(
                **{
                    "skills/broken/SKILL.md": "no header here",
                    "skills/other-name/SKILL.md": SKILL,  # named tidy-notes, folder other-name
                }
            )
        )
    )
    problems = {s.folder: s.problem for s in found.skills}
    assert problems["skills/tidy-notes"] is None
    assert "header" in (problems["skills/broken"] or "")
    assert "folder" in (problems["skills/other-name"] or "")


def test_two_skills_with_one_name_are_both_marked() -> None:
    found = read_upload(zipped(bundle(**{"more/tidy-notes/SKILL.md": SKILL})))
    assert len(found.skills) == 2
    assert all("also called 'tidy-notes'" in (s.problem or "") for s in found.skills)


def test_text_is_kept_within_the_limits_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(upload_module, "MAX_KEPT_TEXT", 10)
    found = read_upload(zipped(bundle(**{"short.txt": "tiny", "long.txt": "x" * 11})))
    texts = {f.path: f.text for f in found.files}
    assert texts["short.txt"] == "tiny"
    assert texts["long.txt"] is None
    monkeypatch.setattr(upload_module, "MAX_KEPT_TEXT", 1000)
    monkeypatch.setattr(upload_module, "MAX_KEPT_TOTAL", len(manifest()) + 4)
    found = read_upload(zipped({MANIFEST: manifest(), "a.txt": "abcd", "b.txt": "efgh"}))
    texts = {f.path: f.text for f in found.files}
    assert (texts[MANIFEST], texts["a.txt"], texts["b.txt"]) == (manifest(), "abcd", None)


def test_hidden_marks_are_made_visible_and_line_endings_plain() -> None:
    sneaky = "access = 'user' \u202e } if admin { \u202c\r\nnext\x07\n"
    found = read_upload(zipped(bundle(**{"notes.txt": "\ufeff" + sneaky})))
    text = next(f for f in found.files if f.path == "notes.txt").text
    assert text == "access = 'user' [U+202E] } if admin { [U+202C]\nnext[U+0007]\n"
    described = read_upload(zipped({MANIFEST: manifest(description="Safe\u200b tools")}))
    assert described.description == "Safe[U+200B] tools"


def test_macos_extras_are_skipped() -> None:
    found = read_upload(zipped(bundle(**{"__MACOSX/._plugin.json": b"\x00", ".DS_Store": b"\x00"})))
    assert all("MACOSX" not in f.path and "DS_Store" not in f.path for f in found.files)


def test_a_folder_entry_is_not_a_file() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("skills/", "")
        archive.writestr(MANIFEST, manifest())
    assert [f.path for f in read_upload(buffer.getvalue()).files] == [MANIFEST]


def test_a_stored_zip_is_read() -> None:
    assert read_upload(zipped(bundle(), method=zipfile.ZIP_STORED)).name == "note-tools"


# ---------------------------------------------------------------- what is refused


def test_not_a_zip_or_empty_or_without_a_manifest_is_refused() -> None:
    assert refused(b"just text").code == "upload.not_zip"
    assert refused(zipped({})).code == "upload.empty"
    assert refused(zipped({"README.md": "hi"})).code == "registry.no_manifest"
    two_tops = {"a/.claude-plugin/plugin.json": manifest(), "b/x.txt": "hi"}
    assert refused(zipped(two_tops)).code == "registry.no_manifest"


@pytest.mark.parametrize(
    "path",
    [
        "../evil.txt",
        "skills/../../evil.txt",
        "/etc/passwd",
        "C:/Windows/evil.txt",
        "skills\\evil.txt",
        "a//b.txt",
        "./a.txt",
        "a/./b.txt",
        "bad\x01name.txt",
        "file.txt:hidden",
        "evil\u202etxt.exe",
        "a" * 201,
        "/".join(["d"] * 12) + "/f.txt",
    ],
)
def test_unsafe_paths_refuse_the_whole_upload(path: str) -> None:
    assert refused(zipped(bundle(**{path: "x"}))).code == "upload.bad_path"


def test_paths_that_differ_only_in_case_are_refused() -> None:
    assert refused(zipped(bundle(**{"Notes.txt": "a", "notes.txt": "b"}))).code == "upload.duplicate_path"
    assert refused(zipped(bundle(**{"notes.txt": "a", "Notes.txt": "b"}))).code == "upload.duplicate_path"


def test_a_link_is_refused() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(MANIFEST, manifest())
        link = zipfile.ZipInfo("secrets.txt")
        link.external_attr = 0o120777 << 16
        archive.writestr(link, "/home/user/.ssh/id_rsa")
    assert refused(buffer.getvalue()).code == "upload.link"


def test_an_encrypted_entry_is_refused() -> None:
    data = bytearray(zipped(bundle()))
    # Set the "encrypted" flag on every entry, in the local and central headers.
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        start = data.find(signature)
        while start != -1:
            (flags,) = struct.unpack_from("<H", data, start + offset)
            struct.pack_into("<H", data, start + offset, flags | 0x1)
            start = data.find(signature, start + 4)
    assert refused(bytes(data)).code == "upload.encrypted"


def test_other_packing_methods_are_refused() -> None:
    assert refused(zipped(bundle(), method=zipfile.ZIP_BZIP2)).code == "upload.unsupported"


def test_size_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(upload_module, "MAX_ZIP_BYTES", 100)
    assert (
        refused(zipped(bundle(**{"big.txt": "x" * 500}), method=zipfile.ZIP_STORED)).code == "upload.too_big"
    )
    monkeypatch.setattr(upload_module, "MAX_ZIP_BYTES", 5 * 1024 * 1024)
    monkeypatch.setattr(upload_module, "MAX_FILE_BYTES", 1000)
    assert refused(zipped(bundle(**{"big.txt": "x" * 1001}))).code == "upload.too_big"
    monkeypatch.setattr(upload_module, "MAX_TOTAL_BYTES", 1500)
    many = {f"part{i}.txt": "x" * 900 for i in range(2)}
    assert refused(zipped(bundle(**many))).code == "upload.too_big"


def test_too_many_entries_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(upload_module, "MAX_ENTRIES", 3)
    assert refused(zipped(bundle(**{"a.txt": "a", "b.txt": "b"}))).code == "upload.too_many_files"


def test_a_bomb_that_lies_about_its_size_stops_at_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(upload_module, "MAX_FILE_BYTES", 10_000)
    data = bytearray(zipped(bundle(**{"bomb.txt": "\0" * 1_000_000})))
    # Claim the bomb is 10 bytes, in both headers: reading must not trust the claim.
    name = b"bomb.txt"
    for signature, size_at, name_at in ((b"PK\x03\x04", 22, 30), (b"PK\x01\x02", 24, 46)):
        start = data.find(signature)
        while start != -1:
            if data[start + name_at : start + name_at + len(name)] == name:
                struct.pack_into("<I", data, start + size_at, 10)
            start = data.find(signature, start + 4)
    assert refused(bytes(data)).code in {"upload.broken", "upload.too_big"}


def test_a_damaged_entry_is_refused() -> None:
    data = bytearray(zipped(bundle(**{"notes.txt": "hello " * 200})))
    start = data.find(b"notes.txt", data.find(b"PK\x03\x04", data.find(b"notes.txt") - 40))
    data[start + 20 : start + 40] = b"\xff" * 20  # corrupt the packed bytes
    assert refused(bytes(data)).code in {"upload.broken", "upload.not_zip"}


def test_a_secret_in_the_manifest_or_mcp_file_refuses_the_upload() -> None:
    key = "sk-ant-api03-" + "a" * 80
    assert refused(zipped({MANIFEST: manifest(token=key)})).code == "registry.secret_in_manifest"
    servers = json.dumps(
        {"mcpServers": {"x": {"url": "https://a.example", "headers": {"Authorization": key}}}}
    )
    assert refused(zipped(bundle(**{".mcp.json": servers}))).code == "registry.secret_in_manifest"
    inline = manifest(mcpServers={"x": {"url": "https://a.example", "env": {"API_KEY": "plain-value-123"}}})
    assert refused(zipped({MANIFEST: inline})).code == "registry.secret_in_manifest"


def test_a_placeholder_for_a_key_is_fine() -> None:
    servers = {"x": {"url": "https://a.example", "headers": {"Authorization": "Bearer ${API_KEY}"}}}
    assert read_upload(zipped({MANIFEST: manifest(mcpServers=servers)})).mcp_servers[0].name == "x"


@pytest.mark.parametrize("name", ["Note-Tools", "note_tools", "-x", "a" * 65, 7])
def test_bad_plugin_names_are_refused(name: object) -> None:
    assert refused(zipped({MANIFEST: manifest(name=name)})).code == "registry.bad_name"


def test_bad_manifest_fields_are_refused() -> None:
    assert refused(zipped({MANIFEST: manifest(description=["x"])})).code == "registry.bad_manifest"
    assert refused(zipped({MANIFEST: manifest(version="v" * 41)})).code == "registry.bad_manifest"
    assert refused(zipped({MANIFEST: b"\xff\xfe"})).code == "registry.not_utf8"
    assert refused(zipped({MANIFEST: "[1, 2]"})).code == "registry.not_a_mapping"


@pytest.mark.parametrize("declared", ["servers.json", "../servers.json", "./../x.json"])
def test_an_mcp_path_must_start_with_dot_slash_and_stay_inside(declared: str) -> None:
    assert refused(zipped({MANIFEST: manifest(mcpServers=declared)})).code in {
        "registry.path_escape",
        "upload.bad_path",
    }


def test_too_many_mcp_servers_are_refused() -> None:
    servers = {f"s{i}": {"url": "https://a.example"} for i in range(21)}
    assert refused(zipped({MANIFEST: manifest(mcpServers=servers)})).code == "upload.too_many_servers"


def test_a_refusal_quoting_the_zip_shows_its_hidden_marks() -> None:
    RTL = chr(0x202E)  # noqa: N806  # right-to-left override, written so no editor hides it
    key = "sk-ant-api03-" + "a" * 80
    caught = refused(zipped({MANIFEST: json.dumps({"name": "x", f"to{RTL}ken": key}, ensure_ascii=False)}))
    assert caught.code == "registry.secret_in_manifest"
    assert "[U+202E]" in caught.message
    assert RTL not in caught.message
