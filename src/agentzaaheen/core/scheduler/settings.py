"""The morning schedule from the tenant's own settings (white label A3).

:func:`read_schedule` reads the tenant's settings row and turns it into a
:class:`~agentzaaheen.core.scheduler.briefing.Schedule`. No row means today's
defaults (Asia/Dubai, 05:00, 07:00, Monday). A zone given at start
(``--briefing-zone``) still wins over the saved one, so an older start-up
command keeps working. A saved zone this computer does not know (an old time
zone list) falls back to the default and says so, rather than stopping the
briefing.
"""

from __future__ import annotations

from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from agentzaaheen.core.scheduler.briefing import DEFAULT_ZONE, WEEKDAYS, Schedule
from agentzaaheen.core.sdk import get_logger, say
from agentzaaheen.core.store import Scoped, SettingsRow, TenantSettingsRows


def schedule_of(row: SettingsRow | None, *, zone: ZoneInfo | None = None) -> Schedule:
    """The schedule for a saved settings row (``None``: the defaults); ``zone`` overrides the saved zone."""
    if row is None:
        return Schedule() if zone is None else Schedule(zone=zone)
    return Schedule(
        zone=zone or _zone(row.time_zone),
        gather_at=row.briefing_gather_time,
        brief_at=row.briefing_send_time,
        meeting_day=WEEKDAYS.index(row.weekly_meeting_day),
    )


async def read_schedule(scope: Scoped, *, zone: ZoneInfo | None = None) -> Schedule:
    """The tenant's schedule now, read fresh (a change saved on the page applies at the next check)."""
    return schedule_of(await TenantSettingsRows(scope).get(), zone=zone)


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        say(get_logger("agentzaaheen.scheduler"), "briefing_zone_unknown")
        return ZoneInfo(DEFAULT_ZONE)
