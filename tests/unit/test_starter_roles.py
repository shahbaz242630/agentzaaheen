"""The starter role library shipped with every install (white-label A1).

Every shipped pack must pass the same loader checks as our own packs, name only tools
that exist, carry none of our own names, and be what the dashboard loads when no
library of our own is there; a folder given with --roles still wins.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from agentzaaheen.core.api.agents import DashboardAgents
from agentzaaheen.core.api.connector_reads import GITHUB_READ, SUPABASE_READ
from agentzaaheen.core.api.email_reads import EMAIL_READ
from agentzaaheen.core.api.findings_reads import FINDINGS_READ
from agentzaaheen.core.api.folder_passages import FOLDER_SEARCH
from agentzaaheen.core.policy.email_drafts import EMAIL_DRAFT
from agentzaaheen.core.registry.roles import LINE_LIMITS, SYSTEM_ROLES, load_roles, version_of
from agentzaaheen.core.runner import door, tool_loop
from agentzaaheen.core.runner.chain_review import BOARD_REVIEWER
from agentzaaheen.core.runner.tool_loop import messages_for
from agentzaaheen.core.sdk import ModelLevel
from agentzaaheen.core.sdk.revenue import PAYMENT_SERVICES, REVENUE_READ
from agentzaaheen.plugins.roles import STARTER_ROLES
from tools import dashboard, dashboard_web, path_guard
from tools.dashboard_monitoring import MONITORING_TOOLS
from tools.dashboard_web import WEB_READ, WEB_SEARCH

STARTER_IDS = {
    "head-of-operations",
    "research-competitors",
    "developer",
    "code-reviewer",
    "monitoring",
    "revenue-tracker",
    "analytics",
    "cost-watcher",
    "support-triage",
    "content-writer",
    "board-reviewer",  # the Board reviewer's rules for chain results (ADR-049 slice d)
}
KNOWN_TOOLS = {
    WEB_READ,
    WEB_SEARCH,
    GITHUB_READ,
    REVENUE_READ,
    SUPABASE_READ,
    FOLDER_SEARCH,
    FINDINGS_READ,
    EMAIL_READ,
    EMAIL_DRAFT,  # eligible only: an owner or admin must still give it with a passkey (ADR-045 E4)
    *MONITORING_TOOLS,
}
# Our own product, people and internal titles: none may reach a customer's install.
FORBIDDEN = re.compile(
    r"zaaheen|sandoq|\beva\b|agent\s*x\b|family\s*check-?in|nearby|chairman|shahbaz", re.IGNORECASE
)
# Code whose words a model or a customer is shown: the runner's prompt and refusals, and the tools' own
# descriptions and answers.
from agentzaaheen.core.api import connector_reads, folder_passages, payment_reads  # noqa: E402  # after FORBIDDEN, which it is checked by

SHOWN = (tool_loop, door, dashboard_web, folder_passages, connector_reads, payment_reads)
_IDENTIFIER = re.compile(r"^[a-z0-9_.:-]*$")  # a logger, module or code name: never shown as words
# A tool's name as a card writes it (web.search, github.read, email.draft ...).
TOOL_NAME = re.compile(r"\b[a-z]+\.(?:read|search|draft)\b")
# A step that gathers material must say which of its tools it gathers with.
GATHERS = ("Read", "Search", "Gather", "Check")
SHIPPED = sorted(p for p in STARTER_ROLES.rglob("*") if p.is_file() and "__pycache__" not in p.parts)


def test_every_shipped_pack_loads_with_no_problems() -> None:
    library = load_roles(STARTER_ROLES)
    assert library.problems == ()
    assert {p.id for p in library.packs} == STARTER_IDS


@pytest.mark.parametrize("role_id", sorted(STARTER_IDS))
def test_each_pack_is_a_complete_agent_within_the_limits(role_id: str) -> None:
    role = load_roles(STARTER_ROLES).get(role_id)
    assert role is not None
    assert set(role.files) == {"ROLE.md", "authority.md", "instructions.md"}
    for name, text in role.files.items():
        assert text.count("\n") <= LINE_LIMITS[name], name
    assert role.version == version_of(role.files)
    assert role.title != role_id  # the card's own heading was read
    assert role.mission
    assert role.permission in {"read", "draft"}  # no starter role may act on its own
    assert role.tools <= KNOWN_TOOLS, role.tools - KNOWN_TOOLS


def test_the_board_reviewer_is_shipped_but_never_offered_or_given_as_an_agent() -> None:
    library = load_roles(STARTER_ROLES)
    assert BOARD_REVIEWER in SYSTEM_ROLES
    assert library.get(BOARD_REVIEWER) is not None  # its rules are still read by the reviewer
    assert {p.id for p in library.offered} == STARTER_IDS - SYSTEM_ROLES
    assert library.offer(BOARD_REVIEWER) is None
    assert library.offer("monitoring") is library.get("monitoring")
    assert library.offer("no-such-role") is None
    assert BOARD_REVIEWER not in {
        c.id for c in DashboardAgents.roles_of(library)
    }  # the "+ Add an agent" list


def test_models_are_what_each_card_says() -> None:
    library = load_roles(STARTER_ROLES)
    levels = {p.id: p.level for p in library.packs}
    assert {r for r, level in levels.items() if level is ModelLevel.SONNET} == {
        "head-of-operations",
        "developer",
        "code-reviewer",
        "board-reviewer",
    }
    assert all(level <= ModelLevel.SONNET for level in levels.values())  # never the strongest model
    assert levels["support-triage"] is ModelLevel.LOCAL  # it reads customer messages


def test_every_role_but_the_head_reports_to_the_head() -> None:
    for role in load_roles(STARTER_ROLES).packs:
        expected = "The owner" if role.id == "head-of-operations" else "Head of Operations"
        assert f"| **Reports to** | {expected}" in role.files["ROLE.md"], role.id


@pytest.mark.parametrize("path", SHIPPED, ids=lambda p: p.relative_to(STARTER_ROLES).as_posix())
def test_no_shipped_file_carries_our_own_names(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert FORBIDDEN.search(text) is None
    assert FORBIDDEN.search(path.relative_to(STARTER_ROLES).as_posix()) is None


def shown_words(source: str) -> list[str]:
    """Every string in ``source`` that may reach a model or a person: not docstrings, not code names."""
    tree = ast.parse(source)
    docs = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        and node.body
        and isinstance(node.body[0], ast.Expr)
    }
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docs
        and not _IDENTIFIER.match(node.value)
    ]


@pytest.mark.parametrize("module", SHOWN, ids=lambda m: m.__name__)
def test_no_runner_or_tool_text_carries_our_own_names(module: object) -> None:
    path = Path(str(getattr(module, "__file__", "")))
    words = shown_words(path.read_text(encoding="utf-8"))
    assert words  # the scan found the module's words
    assert [w for w in words if FORBIDDEN.search(w)] == []


def test_the_scan_finds_a_name_in_words_but_not_in_docstrings_or_code_names() -> None:
    source = '"""The Chairman\'s module."""\nLOG = "agentzaaheen.web"\nSAID = "Ask the Chairman."\n'
    assert shown_words(source) == ["Ask the Chairman."]


def test_an_agent_prompt_says_the_owner_and_the_tenants_own_product_name() -> None:
    plain = messages_for({}, (), "A task.")[0]["content"]
    assert FORBIDDEN.search(plain) is None
    assert plain.startswith("You are one agent of this team,")
    named = messages_for({}, (), "A task.", product="  Acme   Helpers ")[0]["content"]
    assert named.startswith("You are one agent of Acme Helpers,")


def test_the_path_guard_lets_in_exactly_the_shipped_files() -> None:
    repo = STARTER_ROLES.parents[3]
    shipped = [p.relative_to(repo).as_posix() for p in SHIPPED if p.suffix == ".md"]
    assert path_guard.check(shipped) == []
    assert path_guard.check(
        [
            "src/agentzaaheen/plugins/roles/README.md",
            "src/agentzaaheen/plugins/roles/sales/kpis.md",
            "src/agentzaaheen/plugins/roles/sales/notes/ROLE.md",
            "src/agentzaaheen/plugins/roles/sales/ROLE.txt",
        ]
    ) == [
        "src/agentzaaheen/plugins/roles/README.md",
        "src/agentzaaheen/plugins/roles/sales/kpis.md",
        "src/agentzaaheen/plugins/roles/sales/notes/ROLE.md",
        "src/agentzaaheen/plugins/roles/sales/ROLE.txt",
    ]


def test_with_no_library_of_our_own_the_dashboard_uses_the_starter_library() -> None:
    expected = dashboard.OWN_ROLES if dashboard.OWN_ROLES.is_dir() else STARTER_ROLES
    assert expected == dashboard.ROLES_ROOT
    assert dashboard._parser().parse_args([]).roles == dashboard.ROLES_ROOT


def test_a_folder_given_with_roles_still_wins(tmp_path: Path) -> None:
    assert dashboard._parser().parse_args(["--roles", str(tmp_path)]).roles == tmp_path


def each_run(instructions: str) -> list[str]:
    """The numbered steps of a pack's "Each run" section."""
    section = instructions.partition("## Each run\n")[2].partition("\n## ")[0]
    return [re.sub(r"^\d+\.\s*", "", line) for line in section.splitlines() if re.match(r"^\d+\.", line)]


@pytest.mark.parametrize("role_id", sorted(STARTER_IDS))
def test_each_run_names_only_tools_the_pack_has_and_every_gathering_step_names_one(role_id: str) -> None:
    role = load_roles(STARTER_ROLES).get(role_id)
    assert role is not None
    steps = each_run(role.files["instructions.md"])
    for step in steps:
        named = set(TOOL_NAME.findall(step))
        assert named <= role.tools, (step, named - role.tools)
        if step.startswith(GATHERS):
            assert named, f"{role_id}: say which tool this step uses: {step}"
    for name, text in role.files.items():  # a tip or a rule may not promise a tool the pack lacks either
        assert set(TOOL_NAME.findall(text)) <= role.tools, (name, set(TOOL_NAME.findall(text)) - role.tools)
    if role.tools and role_id != BOARD_REVIEWER:
        assert steps, f"{role_id} has tools but no Each run steps"


def test_the_team_readers_have_findings_read() -> None:
    library = load_roles(STARTER_ROLES)
    readers = {p.id for p in library.packs if FINDINGS_READ in p.tools}
    # The board reviewer is one Claude call with no tool loop: its card names no tool it cannot use.
    assert readers == {"head-of-operations", "analytics", "revenue-tracker", "cost-watcher"}
    head = library.get("head-of-operations")
    assert head is not None
    assert "findings.read" in each_run(head.files["instructions.md"])[0]


def test_the_revenue_readers_read_any_payment_service_and_name_none() -> None:
    library = load_roles(STARTER_ROLES)
    assert {p.id for p in library.packs if REVENUE_READ in p.tools} == {"analytics", "revenue-tracker"}
    for role in library.packs:
        words = " ".join(role.files.values()).lower()
        assert [s.name for s in PAYMENT_SERVICES if s.name.lower() in words] == [], role.id


def test_the_web_comes_before_our_own_files_where_a_pack_has_both() -> None:
    for role in load_roles(STARTER_ROLES).packs:
        text = role.files["instructions.md"]
        if WEB_SEARCH in role.tools and FOLDER_SEARCH in role.tools:
            assert text.index(WEB_SEARCH) < text.index(FOLDER_SEARCH), role.id
