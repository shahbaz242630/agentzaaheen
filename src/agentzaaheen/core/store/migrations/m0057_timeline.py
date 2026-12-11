"""Migration 0057: each workspace's timeline, a permanent record of what changed and when (V1 review item 5).

``timeline`` holds one row per change, never one per check: a site going down
or coming back up (the moments the uptime watch already alerts the phone
about), and a project's health moving between "All good", "Needs a look" and
"Urgent". Each row has when it happened, its ``kind`` (``site.down``,
``site.up``, ``health.changed``; later kinds such as an agent's finished work
use the same table), the state it moved from and to (``from_state`` is NULL
for the first one recorded), and one plain-English line written by code from
our own templates, never from a website, log or person.

The row is project-level, behind the same wall as the rest. It is a record,
like the audit log: the app may only read and add, never change or remove one
(no UPDATE or DELETE grant), and nothing prunes it. Nothing new lands in an
archived workspace; deleting a workspace for good removes its timeline too
(``erase_workspace`` learns the table, copied from 0048, unchanged otherwise).

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "timeline"

SQL = r"""
CREATE TABLE agentzaaheen.timeline (
    tenant_id  uuid NOT NULL,
    project_id uuid NOT NULL,
    seq        bigint GENERATED ALWAYS AS IDENTITY,  -- the order changes were kept in
    at         timestamptz NOT NULL,
    kind       text NOT NULL CHECK (char_length(kind) <= 60 AND kind ~ '^[a-z][a-z_]*(\.[a-z][a-z_]*)+$'),
    from_state text CHECK (from_state ~ '^[a-z][a-z_]{0,29}$'),
    to_state   text NOT NULL CHECK (to_state ~ '^[a-z][a-z_]{0,29}$'),
    line       text NOT NULL CHECK (char_length(line) BETWEEN 1 AND 400 AND line !~ '[[:cntrl:]]'),
    PRIMARY KEY (tenant_id, project_id, seq),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id)
);

CREATE INDEX timeline_by_time ON agentzaaheen.timeline (tenant_id, project_id, at);
CREATE INDEX timeline_by_kind ON agentzaaheen.timeline (tenant_id, project_id, kind, seq DESC);

CREATE TRIGGER timeline_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.timeline
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

ALTER TABLE agentzaaheen.timeline ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.timeline FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.timeline
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.timeline FROM PUBLIC;
-- A record: read and added, never changed or deleted by the app.
GRANT SELECT, INSERT ON agentzaaheen.timeline TO agentzaaheen_app;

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
    FOREACH t IN ARRAY ARRAY['timeline', 'email_sends', 'email_senders', 'email_triage_settings',
        'email_classifications', 'email_messages', 'email_mailboxes', 'workspace_connectors', 'folder_index',
        'folder_unblocks', 'local_folders', 'left_laptop', 'board_messages', 'chat_turns', 'chat_conversations',
        'events', 'findings', 'actions', 'bookmarks', 'runs', 'run_starts', 'sealed_secrets',
        'revenue_subscriptions', 'revenue_payments', 'revenue_refunds', 'source_syncs', 'workspace_settings',
        'agent_tool_grants', 'agent_mcp_tools', 'agents', 'workspace_sources', 'scout_runs', 'daily_summaries',
        'customer_name_prints', 'knowledge_pieces']
    LOOP
        EXECUTE format('DELETE FROM agentzaaheen.%I WHERE tenant_id = $1 AND project_id = $2', t)
            USING tenant, target;
    END LOOP;
END
$$;
"""
