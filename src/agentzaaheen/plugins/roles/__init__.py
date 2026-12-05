"""The starter role library: neutral job cards shipped with every install (white-label gap A1).

Each sub-folder is one role pack in the same shape the role loader reads
(``core/registry/roles.py``): ``ROLE.md`` (the job card), ``authority.md``
(what it may and may never do) and ``instructions.md`` (how it works). They are
written for any small software or SaaS business, so a fresh install has agents
it can give before anyone writes their own packs. A team that keeps its own
library passes that folder instead, and it is used in place of this one.
"""

from __future__ import annotations

from pathlib import Path

STARTER_ROLES = Path(__file__).resolve().parent
