"""The Monitoring agent (role pack ``hr/roles/monitoring``): code only, read only (F11 slices 4-5).

Public interface:
    :func:`watch` judges one project's newest uptime check against its
    bookmark :data:`BOOKMARK`; :func:`watch_heartbeats` judges its
    Healthchecks checks against :data:`HEARTBEATS_BOOKMARK`;
    :func:`watch_expiry` judges its certificate or domain dates against
    :data:`CERTS_BOOKMARK` or :data:`DOMAINS_BOOKMARK`; :func:`watch_targets`
    judges its uptime target against :data:`TARGETS_BOOKMARK`; :func:`watch_backend`
    judges a hosted backend against its own (:func:`bookmark_of`). Each says what to
    write down and the new bookmark.

Must never:
    Reach the network, send a phone alert, or hold a key. It is given the
    watches' newest reads; the runner saves what it writes.
"""

from agentzaaheen.plugins.agents.monitoring.backend import bookmark_of, watch_backend
from agentzaaheen.plugins.agents.monitoring.expiry import (
    CERTS_BOOKMARK,
    CERTS_FRESH,
    DOMAINS_BOOKMARK,
    DOMAINS_FRESH,
    watch_expiry,
)
from agentzaaheen.plugins.agents.monitoring.heartbeats import BOOKMARK as HEARTBEATS_BOOKMARK
from agentzaaheen.plugins.agents.monitoring.heartbeats import watch_heartbeats
from agentzaaheen.plugins.agents.monitoring.targets import BOOKMARK as TARGETS_BOOKMARK
from agentzaaheen.plugins.agents.monitoring.targets import FRESH as TARGETS_FRESH
from agentzaaheen.plugins.agents.monitoring.targets import watch_targets
from agentzaaheen.plugins.agents.monitoring.uptime import (
    BOOKMARK,
    FRESH,
    UNLISTED,
    UNREAD,
    UP,
    Note,
    Watched,
    watch,
)

__all__ = [
    "BOOKMARK",
    "CERTS_BOOKMARK",
    "CERTS_FRESH",
    "DOMAINS_BOOKMARK",
    "DOMAINS_FRESH",
    "FRESH",
    "HEARTBEATS_BOOKMARK",
    "TARGETS_BOOKMARK",
    "TARGETS_FRESH",
    "UNLISTED",
    "UNREAD",
    "UP",
    "Note",
    "Watched",
    "bookmark_of",
    "watch",
    "watch_backend",
    "watch_expiry",
    "watch_heartbeats",
    "watch_targets",
]
