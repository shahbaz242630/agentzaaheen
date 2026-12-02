"""Migration 0024: custom plugins the Chairman uploaded, kept for review only (ADR-041 slice 4a).

``custom_plugins`` holds one row per plugin uploaded as a zip on the
Customize page's Plugins tab: its name, layout and fingerprint, who uploaded
it and when, and ``review``: everything the review screen shows (every file's
path, size, SHA-256 and kind, the text of its text files, the skills inside,
the MCP servers it declares, whether it brings hooks or scripts). The files
themselves are never written to disk and nothing in them runs.

Uploading is only a request: there is no "approved" state in this migration,
so nothing in a plugin can be used by an agent or the chat. Approving its
skills comes with slice 4b (fix forward with a new migration).

Tenant-level, like the custom MCP servers. What was uploaded never changes:
the app may only mark a row removed (rows are kept, as a record of what was
uploaded). One live row per name; a new version is a new upload.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "custom_plugins"

SQL = r"""
CREATE TABLE agentzaaheen.custom_plugins (
    id          uuid PRIMARY KEY,
    tenant_id   uuid NOT NULL,
    name        text NOT NULL CHECK (name ~ '^[a-z][a-z0-9]*(-[a-z0-9]+)*$' AND char_length(name) <= 64),
    layout      text NOT NULL CHECK (layout IN ('claude', 'codex', 'cursor')),
    fingerprint text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    size        integer NOT NULL CHECK (size >= 0 AND size <= 20971520),
    review      jsonb NOT NULL CHECK (jsonb_typeof(review) = 'object'
                    AND jsonb_typeof(review -> 'files') = 'array'
                    AND jsonb_array_length(review -> 'files') <= 300
                    AND octet_length(review::text) <= 16777216),
    status      text NOT NULL CHECK (status IN ('requested', 'removed')),
    added_by    text NOT NULL CHECK (added_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    added_at    timestamptz NOT NULL,
    removed_by  text CHECK (removed_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    removed_at  timestamptz CHECK (removed_at IS NULL OR removed_at >= added_at),
    UNIQUE (tenant_id, id),
    -- The review is of this plugin: its name and fingerprint inside match the row's.
    CHECK (review ->> 'name' = name AND review ->> 'fingerprint' = fingerprint AND review ->> 'layout' = layout),
    -- Removed means someone removed it, at a time; otherwise neither is set.
    CHECK ((status = 'removed') = (removed_by IS NOT NULL AND removed_at IS NOT NULL))
);
-- One live plugin per name.
CREATE UNIQUE INDEX custom_plugins_one_live ON agentzaaheen.custom_plugins (tenant_id, name)
    WHERE status <> 'removed';
CREATE INDEX custom_plugins_by_tenant ON agentzaaheen.custom_plugins (tenant_id, added_at);

-- A removed plugin stays removed.
CREATE FUNCTION agentzaaheen.custom_plugin_removed_stays() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF OLD.status = 'removed' THEN
        RAISE EXCEPTION 'a removed custom plugin cannot change' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER custom_plugin_removed_check BEFORE UPDATE ON agentzaaheen.custom_plugins
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.custom_plugin_removed_stays();

ALTER TABLE agentzaaheen.custom_plugins ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.custom_plugins FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_wall ON agentzaaheen.custom_plugins
    USING (tenant_id = (SELECT agentzaaheen.current_tenant()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant()));

REVOKE ALL ON agentzaaheen.custom_plugins FROM PUBLIC;
REVOKE ALL ON FUNCTION agentzaaheen.custom_plugin_removed_stays() FROM PUBLIC;
GRANT SELECT, INSERT ON agentzaaheen.custom_plugins TO agentzaaheen_app;
GRANT UPDATE (status, removed_by, removed_at) ON agentzaaheen.custom_plugins TO agentzaaheen_app;
"""
