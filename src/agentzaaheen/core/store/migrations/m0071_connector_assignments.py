"""Migration 0071: which project a shared account's item belongs to, as the owner said (20 Dec 2026).

One Healthchecks project often holds the checks of every product the owner runs, read with one
read-only key. The app matches each check to its workspace by itself (a tag, else a name:
``core.sdk.shared``); a check it cannot match (or matches twice) is listed for the owner, who says
"this check belongs to project X". That answer is one row of ``connector_assignments``:

- ``connector`` (``healthchecks``) and ``item_key``: the vendor's own stable id for the item
  (Healthchecks: ``unique_key``). Never its name, notes or ping address;
- ``project_id``: the workspace it belongs to. Behind that workspace's wall, like its connections:
  the tenant-wide read goes one active workspace at a time;
- ``assigned_by``, ``assigned_at`` and ``step_up_at``: the owner, when, and the passkey signature
  that allowed it (an assignment is an owner's settings change, signed for exactly that item and
  project).

One item belongs to one workspace at most: ``UNIQUE (tenant_id, connector, item_key)``. Moving it
deletes the old row first. The app adds, reads and deletes rows (clearing an assignment), never
changes one; a new row needs the workspace open. ``erase_workspace`` learns
``connector_assignments`` (copied from 0067, otherwise unchanged).

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "connector_assignments"

SQL = r"""
CREATE TABLE agentzaaheen.connector_assignments (
    tenant_id    uuid NOT NULL,
    project_id   uuid NOT NULL,
    connector    text NOT NULL CHECK (connector ~ '^[a-z][a-z0-9_-]{0,63}$'),
    item_key     text NOT NULL CHECK (item_key ~ '^[A-Za-z0-9_-]{1,64}$'),
    assigned_by  text NOT NULL CHECK (assigned_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    assigned_at  timestamptz NOT NULL,
    step_up_at   timestamptz NOT NULL,  -- the passkey signature that allowed it
    PRIMARY KEY (tenant_id, project_id, connector, item_key),
    UNIQUE (tenant_id, connector, item_key),  -- one item belongs to one workspace at most
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id)
);

CREATE TRIGGER connector_assignments_workspace_open BEFORE INSERT ON agentzaaheen.connector_assignments
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

ALTER TABLE agentzaaheen.connector_assignments ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.connector_assignments FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.connector_assignments
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.connector_assignments FROM PUBLIC;
-- Added, read and cleared (deleted); never changed in place.
GRANT SELECT, INSERT, DELETE ON agentzaaheen.connector_assignments TO agentzaaheen_app;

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
    FOREACH t IN ARRAY ARRAY['connector_assignments', 'chain_reviews', 'chat_allow_grants', 'agent_tasks', 'timeline',
        'email_marks',
        'email_sends', 'email_senders',
        'email_triage_settings', 'email_classifications', 'email_messages', 'email_shared_mailboxes',
        'email_mailboxes',
        'workspace_connectors', 'folder_index', 'folder_unblocks', 'local_folders', 'left_laptop',
        'board_messages', 'chat_turns', 'chat_conversations', 'events', 'findings', 'actions', 'bookmarks',
        'runs', 'run_starts', 'sealed_secrets', 'revenue_subscriptions', 'revenue_payments', 'revenue_refunds',
        'source_syncs', 'workspace_settings', 'agent_tool_grants', 'agent_mcp_tools', 'agent_chains', 'agents',
        'workspace_sources', 'scout_runs', 'daily_summaries', 'customer_name_prints', 'knowledge_pieces']
    LOOP
        EXECUTE format('DELETE FROM agentzaaheen.%I WHERE tenant_id = $1 AND project_id = $2', t)
            USING tenant, target;
    END LOOP;
END
$$;
"""
