"""The laptop's customer-name list for an approved reply's leak check (ADR-SEC-002), without a database.

With no name printer the check is off, and the sender then refuses every reply (``email.names_check_off``).
The key is asked at each read, not when the sender is made, so a key turned on later counts at once (G24).
The list read from the database is in ``tests/integration/test_dashboard_switches.py``.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from pydantic import SecretStr

from agentzaaheen.core.auth import Site
from tools import dashboard, dashboard_switches

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)


def test_with_no_name_printer_there_is_no_name_list_and_no_database_is_opened() -> None:
    switches = dashboard_switches.LaptopSwitches(
        SecretStr("postgresql://nobody@127.0.0.1:1/none"),
        dashboard.load_plugins([]),
        lambda: {},
        lambda: NOW,
        site=Site(origin="http://localhost:8765"),
    )
    source = asyncio.run(switches.name_source())  # made before any key, as the sender is at start-up
    assert asyncio.run(source.known_names()) is None  # off: no list, and nothing tried the database
    assert asyncio.run(switches.no_names.confirmed()) is None  # no key: no owner's word to count
