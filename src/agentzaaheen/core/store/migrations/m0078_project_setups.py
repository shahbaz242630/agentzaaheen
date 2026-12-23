"""Migration 0078: a project's approved setup (23 Dec 2026).

The scout drafts a project's brief and code picks its product documents. Both
come from repository text, which is untrusted, so neither is used until a
person approved exactly those words and paths with a passkey: only then is it
kept here. Agents read this brief, and the knowledge job reads these documents.

``project_setups`` has at most one row per workspace, behind the project wall.
The app adds, reads and changes it, never deletes it; only a person sets it.
Deleting a workspace for good removes it (``erase_workspace``).

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "project_setups"

SQL = r"""
CREATE TABLE agentzaaheen.project_setups (
    tenant_id  uuid NOT NULL,
    project_id uuid NOT NULL,
    brief      text NOT NULL CHECK (char_length(brief) BETWEEN 1 AND 4000),
    documents  text[] NOT NULL CHECK (
        cardinality(documents) <= 12 AND array_position(documents, NULL) IS NULL
        AND char_length(array_to_string(documents, '')) <= 2400
    ),
    set_by     text NOT NULL CHECK (set_by ~ '^user:[A-Za-z0-9_.-]{1,64}$'),
    set_at     timestamptz NOT NULL,
    step_up_at timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, project_id),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id)
);

CREATE TRIGGER project_setups_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.project_setups
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

ALTER TABLE agentzaaheen.project_setups ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.project_setups FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.project_setups
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.project_setups FROM PUBLIC;
GRANT SELECT, INSERT ON agentzaaheen.project_setups TO agentzaaheen_app;
GRANT UPDATE (brief, documents, set_by, set_at, step_up_at) ON agentzaaheen.project_setups TO agentzaaheen_app;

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
    FOREACH t IN ARRAY ARRAY['project_setups',
        'lesson_runs', 'lesson_work_evidence', 'lesson_uses', 'lesson_evidence', 'lessons',
        'connector_assignments', 'chain_reviews', 'chat_allow_grants', 'agent_tasks', 'timeline',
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
