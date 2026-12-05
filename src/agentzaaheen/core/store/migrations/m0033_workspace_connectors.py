"""Migration 0033: the connectors a workspace has connected itself (F21 slice 2, ADR-SEC-015 draft).

A customer connects a service (Stripe, Paddle, GitHub...) to one of their
projects from the dashboard. ``workspace_connectors`` keeps what is not secret
about each connection: its status, its settings, who connected it and when,
and what the last probe and the last read said. **The key itself is never
here**: it is sealed in ``sealed_secrets`` under the same workspace and
connector, behind the same wall.

- One row a connection. At most one row that is not ``removed`` per
  (tenant, workspace, connector): connecting again after a removal starts a new
  row, and the removed one is kept as history. A removed row never changes again.
- ``status`` is one of ``live``, ``failing`` (reads stopped working),
  ``refused_now_writes`` (the daily recheck found the key can now write, so
  reading stopped), ``disconnected`` (the key was taken away, the settings
  kept) and ``removed``.
- ``settings`` is a small JSON object of non-secret choices (at most 4 KB).
  Probe and read results are short reason codes only, never a vendor's message.

The wall is per workspace, like every project row. The app may add a row and
change its status and results, never its identity, and never delete one;
deleting a workspace for good removes them with the rest of its rows.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "workspace_connectors"

SQL = r"""
CREATE TABLE agentzaaheen.workspace_connectors (
    id               uuid PRIMARY KEY,
    tenant_id        uuid NOT NULL,
    project_id       uuid NOT NULL,
    connector        text NOT NULL CHECK (connector ~ '^[a-z][a-z0-9_-]{0,63}$'),
    status           text NOT NULL
        CHECK (status IN ('live', 'failing', 'refused_now_writes', 'disconnected', 'removed')),
    -- Non-secret choices only (the key is in sealed_secrets): a JSON object of at most 4 KB.
    settings         jsonb NOT NULL
        CHECK (jsonb_typeof(settings) = 'object' AND octet_length(settings::text) <= 4096),
    connected_by     text NOT NULL CHECK (connected_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    connected_at     timestamptz NOT NULL,
    rotated_at       timestamptz CHECK (rotated_at IS NULL OR rotated_at >= connected_at),
    status_by        text NOT NULL CHECK (status_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    status_at        timestamptz NOT NULL CHECK (status_at >= connected_at),
    -- A connection is kept only after its probes ran, so there is always a last probe.
    last_probe_at    timestamptz NOT NULL,
    last_probe_codes text[] NOT NULL CHECK (cardinality(last_probe_codes) BETWEEN 1 AND 8
        AND array_position(last_probe_codes, NULL) IS NULL
        AND octet_length(array_to_string(last_probe_codes, ',')) <= 520
        AND array_to_string(last_probe_codes, ',') ~ '^[a-z0-9_]+(\.[a-z0-9_]+)*(,[a-z0-9_]+(\.[a-z0-9_]+)*)*$'),
    last_read_at     timestamptz,
    last_read_code   text CHECK (last_read_code ~ '^[a-z0-9_]+(\.[a-z0-9_]+)*$' AND char_length(last_read_code) <= 64),
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id),
    -- A read is written down with its result, or not at all.
    CHECK ((last_read_at IS NULL) = (last_read_code IS NULL))
);
-- One connection per connector in a workspace; removed ones stay as history.
CREATE UNIQUE INDEX workspace_connectors_one_live ON agentzaaheen.workspace_connectors
    (tenant_id, project_id, connector) WHERE status <> 'removed';

-- A removed connection stays removed: connecting again starts a new row.
CREATE FUNCTION agentzaaheen.workspace_connector_removed_stays() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF OLD.status = 'removed' THEN
        RAISE EXCEPTION 'a removed connection cannot change' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER workspace_connector_removed_check BEFORE UPDATE ON agentzaaheen.workspace_connectors
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_connector_removed_stays();

CREATE TRIGGER workspace_connectors_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.workspace_connectors
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();
ALTER TABLE agentzaaheen.workspace_connectors ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.workspace_connectors FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.workspace_connectors
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.workspace_connectors FROM PUBLIC;
REVOKE ALL ON FUNCTION agentzaaheen.workspace_connector_removed_stays() FROM PUBLIC;
GRANT SELECT, INSERT ON agentzaaheen.workspace_connectors TO agentzaaheen_app;  -- never deleted by the app
GRANT UPDATE (status, settings, connected_by, connected_at, rotated_at, status_by, status_at, last_probe_at,
    last_probe_codes, last_read_at, last_read_code, updated_at)
    ON agentzaaheen.workspace_connectors TO agentzaaheen_app;
"""

SQL += r"""
-- Deleting for good: every workspace table, children before what they point at.
CREATE OR REPLACE FUNCTION agentzaaheen.erase_workspace(
    target uuid, by_whom text, step timestamptz, at_time timestamptz
) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    tenant uuid := agentzaaheen.current_tenant();
    t text;
BEGIN
    IF target IS DISTINCT FROM agentzaaheen.current_workspace() THEN
        RAISE EXCEPTION 'only the workspace this transaction is for' USING ERRCODE = 'insufficient_privilege';
    END IF;
    UPDATE agentzaaheen.workspaces
        SET state = 'deleted', state_changed_by = by_whom, state_changed_at = at_time, step_up_at = step
        WHERE tenant_id = tenant AND workspace_id = target AND state = 'archived';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'only an archived workspace can be deleted' USING ERRCODE = 'check_violation';
    END IF;
    FOREACH t IN ARRAY ARRAY['workspace_connectors', 'folder_index', 'folder_unblocks', 'local_folders',
        'left_laptop', 'board_messages', 'chat_turns', 'chat_conversations', 'events', 'findings',
        'actions', 'bookmarks', 'runs', 'run_starts', 'sealed_secrets', 'revenue_subscriptions',
        'revenue_payments', 'revenue_refunds', 'source_syncs', 'workspace_settings', 'agent_mcp_tools',
        'agents', 'workspace_sources', 'scout_runs', 'daily_summaries', 'customer_name_prints',
        'knowledge_pieces']
    LOOP
        EXECUTE format('DELETE FROM agentzaaheen.%I WHERE tenant_id = $1 AND project_id = $2', t)
            USING tenant, target;
    END LOOP;
END
$$;
"""
