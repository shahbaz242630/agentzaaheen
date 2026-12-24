"""The role library: role packs from a local folder, checked before any becomes an agent (F17 slice 3)."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentzaaheen.core.registry.roles import LINE_LIMITS, load_roles, starts_of, version_of
from agentzaaheen.core.sdk import ModelLevel

CARD = """# Monitoring

| | |
|---|---|
| **Held by** | AI agent |
| **Highest permission** | {permission} |
| **Tools** | {tools} |

## Mission
Know within 60 seconds when anything is down.
"""


# The tools the runner tests use (F15: a run may use only the tools its frozen job card names).
TEST_TOOLS = (
    "uptime.read, uptime.state, notes.draft, notes.read, web.search, web.fetch, sums.read, nobody.knows, "
    "healthchecks.read, certs.read, domains.read, targets.read, "
    "read.t0, read.t1, read.t2, read.t3, read.t4, read.t5, read.t6"
)


def pack(root: Path, name: str, permission: str = "Read", *, tools: str = TEST_TOOLS, **extra: str) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "ROLE.md").write_text(CARD.format(permission=permission, tools=tools), encoding="utf-8")
    (folder / "authority.md").write_text("# Authority\n\nNever restart anything.\n", encoding="utf-8")
    for (
        file,
        text,
    ) in extra.items():  # kpis_md -> kpis.md, instructions__outreach_md -> instructions/outreach.md
        path = folder / (file.replace("__", "/").removesuffix("_md") + ".md")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return folder


def test_a_good_pack_loads_with_its_title_mission_permission_and_version(tmp_path: Path) -> None:
    pack(tmp_path, "monitoring", kpis_md="")
    library = load_roles(tmp_path)
    assert library.problems == ()
    (role,) = library.packs
    assert (role.id, role.title, role.permission) == ("monitoring", "Monitoring", "read")
    assert role.mission == "Know within 60 seconds when anything is down."
    assert role.version == version_of(role.files)
    assert library.get("monitoring") == role
    assert library.get("sales") is None


@pytest.mark.parametrize(
    ("words", "level"), [("Read (writes findings only)", "read"), ("Draft", "draft"), ("Act", "act")]
)
def test_the_first_word_of_the_highest_permission_decides_it(tmp_path: Path, words: str, level: str) -> None:
    pack(tmp_path, "a-role", permission=words)
    assert load_roles(tmp_path).packs[0].permission == level


@pytest.mark.parametrize(
    "words", ["Board member: every authority except overruling the Chairman", "Everything"]
)
def test_the_boards_own_packs_are_people_not_agents(tmp_path: Path, words: str) -> None:
    pack(tmp_path, "ceo", permission=words)
    library = load_roles(tmp_path)
    assert library.packs == ()
    assert [p.code for p in library.problems] == ["role.not_an_agent"]


def test_a_changed_pack_has_a_new_version_and_an_unchanged_one_the_same(tmp_path: Path) -> None:
    folder = pack(tmp_path, "monitoring")
    first = load_roles(tmp_path).packs[0].version
    assert load_roles(tmp_path).packs[0].version == first
    (folder / "authority.md").write_text(
        "# Authority\n\nNever restart anything. Never deploy.\n", encoding="utf-8"
    )
    assert load_roles(tmp_path).packs[0].version != first


def test_shared_rule_folders_and_loose_files_are_not_roles(tmp_path: Path) -> None:
    pack(tmp_path, "monitoring")
    (tmp_path / "_shared").mkdir()
    (tmp_path / "_shared" / "company-rules.md").write_text("# Rules\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# HR\n", encoding="utf-8")
    assert [p.id for p in load_roles(tmp_path).packs] == ["monitoring"]


def test_sub_folders_are_part_of_the_pack(tmp_path: Path) -> None:
    pack(tmp_path, "sales", instructions__outreach_md="# Outreach\n")
    files = load_roles(tmp_path).packs[0].files
    assert "instructions/outreach.md" in files


@pytest.mark.parametrize(
    ("make", "code"),
    [
        (lambda root: (pack(root, "a-role") / "authority.md").unlink(), "role.incomplete"),
        (
            lambda root: (pack(root, "a-role") / "notes.txt").write_text("x", encoding="utf-8"),
            "role.not_markdown",
        ),
        (
            lambda root: (pack(root, "a-role") / "kpis.md").write_text(
                "x\n" * (LINE_LIMITS["kpis.md"] + 1), encoding="utf-8"
            ),
            "role.too_long",
        ),
        (lambda root: pack(root, "Bad_Name"), "role.bad_name"),
        (
            lambda root: (pack(root, "a-role") / "ROLE.md").write_bytes(b"\xff\xfe not utf-8"),
            "registry.not_utf8",
        ),
    ],
)
def test_a_broken_pack_is_refused_and_says_why(tmp_path: Path, make: object, code: str) -> None:
    make(tmp_path)  # type: ignore[operator]
    library = load_roles(tmp_path)
    assert library.packs == ()
    assert [p.code for p in library.problems] == [code]


def test_a_missing_library_folder_is_a_problem_not_a_crash(tmp_path: Path) -> None:
    library = load_roles(tmp_path / "nowhere")
    assert library.packs == ()
    assert [p.code for p in library.problems] == ["role.no_library"]


def test_a_pack_carries_the_model_level_its_card_names(tmp_path: Path) -> None:
    folder = pack(tmp_path, "head-of-engineering")
    card = (folder / "ROLE.md").read_text(encoding="utf-8")
    (folder / "ROLE.md").write_text(
        card.replace("| **Held by** |", "| **Model** | Claude Opus 5.5, medium effort |\n| **Held by** |"),
        encoding="utf-8",
    )
    (role,) = load_roles(tmp_path).packs
    assert role.level is ModelLevel.OPUS


def test_a_pack_whose_card_names_no_model_gets_level_0(tmp_path: Path) -> None:
    pack(tmp_path, "monitoring")
    (role,) = load_roles(tmp_path).packs
    assert role.level is ModelLevel.CODE


# ---- F15: the tools a job card names


@pytest.mark.parametrize(
    ("row", "named"),
    [
        ("uptime.read, healthchecks.read", {"uptime.read", "healthchecks.read"}),
        ("`web.read`, `web.search`", {"web.read", "web.search"}),
        ("None", set()),
        ("—", set()),
        ("Web search, web.read, ../etc, UPTIME.READ, a.b.c", {"web.read", "a.b.c"}),
    ],
)
def test_a_cards_tools_row_names_only_tool_names(tmp_path: Path, row: str, named: set[str]) -> None:
    pack(tmp_path, "research", tools=row)
    assert load_roles(tmp_path).packs[0].tools == named


def test_a_card_without_a_tools_row_names_no_tools(tmp_path: Path) -> None:
    folder = pack(tmp_path, "research")
    card = (folder / "ROLE.md").read_text(encoding="utf-8")
    (folder / "ROLE.md").write_text(
        "".join(line for line in card.splitlines(keepends=True) if "**Tools**" not in line), encoding="utf-8"
    )
    assert load_roles(tmp_path).packs[0].tools == frozenset()


def test_at_most_twenty_tools_are_read_from_a_card(tmp_path: Path) -> None:
    pack(tmp_path, "research", tools=", ".join(f"t.n{n:02d}" for n in range(30)))
    assert len(load_roles(tmp_path).packs[0].tools) == 20


@pytest.mark.parametrize(
    ("row", "starts"),
    [
        ("| **Wakes on** | Daily |", "daily"),
        ("| **Wakes on** | When new messages arrive, and daily |", "daily"),
        ("| **Wakes on** | Each new pull request |", "daily"),
        ("| **Wakes on** | Daily, after the team has run; at once on an outage |", "last"),
        ("| **Wakes on** | When somebody hands it a small task |", "asked"),
        ("", "daily"),
    ],
)
def test_when_a_role_usually_starts_comes_from_its_card(row: str, starts: str) -> None:
    assert starts_of(f"# Any role\n\n| | |\n|---|---|\n{row}\n") == starts
