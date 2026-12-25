"""The dashboard's API, answered by the demo (ADR-SEC-025).

The page is the real dashboard's own source; this package answers the calls it makes, for made-up
businesses only. One of them, :data:`LIVE`, is worked on by the demo's real agent (``portal.live``); the
others are samples (``portal.samples``). Nothing here imports the platform's server.
"""

from __future__ import annotations

from fastapi import FastAPI

from desk.portal import customize, home, live, projects


def register(app: FastAPI) -> None:
    """Add every route of the dashboard. The live business comes first: the samples answer the rest."""
    live.register(app)
    projects.register(app)
    home.register(app)
    customize.register(app)
    projects.register_last(app)  # refuses what no route above answers
