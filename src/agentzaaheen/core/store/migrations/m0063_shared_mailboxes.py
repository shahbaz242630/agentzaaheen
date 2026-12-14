"""Migration 0063: an Outlook connection's shared mailboxes (ADR-SEC-020, 14 Dec 2026).

An owner may connect Outlook with "Also read shared mailboxes" (delegated ``Mail.Read.Shared``) and then list
the shared mailboxes to read. Three changes, all behind the same workspace wall:

- ``email_mailboxes.shared_read``: whether the connection asked for the shared-mailbox permission. At every
  token refresh the grant must equal exactly the set it asked for. ``false`` for every connection made before
  (they keep working unchanged); written only when a connection is made (again).
- ``email_shared_mailboxes``: one row per shared mailbox an owner listed on a connection (at most 10, counted
  by the code): its address (the team's own, shown on the Email tab), since when its mail is read, Graph's delta
  state token it goes on from, and how its last read ended. It belongs to its mailbox row (a foreign key). The
  app adds a row (owner + passkey, audited by the code), moves its poll state, and deletes it when the owner
  removes it, or when the connection is made again (a new sign-in must be proven again).
- ``email_messages.mailbox``: which shared mailbox an email came from; ``NULL`` for the connected mailbox itself
  (every email kept before). Removing a shared mailbox keeps its emails (their bodies still go after 30 days).

``erase_workspace`` learns the new table (copied from 0060, otherwise unchanged).

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "shared_mailboxes"

SQL = r"""
ALTER TABLE agentzaaheen.email_mailboxes ADD COLUMN shared_read boolean NOT NULL DEFAULT false;
GRANT UPDATE (shared_read) ON agentzaaheen.email_mailboxes TO agentzaaheen_app;

ALTER TABLE agentzaaheen.email_messages ADD COLUMN mailbox text
    CHECK (char_length(mailbox) BETWEEN 3 AND 320 AND mailbox ~ '^[a-z0-9._+-]+@[a-z0-9.-]+$');

CREATE TABLE agentzaaheen.email_shared_mailboxes (
    tenant_id       uuid NOT NULL,
    project_id      uuid NOT NULL,
    connector       text NOT NULL CHECK (connector ~ '^[a-z][a-z0-9_-]{0,63}$'),
    address         text NOT NULL
        CHECK (char_length(address) BETWEEN 3 AND 320 AND address ~ '^[a-z0-9._+-]+@[a-z0-9.-]+$'),
    since           timestamptz NOT NULL,
    sync_cursor     text CHECK (char_length(sync_cursor) <= 4006
        AND sync_cursor ~ '^(delta|skip):[A-Za-z0-9._~=+/-]+$'),
    last_poll_at    timestamptz,
    last_poll_code  text CHECK (last_poll_code ~ '^[a-z0-9_]+(\.[a-z0-9_]+)*$' AND char_length(last_poll_code) <= 64),
    added_by        text NOT NULL CHECK (added_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    added_at        timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, project_id, connector, address),
    FOREIGN KEY (tenant_id, project_id, connector)
        REFERENCES agentzaaheen.email_mailboxes (tenant_id, project_id, connector),
    CHECK ((last_poll_at IS NULL) = (last_poll_code IS NULL))
);

CREATE TRIGGER email_shared_mailboxes_workspace_open BEFORE INSERT OR UPDATE
    ON agentzaaheen.email_shared_mailboxes
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

ALTER TABLE agentzaaheen.email_shared_mailboxes ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.email_shared_mailboxes FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.email_shared_mailboxes
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.email_shared_mailboxes FROM PUBLIC;
-- Added and removed by an owner (audited by the code); only its poll state moves.
GRANT SELECT, INSERT, DELETE ON agentzaaheen.email_shared_mailboxes TO agentzaaheen_app;
GRANT UPDATE (sync_cursor, last_poll_at, last_poll_code) ON agentzaaheen.email_shared_mailboxes
    TO agentzaaheen_app;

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
    FOREACH t IN ARRAY ARRAY['chat_allow_grants', 'agent_tasks', 'timeline', 'email_marks', 'email_sends',
        'email_senders',
        'email_triage_settings', 'email_classifications', 'email_messages', 'email_shared_mailboxes',
        'email_mailboxes',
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
