"""The name the gate knows a custom MCP tool by, and what Windows Hello signs to give one (F20 3b-1b)."""

from __future__ import annotations

from uuid import UUID

import pytest

from agentzaaheen.core.policy import Giving, give_purpose
from agentzaaheen.core.policy.agent_mcp_tools import gate_name
from agentzaaheen.core.sdk import DataClass, ToolLevel, ToolSpec

AGENT = UUID("11111111-2222-4333-8444-555555555555")
SERVER = UUID("22222222-3333-4444-8555-666666666666")


@pytest.mark.parametrize(
    ("server", "tool", "name"),
    [
        ("example", "search", "mcp.example.search"),
        ("my-docs", "read_wiki_structure", "mcp.my_docs.read_wiki_structure"),
        ("x", "Get.Issue/Comments-v2", "mcp.x.get_issue_comments_v2"),
        ("x", "2fa", "mcp.x.t_2fa"),
        ("x", "__init__", "mcp.x.init"),
        ("x", "---", "mcp.x.t"),
    ],
)
def test_a_tool_gets_a_gate_name_the_gate_accepts(server: str, tool: str, name: str) -> None:
    assert gate_name(server, tool) == name
    ToolSpec(name=name, level=ToolLevel.READ, output_data_class=DataClass.PUBLIC, description="A tool.")


def test_a_long_name_is_cut_to_the_gates_limit() -> None:
    name = gate_name("s" * 32, "t" * 128)
    assert name is not None
    assert len(name) == 80


def test_a_signature_names_the_agent_the_tool_and_the_approved_list() -> None:
    one = Giving(AGENT, SERVER, "search", "a" * 64)
    assert one.purpose == give_purpose(AGENT, SERVER, "a" * 64, "search")
    assert one.purpose.startswith(f"step:mcp-give:{AGENT}:")
    others = [
        Giving(AGENT, SERVER, "send", "a" * 64),
        Giving(AGENT, SERVER, "search", "b" * 64),
        Giving(SERVER, SERVER, "search", "a" * 64),
        Giving(AGENT, AGENT, "search", "a" * 64),
    ]
    assert len({one.purpose, *(o.purpose for o in others)}) == 5
