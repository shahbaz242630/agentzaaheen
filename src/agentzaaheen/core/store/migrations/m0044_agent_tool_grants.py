"""Migration 0044: built-in tools an agent may use only after a person's explicit yes (ADR-045 slice E4).

An agent's job card can name ``email.draft`` (the Support starter role does),
but naming it only makes the agent *eligible*: it may draft email replies
only once an owner or admin of that workspace said yes on the Agents tab with
their own passkey. One new table behind the workspace wall:

- ``agent_tool_grants``: which agent (in the same workspace: the foreign key
  names the workspace too), which built-in tool (only ``email.draft`` today,
  fixed by a CHECK), who said yes (``user:<uuid>``), when, and when their
  passkey signed it (never empty: no grant without a step-up). A grant is
  never changed: it is taken away (deleted) and given again.

``erase_workspace`` learns the table (copied from 0042, unchanged otherwise),
so deleting a workspace for good still empties every workspace table.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "agent_tool_grants"

SQL = r"""
CREATE TABLE agentzaaheen.agent_tool_grants (
    tenant_id   uuid NOT NULL,
    project_id  uuid NOT NULL,
    agent_id    uuid NOT NULL,
    tool        text NOT NULL CHECK (tool IN ('email.draft')),
    given_by    text NOT NULL CHECK (given_by ~ '^user:[A-Za-z0-9_.-]{1,64}$'),
    given_at    timestamptz NOT NULL,
    step_up_at  timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, project_id, agent_id, tool),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id),
    -- The agent is in the same workspace: never a grant pointing over the wall.
    FOREIGN KEY (tenant_id, project_id, agent_id)
        REFERENCES agentzaaheen.agents (tenant_id, project_id, agent_id)
);

CREATE TRIGGER agent_tool_grants_workspace_open BEFORE INSERT ON agentzaaheen.agent_tool_grants
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

ALTER TABLE agentzaaheen.agent_tool_grants ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.agent_tool_grants FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.agent_tool_grants
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.agent_tool_grants FROM PUBLIC;
-- Given and taken away, never changed.
GRANT SELECT, INSERT, DELETE ON agentzaaheen.agent_tool_grants TO agentzaaheen_app;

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
    FOREACH t IN ARRAY ARRAY['email_classifications', 'email_messages', 'email_mailboxes',
        'workspace_connectors', 'folder_index', 'folder_unblocks', 'local_folders', 'left_laptop',
        'board_messages', 'chat_turns', 'chat_conversations', 'events', 'findings', 'actions', 'bookmarks',
        'runs', 'run_starts', 'sealed_secrets', 'revenue_subscriptions', 'revenue_payments', 'revenue_refunds',
        'source_syncs', 'workspace_settings', 'agent_tool_grants', 'agent_mcp_tools', 'agents',
        'workspace_sources', 'scout_runs', 'daily_summaries', 'customer_name_prints', 'knowledge_pieces']
    LOOP
        EXECUTE format('DELETE FROM agentzaaheen.%I WHERE tenant_id = $1 AND project_id = $2', t)
            USING tenant, target;
    END LOOP;
END
$$;
"""
