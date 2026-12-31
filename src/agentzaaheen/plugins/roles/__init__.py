"""The starter role library: neutral job cards shipped with every install (white-label gap A1).

Each sub-folder is one role pack in the same shape the role loader reads
(``core/registry/roles.py``): ``ROLE.md`` (the job card), ``authority.md``
(what it may and may never do) and ``instructions.md`` (how it works). They are
written for any small software or SaaS business, so a fresh install has agents
it can give before anyone writes their own packs. A team that keeps its own
library passes that folder instead, and it is used in place of this one.

A job card may have a row ``| **Needs one of** | revenue.read, github.read |``: the tools (of its "Tools"
row) the job rests on. In a project where not one of them is set up, the agent's own schedule does not start
it; it says once what to connect and starts by itself after that. A card without the row always runs.
"""

from __future__ import annotations

from pathlib import Path

STARTER_ROLES = Path(__file__).resolve().parent
