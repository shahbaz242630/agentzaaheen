"""The live business, Desert Rose Trading: the dashboard's calls answered from the demo's real agent.

The engine (``desk.agent``, ``desk.shift`` and their neighbours) does the work and keeps the rules; these
modules show it in the dashboard's shapes and pass the owner's steps on. A step that sends, publishes or
changes something, or lets the agents do more, takes the owner's yes first (``desk.portal.yes``).
"""

from __future__ import annotations

from fastapi import FastAPI

from desk.portal import chat
from desk.portal.live import agents, folders, journey, mail, pages, proposals, scout
from desk.portal.live.pages import cards, home_items, project

__all__ = ["cards", "home_items", "project", "register"]


def register(app: FastAPI) -> None:
    """The routes only the live business has, and the chat's."""
    for part in (journey, agents, scout, mail, proposals, pages, folders, chat):
        part.register(app)
