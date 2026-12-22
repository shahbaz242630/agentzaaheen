"""A card asking for a cloud model while its agent runs on a local one is said, never hidden (quality #9)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import pytest

from agentzaaheen.core.api.agents import LOCAL_MODELS, DashboardAgents, model_warning
from agentzaaheen.core.registry.roles import load_roles
from agentzaaheen.core.sdk import ModelLevel
from agentzaaheen.core.store import AgentRow, WorkspaceRow
from agentzaaheen.plugins.roles import STARTER_ROLES

SHOP = WorkspaceRow(UUID("00000000-0000-4000-8000-0000000000d1"), "shop", "Shop")
NOW = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)


def test_the_local_models_are_ours() -> None:
    assert {"local-gemma", "laya"} <= LOCAL_MODELS
    assert not any(m.startswith("claude") for m in LOCAL_MODELS)


@pytest.mark.parametrize(
    ("level", "model", "warned"),
    [
        (ModelLevel.SONNET, "local-gemma", "Claude Sonnet"),
        (ModelLevel.OPUS, "laya", "Claude Opus"),
        (ModelLevel.SONNET, "claude-sonnet-5-5", None),
        (ModelLevel.LOCAL, "local-gemma", None),
        (ModelLevel.CODE, "local-gemma", None),
        (None, "local-gemma", None),
    ],
)
def test_a_warning_only_when_a_cloud_card_runs_locally(
    level: ModelLevel | None, model: str, warned: str | None
) -> None:
    said = model_warning(level, model)
    if warned is None:
        assert said is None
    else:
        assert said is not None
        assert said.startswith(f"Its job card asks for {warned}, but it runs on {model}, a local model")


def _agent(role: str) -> AgentRow:
    return AgentRow(
        agent_id=UUID(int=len(role)), role_id=role, version="v1", enabled=False, model="local-gemma",
        cap_minor=None, created_by="system:test", created_at=NOW, changed_by="system:test", changed_at=NOW,
        step_up_at=None,
    )  # fmt: skip


class Control:
    """The agents as the policy layer sees them: a code reviewer, a monitor and a removed role."""

    async def view(self, _workspace_id: UUID) -> SimpleNamespace:
        agents = tuple(
            SimpleNamespace(agent=_agent(role), title=role, spent_minor=0, newer_version=False, update=None)
            for role in ("code-reviewer", "monitoring", "gone")
        )
        return SimpleNamespace(enabled=True, cap_minor=None, spent_minor=0, agents=agents)


def test_the_agents_tab_carries_the_warning_for_each_agent() -> None:
    tab = DashboardAgents(Control(), object(), load_roles(STARTER_ROLES))  # type: ignore[arg-type]
    seen = {a.role_id: a.model_warning for a in asyncio.run(tab.view(SHOP)).agents}
    assert seen["code-reviewer"] is not None
    assert "Claude Sonnet" in seen["code-reviewer"]
    assert seen["monitoring"] is None  # code first: a local model is what its card asks for
    assert seen["gone"] is None  # a role no longer in the library: nothing to compare with
