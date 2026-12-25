"""Customize: connectors, skills, plugins, MCP, keys and settings. No field here ever takes a real key."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Response

from desk.portal.data import empty, registry
from desk.sessions import COOKIE
from desk.world import Mine, W, end_desk

READS = (
    "settings", "settings/site", "models", "roles", "connections", "members", "claude-key", "openai-key",
    "server-token", "model-key", "passkey", "passkeys", "mcp", "plugins/custom", "model-hosts", "name-check",
    "alert-keys", "service-keys", "assignments",
)  # fmt: skip


def register(app: FastAPI) -> None:
    """The routes of Customize, and signing out."""

    @app.get("/api/registry")
    async def items(mine: Mine) -> Any:  # noqa: ANN401  # JSON
        del mine
        return registry()

    @app.post("/api/session/sign-out")
    async def sign_out(mine: Mine, response: Response, world: W) -> dict[str, bool]:
        await end_desk(world, mine)
        response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
        return {"required": True, "signed_in": False}

    def still_empty(name: str) -> None:
        @app.get(f"/api/{name}", name=name)
        async def read(mine: Mine) -> Any:  # noqa: ANN401  # JSON
            del mine
            return empty(name)

    for name in READS:
        still_empty(name)
