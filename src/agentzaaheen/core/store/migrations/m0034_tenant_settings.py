"""Migration 0034: each tenant's own settings: time zone, briefing times, meeting day, names (white label A3).

Until now the product assumed one owner in Dubai under our own brand. Each
tenant now keeps one row of its own settings:

- ``time_zone``: the IANA zone of the morning briefing and the clock on the page
  (checked against the zone list by the policy layer; here only its shape);
- ``briefing_gather_time`` and ``briefing_send_time``: when the summaries are
  gathered and the briefing is sent, local time, whole minutes, gathering first;
- ``weekly_meeting_day``: the Board's weekly meeting (the week's minutes);
- ``owner_display_name``: what the page calls the owner (identity is not changed:
  the actor stays ``user:chairman``);
- ``product_name``: the brand shown in the page's frame.

No row means today's values (Asia/Dubai, 05:00, 07:00, Monday, "Chairman",
"Agent Zaaheen"), which are also the columns' defaults, so nothing changes
until the owner saves. Changing a row needs Windows Hello (``step_up_at``).
It is tenant-level, behind the tenant wall; the app may read, add and change
it, never delete it.

Migration 0033 belongs to another slice; this one does not depend on it.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "tenant_settings"

SQL = r"""
CREATE TABLE agentzaaheen.tenant_settings (
    tenant_id            uuid PRIMARY KEY REFERENCES agentzaaheen.tenants (tenant_id),
    time_zone            text NOT NULL DEFAULT 'Asia/Dubai'
        CHECK (char_length(time_zone) BETWEEN 1 AND 64
            AND time_zone ~ '^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+)*$'),
    briefing_gather_time time NOT NULL DEFAULT '05:00'
        CHECK (extract(second FROM briefing_gather_time) = 0),
    briefing_send_time   time NOT NULL DEFAULT '07:00'
        CHECK (extract(second FROM briefing_send_time) = 0),
    weekly_meeting_day   text NOT NULL DEFAULT 'monday'
        CHECK (weekly_meeting_day IN
            ('monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday')),
    owner_display_name   text NOT NULL DEFAULT 'Chairman'
        CHECK (char_length(owner_display_name) BETWEEN 1 AND 60
            AND owner_display_name !~ '[[:cntrl:]]' AND owner_display_name = btrim(owner_display_name)),
    product_name         text NOT NULL DEFAULT 'Agent Zaaheen'
        CHECK (char_length(product_name) BETWEEN 1 AND 40
            AND product_name !~ '[[:cntrl:]]' AND product_name = btrim(product_name)),
    changed_by           text NOT NULL CHECK (changed_by ~ '^(user:chairman|system:[a-z-]+)$'),
    changed_at           timestamptz NOT NULL,
    step_up_at           timestamptz NOT NULL,  -- the Windows Hello signature that allowed the newest change
    -- The summaries are gathered before the briefing that is made from them, the same day.
    CHECK (briefing_gather_time < briefing_send_time)
);

ALTER TABLE agentzaaheen.tenant_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.tenant_settings FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_wall ON agentzaaheen.tenant_settings
    USING (tenant_id = (SELECT agentzaaheen.current_tenant()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant()));

REVOKE ALL ON agentzaaheen.tenant_settings FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON agentzaaheen.tenant_settings TO agentzaaheen_app;  -- changed, never deleted
"""
