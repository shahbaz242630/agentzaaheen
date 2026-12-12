"""Migration 0059: a person's own mark on an email that waited for them (V1 review, Email tab, 12 Dec 2026).

The Email tab lists the emails that need a person (L3 high, L4 severe, no reply approved or sent). Until
now nothing could take one off that list, so Home's "Action required" could only count the last day. Two
marks now can, both a person's own word:

- ``dealt_with``: they handled it (answered it elsewhere, made the call, fixed the problem);
- ``not_important``: it did not need them after all.

``email_marks`` holds one row per marked email: who, when and which mark. It is a **separate** record:
the email's class (``email_classifications``) never changes, so the safety record of how it was sorted
stays exactly as it was (the trigger ``email_class_only_raised`` still lets a class only go up). A marked
email simply no longer "waits for a person" (``WAITING_FOR_A_PERSON`` in ``core.store.email_report``).

The row is project-level, behind the same wall as the rest, and points at an email of the same
workspace. Like the audit log it is only read and added: the first mark on an email is kept, never
changed or removed by the app (no UPDATE or DELETE grant). Every mark is audited by the code in the
same transaction. Nothing new lands in an archived workspace; deleting a workspace for good removes its
marks too (``erase_workspace`` learns the table, copied from 0058, unchanged otherwise).

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "email_marks"

SQL = r"""
CREATE TABLE agentzaaheen.email_marks (
    tenant_id  uuid NOT NULL,
    project_id uuid NOT NULL,
    message_id uuid NOT NULL,
    mark       text NOT NULL CHECK (mark IN ('dealt_with', 'not_important')),
    marked_by  text NOT NULL CHECK (char_length(marked_by) BETWEEN 1 AND 200 AND marked_by !~ '[[:cntrl:]]'),
    marked_at  timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, project_id, message_id),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id),
    -- The email is in the same workspace: never a mark pointing over the wall.
    FOREIGN KEY (tenant_id, project_id, message_id)
        REFERENCES agentzaaheen.email_messages (tenant_id, project_id, id)
);

CREATE TRIGGER email_marks_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.email_marks
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

ALTER TABLE agentzaaheen.email_marks ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.email_marks FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.email_marks
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.email_marks FROM PUBLIC;
-- A record: read and added, never changed or deleted by the app.
GRANT SELECT, INSERT ON agentzaaheen.email_marks TO agentzaaheen_app;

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
    FOREACH t IN ARRAY ARRAY['agent_tasks', 'timeline', 'email_marks', 'email_sends', 'email_senders',
        'email_triage_settings', 'email_classifications', 'email_messages', 'email_mailboxes', 'workspace_connectors', 'folder_index',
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
