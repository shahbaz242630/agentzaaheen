"""A laptop database with projects in it, for tests only (white label, G4, 5 Dec 2026).

Until 5 Dec 2026 ``tools.laptop_db.set_up`` added five projects and their GitHub
repositories to every install. A fresh install now gets only its own workspace
(``laptop_db.INSTALL_WORKSPACE``) and the customer adds their projects from the
dashboard. Tests that want a database with projects in it call :func:`seed`
after the set-up; the ids are made exactly as the old set-up made them, and the
slugs are the sample portfolio's, so the sample cards line up with them.
"""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import SecretStr

from agentzaaheen.core.store import Database, DatabaseSettings, WorkspaceRow, WorkspaceRows, WorkspaceSources
from tools import laptop_db

SAMPLE_WORKSPACES = tuple(
    WorkspaceRow(workspace_id=laptop_db.workspace_id(slug), slug=slug, name=name)
    for slug, name in (
        ("zaaheen", "Zaaheen"),
        ("sandoq-kin", "Sandoq Kin"),
        ("agent-x", "Agent X"),
        ("eva", "Eva"),
        ("family-checkin", "Family Check-in"),
    )
)
# What the old set-up left in the database: the five projects, then the install's own workspace.
LAPTOP_WORKSPACES = (*SAMPLE_WORKSPACES, laptop_db.INSTALL_WORKSPACE)
# The repository each project reads in these tests (the fake GitHub worlds answer for these names).
SAMPLE_REPOS: dict[str, str] = {
    "zaaheen": "shahbaz242630/zaaheen",
    "sandoq-kin": "shahbaz242630/Document-Vault",
    "agent-x": "shahbaz242630/agent-x",
    "eva": "shahbaz242630/AI-Agent-SAAS",
    "family-checkin": "shahbaz242630/Family-Checkin",
}


async def seed(url: SecretStr) -> None:
    """Add the five projects and their repositories to a set-up laptop database (once; safe twice)."""
    db = await Database.open(DatabaseSettings(dsn=url, min_size=1, max_size=1))
    try:
        rows = WorkspaceRows(db.scoped(laptop_db.LAPTOP_TENANT))
        for workspace in SAMPLE_WORKSPACES:
            await rows.add(workspace)
            sources = WorkspaceSources(db.scoped(laptop_db.LAPTOP_TENANT, workspace.workspace_id))
            if await sources.github() is None:
                await sources.connect_github(
                    SAMPLE_REPOS[workspace.slug], by="system:laptop-setup", at=datetime.now(UTC)
                )
    finally:
        await db.close()
