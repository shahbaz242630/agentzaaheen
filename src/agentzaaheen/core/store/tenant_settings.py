"""Each tenant's own settings row: time zone, briefing times, meeting day, names (white label A3).

The store keeps what it is told, under the database's own checks (shapes,
gathering before sending). Whether a zone exists, and whether Windows Hello
signed the change, is the policy layer's job. No row means the defaults; the
store does not invent them.

The owner's site address (ADR-042 §8, migration 0053) lives in the same row
but is read and saved on its own (:meth:`TenantSettingsRows.site_address`,
:meth:`TenantSettingsRows.put_site`): saving the other settings never touches it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time

from agentzaaheen.core.store.db import Scoped, require_aware

_GET = """
SELECT time_zone, briefing_gather_time, briefing_send_time, weekly_meeting_day, owner_display_name,
    product_name, changed_by, changed_at
FROM agentzaaheen.tenant_settings WHERE tenant_id = $1
"""
_PUT = """
INSERT INTO agentzaaheen.tenant_settings (tenant_id, time_zone, briefing_gather_time, briefing_send_time,
    weekly_meeting_day, owner_display_name, product_name, changed_by, changed_at, step_up_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
ON CONFLICT (tenant_id) DO UPDATE SET
    time_zone = EXCLUDED.time_zone, briefing_gather_time = EXCLUDED.briefing_gather_time,
    briefing_send_time = EXCLUDED.briefing_send_time, weekly_meeting_day = EXCLUDED.weekly_meeting_day,
    owner_display_name = EXCLUDED.owner_display_name, product_name = EXCLUDED.product_name,
    changed_by = EXCLUDED.changed_by, changed_at = EXCLUDED.changed_at, step_up_at = EXCLUDED.step_up_at
"""

_GET_SITE = "SELECT site_address, changed_at FROM agentzaaheen.tenant_settings WHERE tenant_id = $1"
_PUT_SITE = """
INSERT INTO agentzaaheen.tenant_settings (tenant_id, site_address, changed_by, changed_at, step_up_at)
VALUES ($1, $2, $3, $4, $5)
ON CONFLICT (tenant_id) DO UPDATE SET
    site_address = EXCLUDED.site_address, changed_by = EXCLUDED.changed_by,
    changed_at = EXCLUDED.changed_at, step_up_at = EXCLUDED.step_up_at
"""


@dataclass(frozen=True)
class SettingsRow:
    """One tenant's saved settings. ``weekly_meeting_day`` is a lowercase English day name."""

    time_zone: str
    briefing_gather_time: time
    briefing_send_time: time
    weekly_meeting_day: str
    owner_display_name: str
    product_name: str
    changed_by: str
    changed_at: datetime


class TenantSettingsRows:
    """Repository for the tenant's one settings row (tenant-level, behind the tenant wall)."""

    def __init__(self, scope: Scoped) -> None:
        self._scope = scope
        self._tenant = scope.tenant_id

    async def get(self) -> SettingsRow | None:
        """The saved settings, or ``None`` when the tenant never saved any (the defaults apply)."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_GET, self._tenant)
        return None if record is None else SettingsRow(**dict(record))

    async def put(self, row: SettingsRow, *, step_up_at: datetime) -> None:
        """Save the settings (the first time, or replacing the row), with the signature's time."""
        require_aware(row.changed_at, step_up_at)
        async with self._scope.write("the tenant's settings") as conn:
            await conn.execute(
                _PUT,
                self._tenant,
                row.time_zone,
                row.briefing_gather_time,
                row.briefing_send_time,
                row.weekly_meeting_day,
                row.owner_display_name,
                row.product_name,
                row.changed_by,
                row.changed_at,
                step_up_at,
            )

    async def site_address(self) -> tuple[str, datetime] | None:
        """The saved site address and when the row last changed, or ``None`` while none is set."""
        async with self._scope.connection() as conn:
            record = await conn.fetchrow(_GET_SITE, self._tenant)
        if record is None or record["site_address"] is None:
            return None
        return str(record["site_address"]), record["changed_at"]

    async def put_site(
        self, address: str | None, *, changed_by: str, changed_at: datetime, step_up_at: datetime
    ) -> None:
        """Save the site address (``None`` clears it), with who changed it and the signature's time."""
        require_aware(changed_at, step_up_at)
        async with self._scope.write("the tenant's site address") as conn:
            await conn.execute(_PUT_SITE, self._tenant, address, changed_by, changed_at, step_up_at)
