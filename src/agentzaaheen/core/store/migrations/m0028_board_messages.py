"""Migration 0028: the message board's store, one channel per workspace (ADR-038, F14 slice 1).

``board_messages`` holds the notes agents leave each other and the Board:
requests and discussion, never orders. Slice 1 has one channel per
workspace (the project's own); department, ``board`` and ``help`` channels
come in slice 2. A message is written only by the runner at the end of a run,
after the leak check (ADR-036 checkpoint 4), or later by the Chairman; it is
read by the next runs in the same workspace as untrusted text.

Messages sit behind the workspace walls like every other workspace row. They
are a record, like the audit log: the app may only read and add, never change
or remove one (no UPDATE or DELETE grant). Deleting a workspace for good
removes them with the rest of its rows.

This migration also fixes ``erase_workspace``: tables added after migration
0020 were not in its list. ``agent_mcp_tools`` (0022) points at ``agents``,
so deleting for good a workspace whose agents had been given custom MCP tools
failed on that link. It is now erased first; ``board_messages`` is added.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "board_messages"

SQL = r"""
CREATE TABLE agentzaaheen.board_messages (
    id          uuid PRIMARY KEY,
    seq         bigint GENERATED ALWAYS AS IDENTITY UNIQUE,  -- the order messages were kept in
    tenant_id   uuid NOT NULL,
    project_id  uuid NOT NULL,
    author      text NOT NULL CHECK (author ~ '^(agent:[0-9a-f-]{36}|user:chairman)$'),
    role        text CHECK (role ~ '^[a-z0-9][a-z0-9-]{0,63}$'),
    run_id      uuid,
    kind        text NOT NULL CHECK (kind IN ('request', 'discussion')),
    body        text NOT NULL CHECK (char_length(body) BETWEEN 1 AND 1000),
    posted_at   timestamptz NOT NULL,
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id),
    -- an agent writes from a run and names its role; the Chairman writes from neither
    CHECK (CASE WHEN author LIKE 'agent:%' THEN run_id IS NOT NULL AND role IS NOT NULL
        ELSE run_id IS NULL AND role IS NULL END)
);

CREATE INDEX board_messages_newest ON agentzaaheen.board_messages (tenant_id, project_id, seq DESC);

CREATE TRIGGER board_messages_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.board_messages
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

ALTER TABLE agentzaaheen.board_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.board_messages FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.board_messages
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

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
    FOREACH t IN ARRAY ARRAY['board_messages', 'chat_turns', 'chat_conversations', 'events', 'findings',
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

REVOKE ALL ON agentzaaheen.board_messages FROM PUBLIC;
GRANT SELECT, INSERT ON agentzaaheen.board_messages TO agentzaaheen_app;
"""
