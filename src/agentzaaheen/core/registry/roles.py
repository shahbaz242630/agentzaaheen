"""The role library: role packs read from a folder outside the repository (ADR-039, F17 slice 3).

Role packs are our own instructions for each job (``docs/hr/roles`` on the
laptop, a folder on the server); they are never in the public repository.
Each pack is a folder of short Markdown files. A pack becomes an agent only if
it is an AI job: its job card's "Highest permission" starts with Read, Draft
or Act (the Board's own packs, Chairman and CEO, are people, not agents).
Its card's "Model" row gives its model level (ADR-033): the gateway refuses
any call above it. Its card's "Tools" row names the only tools the role may use
(F15, ``hr/tools/INVENTORY.md``); the runner reads it from the **frozen** copy,
so an agent can use only the tools the Chairman saw when he gave the role.
Its card may have a "Needs one of" row naming those of its tools the job rests on: where a project has not
one of them set up, its scheduled task waits instead of running (:func:`needs_of`, also from the frozen copy).
A "Model" row that names no known model gives level 0 (plain code, no model),
so an unclear pack can never reach a stronger model than intended.

A pack the system uses itself (:data:`SYSTEM_ROLES`: the Board reviewer's rules
for chain results) is in the library but never offered or given as an agent.

Every file is read with the registry's safe reader (size cap, no links, UTF-8).
A pack's ``version`` is the SHA-256 of its files' names and text, so the copy
stored when a role is given to a workspace can be checked against it later.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from agentzaaheen.core.registry.files import ItemError, read_text
from agentzaaheen.core.sdk import ModelLevel

Permission = Literal["read", "draft", "act"]
# When a role usually works, from its job card's "Wakes on" row: every day; every day once the others are
# done; or only when a person, a chain or another agent asks it.
Starts = Literal["daily", "last", "asked"]

ROLE_ID = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
REQUIRED = ("ROLE.md", "authority.md")
# Line limits from the role pack rules (docs/hr/README.md): small files an agent can hold in mind.
LINE_LIMITS = {
    "ROLE.md": 40,
    "authority.md": 60,
    "kpis.md": 50,
    "instructions.md": 80,
    "dos-and-donts.md": 50,
}
MAX_PACK_FILES = 40
_PERMISSION = re.compile(r"^\|\s*\*\*Highest permission\*\*\s*\|\s*([A-Za-z]+)", re.MULTILINE)
_MODEL = re.compile(r"^\|\s*\*\*Model\*\*\s*\|([^|\n]*)\|", re.MULTILINE)
_TITLE = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)
_MISSION = re.compile(r"^## Mission\s*\n+(.+?)\s*$", re.MULTILINE)
_TOOLS = re.compile(r"^\|\s*\*\*Tools\*\*\s*\|([^|\n]*)\|", re.MULTILINE)
_NEEDS = re.compile(r"^\|\s*\*\*Needs one of\*\*\s*\|([^|\n]*)\|", re.MULTILINE)
_WAKES = re.compile(r"^\|\s*\*\*Wakes on\*\*\s*\|([^|\n]*)\|", re.MULTILINE)
TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")  # the gate's own tool-name shape
MAX_ROLE_TOOLS = 20
# Packs the system uses itself, never offered or given to a workspace as an agent: the Board reviewer's
# rules for chain results (ADR-049 slice d, ``runner.chain_review.BOARD_REVIEWER``).
SYSTEM_ROLES = frozenset({"board-reviewer"})


@dataclass(frozen=True)
class RolePack:
    """One role, ready to be given to a workspace."""

    id: str
    title: str
    mission: str
    permission: Permission
    files: dict[str, str]
    version: str
    level: ModelLevel = ModelLevel.CODE

    @property
    def tools(self) -> frozenset[str]:
        """The tools its job card names (none if it names none)."""
        return tools_of(self.files.get("ROLE.md", ""))

    @property
    def starts(self) -> Starts:
        """When it usually works, as its job card says."""
        return starts_of(self.files.get("ROLE.md", ""))


@dataclass(frozen=True)
class RoleProblem:
    """A pack that could not be used, and why, in plain English."""

    id: str
    code: str
    message: str


@dataclass(frozen=True)
class RoleLibrary:
    """Every usable pack, by id, and every pack that was refused."""

    packs: tuple[RolePack, ...]
    problems: tuple[RoleProblem, ...]

    def get(self, role_id: str) -> RolePack | None:
        """One pack by id, or ``None`` (a system pack too: an agent already given one still shows)."""
        return next((p for p in self.packs if p.id == role_id), None)

    @property
    def offered(self) -> tuple[RolePack, ...]:
        """The packs a workspace may be given as agents: all but the system's own (:data:`SYSTEM_ROLES`)."""
        return tuple(p for p in self.packs if p.id not in SYSTEM_ROLES)

    def offer(self, role_id: str) -> RolePack | None:
        """One pack a workspace may be given, by id; ``None`` if unknown or the system's own."""
        return None if role_id in SYSTEM_ROLES else self.get(role_id)


def version_of(files: dict[str, str]) -> str:
    """SHA-256 over every file's name and text, in a fixed order."""
    digest = hashlib.sha256()
    for name in sorted(files):
        data = files[name].encode("utf-8")
        digest.update(name.encode("utf-8") + b"\0" + str(len(data)).encode("ascii") + b"\0" + data)
    return digest.hexdigest()


def load_roles(folder: Path) -> RoleLibrary:
    """Every pack in ``folder`` (one sub-folder each; ``_``-folders are shared rules, not roles)."""
    packs: list[RolePack] = []
    problems: list[RoleProblem] = []
    if not folder.is_dir():
        return RoleLibrary((), (RoleProblem("", "role.no_library", f"{folder.name} is not a folder"),))
    for path in sorted(folder.iterdir(), key=lambda p: p.name):
        if not path.is_dir() or path.name.startswith(("_", ".")):
            continue
        try:
            packs.append(_pack(path))
        except ItemError as exc:
            problems.append(RoleProblem(path.name, exc.code, exc.message))
    return RoleLibrary(tuple(packs), tuple(problems))


def _pack(folder: Path) -> RolePack:
    if folder.is_symlink():
        raise ItemError(
            "registry.symlink", f"{folder.name} is a link to somewhere else; links are not followed"
        )
    if not ROLE_ID.fullmatch(folder.name) or len(folder.name) > 64:  # the database's limit
        raise ItemError(
            "role.bad_name", f"{folder.name} is not a usable role name (lower-case words and dashes)"
        )
    files = _files(folder)
    missing = [name for name in REQUIRED if name not in files]
    if missing:
        raise ItemError("role.incomplete", f"{folder.name} has no {' or '.join(missing)}")
    for name, limit in LINE_LIMITS.items():
        if name in files and files[name].count("\n") > limit:
            raise ItemError("role.too_long", f"{name} is over {limit} lines; split it into a sub-folder")
    card = files["ROLE.md"]
    return RolePack(
        id=folder.name,
        title=_first(_TITLE, card, folder.name),
        mission=_first(_MISSION, card, ""),
        permission=_permission(card, folder.name),
        files=files,
        version=version_of(files),
        level=level_of(card),
    )


def _files(folder: Path, prefix: str = "") -> dict[str, str]:
    found: dict[str, str] = {}
    for path in sorted(folder.iterdir(), key=lambda p: p.name):
        name = f"{prefix}{path.name}"
        if path.is_symlink():
            raise ItemError("registry.symlink", f"{name} is a link to somewhere else; links are not followed")
        if path.is_dir():
            found.update(_files(path, f"{name}/"))
        elif path.suffix != ".md":
            raise ItemError("role.not_markdown", f"{name} is not a Markdown file")
        else:
            found[name] = read_text(path)
        if len(found) > MAX_PACK_FILES:
            raise ItemError("role.too_many_files", f"the pack has more than {MAX_PACK_FILES} files")
    return found


def _permission(card: str, role_id: str) -> Permission:
    match = _PERMISSION.search(card)
    word = match.group(1).lower() if match else ""
    if word == "read":
        return "read"
    if word == "draft":
        return "draft"
    if word == "act":
        return "act"
    raise ItemError(
        "role.not_an_agent", f"{role_id} is not an AI job (its highest permission is not Read, Draft or Act)"
    )


def level_of(card: str) -> ModelLevel:
    """The model level a job card's "Model" row names; level 0 (no model) if it names none we know."""
    match = _MODEL.search(card)
    words = match.group(1).replace("*", "").strip().lower() if match else ""
    if words.startswith("claude opus"):
        return ModelLevel.OPUS
    if words.startswith("claude sonnet"):
        return ModelLevel.SONNET
    if words.startswith("local") or (words.startswith("code") and "local model" in words):
        return ModelLevel.LOCAL
    return ModelLevel.CODE


def tools_of(card: str) -> frozenset[str]:
    """The tool names a job card's "Tools" row lists (comma-separated, in backticks or not).

    No row, "None" or a dash means no tools. A word that is not a tool name is left out, never
    guessed at; at most :data:`MAX_ROLE_TOOLS`.
    """
    return _named(_TOOLS, card)


def needs_of(card: str) -> frozenset[str]:
    """The tools a job card's "Needs one of" row lists: with none of them set up, the job cannot be done.

    Only tools its "Tools" row names count. No such row means the role always runs.
    """
    return _named(_NEEDS, card) & tools_of(card)


def _named(row: re.Pattern[str], card: str) -> frozenset[str]:
    match = row.search(card)
    if match is None:
        return frozenset()
    words = (w.strip().strip("`").strip() for w in match.group(1).split(","))
    named = sorted(w for w in words if TOOL_NAME.fullmatch(w) and len(w) <= 80)
    return frozenset(named[:MAX_ROLE_TOOLS])


def starts_of(card: str) -> Starts:
    """What a setup suggests for the role: only a suggestion, the person sets the real schedule.

    "Daily, after the team has run" is ``last``; "When it is handed a task" (no "daily") is ``asked``;
    everything else, a card with no such row included, is ``daily``.
    """
    match = _WAKES.search(card)
    words = match.group(1).strip().lower() if match else ""
    if "daily" in words:
        return "last" if "after the team" in words else "daily"
    return "asked" if words.startswith("when ") else "daily"


def _first(pattern: re.Pattern[str], text: str, default: str) -> str:
    match = pattern.search(text)
    return match.group(1)[:200] if match else default
