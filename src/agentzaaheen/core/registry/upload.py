"""Reading an uploaded plugin bundle (a zip) in memory, for review only (ADR-041 slice 4a).

The Chairman uploads a plugin as a zip on the Customize page. This module
reads it **in memory**: nothing in it is ever written to disk, unpacked,
run, imported or installed. What comes out is a :class:`PluginUpload`: every
file (its path, size, SHA-256, what kind of file it is, and its text when it
is text), every skill inside with its header checked, every MCP server it
declares, and whether it brings hooks or scripts (which never run).

The zip is checked before anything in it is read:

- at most 5 MB uploaded, 300 entries, 2 MB per file and 20 MB in all once
  unpacked (counted from the bytes actually read, never the zip's own claims,
  so a zip bomb stops at the limit);
- every path is plain and relative: no ``/`` at the start, no backslash, no
  ``:``, no ``..`` or ``.`` or empty part, no control characters or invisible
  marks, at most 200
  characters and 12 folders deep; two paths that differ only in case are
  refused (they would clash on Windows);
- no links, no encrypted entries, only stored or deflated entries.

Text shown for review has invisible direction marks and control characters
made visible (``[U+202E]``), so what the Chairman reads is what is there
(the "Trojan Source" trick). The fingerprint is over the raw bytes.

A manifest or MCP file holding anything that looks like a secret refuses the
whole upload: a plugin brings no keys (ADR-041).
"""

from __future__ import annotations

import hashlib
import io
import posixpath
import re
import zipfile
import zlib
from collections.abc import Mapping
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from agentzaaheen.core.registry.bundles import MANIFEST, MAX_NAME, MCP_FILE, PLUGIN_NAME
from agentzaaheen.core.registry.files import ItemError, load_mapping, refuse_secrets
from agentzaaheen.core.registry.models import FINGERPRINT, Invocation, Layout
from agentzaaheen.core.registry.skills import SKILL_FILE, parse_skill

MAX_ZIP_BYTES = 5 * 1024 * 1024
MAX_ENTRIES = 300
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 20 * 1024 * 1024
MAX_KEPT_TEXT = 256 * 1024  # one text file's text kept for review
MAX_KEPT_TOTAL = 4 * 1024 * 1024  # all text kept for review
MAX_PATH = 200
MAX_DEPTH = 12
MAX_SERVERS = 20
MAX_SHOWN = 500  # characters of an MCP server's address or command shown

# Files that are code someone could run: shown, never run.
SCRIPT_SUFFIXES = frozenset(
    {
        ".bat", ".bash", ".cjs", ".cmd", ".com", ".dll", ".exe", ".js", ".jar", ".mjs", ".msi", ".php",
        ".pl", ".ps1", ".psm1", ".py", ".pyc", ".rb", ".scr", ".sh", ".so", ".ts", ".vbs", ".zsh",
    }
)  # fmt: skip
_IGNORED_PARTS = frozenset({"__MACOSX", ".DS_Store", "Thumbs.db", ".git"})
_BAD_CHARS = re.compile(r"[\x00-\x1f\x7f\\:]")
# Invisible marks that change how text reads (bidirectional controls, zero-width), and control
# characters other than newline and tab.
_HIDDEN = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\x00-\x08\x0b-\x1f\x7f]")


class FileKind(StrEnum):
    """What a file in the bundle is, for the review screen."""

    MANIFEST = "manifest"  # .<app>-plugin/plugin.json
    SKILL = "skill"  # a file in a skill's folder
    COMMAND = "command"  # commands/*.md (shown; not used by Agent Zaaheen)
    AGENT = "agent"  # agents/*.md (shown; not used)
    HOOK = "hook"  # hooks/... : code that runs on events in other apps; never run here
    MCP = "mcp"  # the MCP server list
    SCRIPT = "script"  # code: never run
    TEXT = "text"  # anything else that is text
    BINARY = "binary"  # anything else (not kept)


class _Shape(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class UploadedFile(_Shape):
    """One file in the bundle. ``text`` is kept only for text files within the review limits."""

    path: str = Field(min_length=1, max_length=MAX_PATH)
    size: int = Field(ge=0)
    sha256: str = Field(pattern=FINGERPRINT)
    kind: FileKind
    text: str | None = None


class SkillFound(_Shape):
    """A skill inside the bundle: its folder, and either what it is or why it cannot be one."""

    folder: str = Field(min_length=1, max_length=MAX_PATH)
    id: str | None = None
    description: str | None = None
    invocation: Invocation | None = None
    requires: tuple[str, ...] = ()
    fingerprint: str | None = Field(default=None, pattern=FINGERPRINT)
    problem: str | None = None


class McpKind(StrEnum):
    """How an MCP server in the bundle would run."""

    WEB = "web"  # a web address: can be added as a custom MCP request (slice 4b)
    COMMAND = "command"  # a program on this machine: waits for a locked container (ADR-041 slice 5)
    UNKNOWN = "unknown"


class McpFound(_Shape):
    """An MCP server the bundle declares, in its own words (never called here)."""

    name: str = Field(min_length=1, max_length=64)
    kind: McpKind
    url: str | None = Field(default=None, max_length=MAX_SHOWN)
    command: str | None = Field(default=None, max_length=MAX_SHOWN)


class PluginUpload(_Shape):
    """Everything in one uploaded bundle, for review. Nothing in it is usable."""

    name: str = Field(pattern=PLUGIN_NAME.pattern, max_length=MAX_NAME)
    description: str = Field(max_length=1024)
    version: str | None = Field(default=None, max_length=40)
    layout: Layout
    fingerprint: str = Field(pattern=FINGERPRINT)
    size: int = Field(ge=0)
    files: tuple[UploadedFile, ...]
    skills: tuple[SkillFound, ...]
    mcp_servers: tuple[McpFound, ...]
    hooks: bool
    scripts: int = Field(ge=0)


def read_upload(data: bytes) -> PluginUpload:
    """The bundle in the zip ``data``, or :class:`ItemError` saying why it was refused.

    A refusal may quote a path or a field name from the zip: its hidden marks are made visible too.
    """
    try:
        return _read(data)
    except ItemError as exc:
        raise ItemError(exc.code, _visible(exc.message)) from None


def _read(data: bytes) -> PluginUpload:
    entries = _unzip(data)
    entries, layout = _root(entries)
    manifest_path = f".{layout.value}-plugin/{MANIFEST}"
    fields = load_mapping(_plain(entries[manifest_path], MANIFEST), MANIFEST)
    refuse_secrets(fields, MANIFEST)
    name = fields.get("name")
    if not isinstance(name, str) or len(name) > MAX_NAME or not PLUGIN_NAME.match(name):
        raise ItemError(
            "registry.bad_name", "the plugin's name must be lowercase words joined by single hyphens"
        )
    servers, mcp_path = _servers(entries, fields.get("mcpServers"))
    skills = _skills(entries)
    skill_folders = tuple(skill.folder for skill in skills)
    hooks_declared = bool(fields.get("hooks"))
    files = _files(entries, manifest_path, mcp_path, skill_folders)
    return PluginUpload(
        name=name,
        description=_field(fields.get("description"), "description", 1024),
        version=_field(fields.get("version"), "version", 40) or None,
        layout=layout,
        fingerprint=_fingerprint(entries),
        size=sum(len(content) for content in entries.values()),
        files=files,
        skills=skills,
        mcp_servers=servers,
        hooks=hooks_declared or any(f.kind is FileKind.HOOK for f in files),
        scripts=sum(f.kind is FileKind.SCRIPT for f in files),
    )


def _unzip(data: bytes) -> dict[str, bytes]:
    """Every file in the zip by its checked path, read within the limits."""
    if len(data) > MAX_ZIP_BYTES:
        raise ItemError("upload.too_big", f"the zip is over {MAX_ZIP_BYTES // (1024 * 1024)} MB")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, ValueError, EOFError):
        raise ItemError("upload.not_zip", "the file is not a zip that can be read") from None
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ENTRIES:
            raise ItemError("upload.too_many_files", f"the zip holds more than {MAX_ENTRIES} entries")
        entries: dict[str, bytes] = {}
        seen: set[str] = set()
        total = 0
        for info in infos:
            # The name as stored: Python on Windows quietly turns '\' into '/', so judge the raw name.
            path = _checked_path(info.orig_filename)
            if path is None or info.is_dir():
                continue
            _check_entry(info, path)
            if path.casefold() in seen:
                raise ItemError("upload.duplicate_path", f"two files in the zip are both called '{path}'")
            seen.add(path.casefold())
            content = _read_entry(archive, info, path)
            total += len(content)
            if total > MAX_TOTAL_BYTES:
                raise ItemError(
                    "upload.too_big", f"the zip unpacks to over {MAX_TOTAL_BYTES // (1024 * 1024)} MB"
                )
            entries[path] = content
    if not entries:
        raise ItemError("upload.empty", "the zip holds no files")
    return entries


def _checked_path(raw: str) -> str | None:
    """``raw`` if it is a plain relative path; ``None`` for files to skip (macOS extras); else refused."""
    path = raw.removesuffix("/")
    parts = path.split("/")
    if any(part in _IGNORED_PARTS for part in parts):
        return None
    if (
        not path
        or len(path) > MAX_PATH
        or len(parts) > MAX_DEPTH
        or _BAD_CHARS.search(path)
        or _HIDDEN.search(path)
        or any(part in {"", ".", ".."} for part in parts)  # a leading "/" makes an empty first part
    ):
        shown = _visible(raw[:80])
        raise ItemError(
            "upload.bad_path",
            f"the zip has a file called '{shown}'; paths must be plain and stay inside the plugin",
        )
    return path


def _check_entry(info: zipfile.ZipInfo, path: str) -> None:
    mode = (info.external_attr >> 16) & 0o170000
    if mode == 0o120000:  # a symbolic link (Unix mode in the high bits)
        raise ItemError("upload.link", f"'{path}' is a link to somewhere else; links are not allowed")
    if info.flag_bits & 0x1:
        raise ItemError("upload.encrypted", f"'{path}' is encrypted; it cannot be reviewed")
    if info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
        raise ItemError("upload.unsupported", f"'{path}' is packed in a way we do not read")
    if info.file_size > MAX_FILE_BYTES:
        raise ItemError("upload.too_big", f"'{path}' is over {MAX_FILE_BYTES // (1024 * 1024)} MB")


def _read_entry(archive: zipfile.ZipFile, info: zipfile.ZipInfo, path: str) -> bytes:
    """The entry's bytes, never more than the per-file limit whatever the zip claims."""
    try:
        with archive.open(info) as handle:
            content = handle.read(MAX_FILE_BYTES + 1)
    except (zipfile.BadZipFile, zlib.error, EOFError, ValueError, NotImplementedError, RuntimeError):
        raise ItemError("upload.broken", f"'{path}' in the zip is damaged") from None
    if len(content) > MAX_FILE_BYTES:
        raise ItemError("upload.too_big", f"'{path}' is over {MAX_FILE_BYTES // (1024 * 1024)} MB")
    return content


def _root(entries: dict[str, bytes]) -> tuple[dict[str, bytes], Layout]:
    """The entries from the bundle's own folder (a zip of the folder itself is fine), and its layout."""
    for candidate in (entries, _without_top(entries)):
        if candidate is None:
            continue
        for layout in Layout:
            if f".{layout.value}-plugin/{MANIFEST}" in candidate:
                return candidate, layout
    raise ItemError(
        "registry.no_manifest", f"the zip has no .<app>-plugin/{MANIFEST} (a Claude, Codex or Cursor plugin)"
    )


def _without_top(entries: Mapping[str, bytes]) -> dict[str, bytes] | None:
    tops = {path.split("/", 1)[0] for path in entries}
    if len(tops) != 1 or any("/" not in path for path in entries):
        return None
    return {path.split("/", 1)[1]: content for path, content in entries.items()}


def _plain(content: bytes, name: str) -> str:
    text = _text(content)
    if text is None:
        raise ItemError("registry.not_utf8", f"{name} is not UTF-8 text")
    return text


def _text(content: bytes) -> str | None:
    """``content`` as text (BOM removed, plain newlines), or ``None`` if it is not UTF-8 text."""
    if b"\x00" in content:
        return None
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")


def _visible(text: str) -> str:
    """``text`` with hidden marks and control characters shown as ``[U+XXXX]``."""
    return _HIDDEN.sub(lambda match: f"[U+{ord(match.group()):04X}]", text)


def _field(value: object, field: str, limit: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise ItemError(
            "registry.bad_manifest", f"{MANIFEST}: '{field}' must be text of at most {limit} characters"
        )
    return _visible(" ".join(value.split()))


def _skills(entries: Mapping[str, bytes]) -> tuple[SkillFound, ...]:
    """Every folder holding a ``SKILL.md``, read with the open skill format's rules."""
    folders = sorted(
        posixpath.dirname(path)
        for path in entries
        if posixpath.basename(path) == SKILL_FILE and posixpath.dirname(path)
    )
    found: list[SkillFound] = []
    for folder in folders:
        inside = {path: content for path, content in entries.items() if path.startswith(f"{folder}/")}
        try:
            skill = parse_skill(
                _plain(entries[f"{folder}/{SKILL_FILE}"], SKILL_FILE),
                posixpath.basename(folder),
                _fingerprint({path[len(folder) + 1 :]: content for path, content in inside.items()}),
            )
        except ItemError as exc:
            found.append(SkillFound(folder=folder, problem=exc.message))
            continue
        found.append(
            SkillFound(
                folder=folder,
                id=skill.id,
                description=_visible(skill.description),
                invocation=skill.invocation,
                requires=skill.requires,
                fingerprint=skill.fingerprint,
            )
        )
    counts: dict[str, int] = {}
    for seen in found:
        if seen.id is not None:
            counts[seen.id] = counts.get(seen.id, 0) + 1
    return tuple(
        seen.model_copy(update={"problem": f"another skill in this plugin is also called '{seen.id}'"})
        if seen.id is not None and counts[seen.id] > 1
        else seen
        for seen in found
    )


def _servers(entries: Mapping[str, bytes], declared: object) -> tuple[tuple[McpFound, ...], str | None]:
    """The MCP servers the bundle declares (inline, or in its MCP file), and that file's path."""
    path: str | None = None
    if isinstance(declared, dict):
        servers: object = declared
    else:
        if isinstance(declared, str):
            path = declared.removeprefix("./")
            if _checked_path(path) is None or declared == path:
                raise ItemError(
                    "registry.path_escape",
                    f"{MANIFEST} names the path '{_visible(declared[:80])}'; paths must start with ./",
                )
        else:
            path = MCP_FILE
        if path not in entries:
            return (), None
        config = load_mapping(_plain(entries[path], path), path)
        refuse_secrets(config, path)
        servers = config.get("mcpServers", {})
    if not isinstance(servers, dict):
        return (), path
    if len(servers) > MAX_SERVERS:
        raise ItemError("upload.too_many_servers", f"the plugin declares more than {MAX_SERVERS} MCP servers")
    return tuple(_server(str(name), config) for name, config in servers.items()), path


def _server(name: str, config: object) -> McpFound:
    shown = _visible(name)[:64] or "(no name)"
    if not isinstance(config, dict):
        return McpFound(name=shown, kind=McpKind.UNKNOWN)
    url = config.get("url")
    if isinstance(url, str) and url:
        return McpFound(name=shown, kind=McpKind.WEB, url=_visible(url)[:MAX_SHOWN])
    command = config.get("command")
    if isinstance(command, str) and command:
        args = config.get("args")
        words = [command, *(str(arg) for arg in args)] if isinstance(args, list) else [command]
        return McpFound(name=shown, kind=McpKind.COMMAND, command=_visible(" ".join(words))[:MAX_SHOWN])
    return McpFound(name=shown, kind=McpKind.UNKNOWN)


def _files(
    entries: Mapping[str, bytes], manifest: str, mcp: str | None, skill_folders: tuple[str, ...]
) -> tuple[UploadedFile, ...]:
    kept = 0
    files: list[UploadedFile] = []
    for path in sorted(entries):
        content = entries[path]
        text = _text(content)
        kind = _kind(path, text, manifest, mcp, skill_folders)
        shown: str | None = None
        if text is not None and len(content) <= MAX_KEPT_TEXT and kept + len(content) <= MAX_KEPT_TOTAL:
            shown = _visible(text)
            kept += len(content)
        files.append(
            UploadedFile(
                path=_visible(path),
                size=len(content),
                sha256=hashlib.sha256(content).hexdigest(),
                kind=kind,
                text=shown,
            )
        )
    return tuple(files)


def _kind(  # noqa: PLR0911  # one return per kind, read top to bottom
    path: str, text: str | None, manifest: str, mcp: str | None, skill_folders: tuple[str, ...]
) -> FileKind:
    top = path.split("/", 1)[0]
    if path == manifest:
        return FileKind.MANIFEST
    if path == mcp:
        return FileKind.MCP
    if top == "hooks":
        return FileKind.HOOK
    if posixpath.splitext(path)[1].lower() in SCRIPT_SUFFIXES or (text or "").startswith("#!"):
        return FileKind.SCRIPT
    if any(path.startswith(f"{folder}/") for folder in skill_folders):
        return FileKind.SKILL
    if top == "commands" and path.endswith(".md"):
        return FileKind.COMMAND
    if top == "agents" and path.endswith(".md"):
        return FileKind.AGENT
    return FileKind.BINARY if text is None else FileKind.TEXT


def _fingerprint(entries: Mapping[str, bytes]) -> str:
    """SHA-256 over every file's path and bytes in a fixed order (as :func:`files.fingerprint`)."""
    digest = hashlib.sha256()
    for path in sorted(entries):
        data = entries[path]
        digest.update(path.encode("utf-8") + b"\0" + str(len(data)).encode("ascii") + b"\0")
        digest.update(data)
    return digest.hexdigest()
