"""Migration 0060: the chat's standing "Always allow" grants (ADR-SEC-019, ADR-048 step 2).

Before the chat does anything it asks the person: Deny, Allow once or Always
allow. Asking and "Allow once" leave only audit entries; "Always allow" keeps
one row here, so the same action on the same target runs again without asking:

- in one **chat**: a project's (``for_board`` false) or the Board's (kept in
  Agent Zaaheen's own workspace with ``for_board`` true, like its chat records);
- for one **person** (``person``, ``user:<uuid>``): never anyone else;
- for one **kind** of action and one exact **target** (no patterns);
- signed with that person's passkey (``step_up_at``, never empty), until
  ``expires_at``, at most 30 days after it was given.

One live grant per chat, person, kind and target (a partial unique index). A
grant is never changed or deleted by the app: it is revoked once
(``revoked_at``, ``revoked_by``; trigger ``chat_allow_revoked_once``) and
stays as a record. An expired one is revoked by ``system:expired`` when the
same grant is given again. Deleting a workspace for good removes them
(``erase_workspace`` learns the table, copied from 0059, otherwise unchanged).
59 is taken by a branch built at the same time; versions only need to rise.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "chat_allow_grants"

SQL = r"""
CREATE TABLE agentzaaheen.chat_allow_grants (
    tenant_id   uuid NOT NULL,
    project_id  uuid NOT NULL,
    grant_id    uuid NOT NULL,
    for_board   boolean NOT NULL,
    person      text NOT NULL CHECK (person ~ '^user:[A-Za-z0-9_.-]{1,64}$'),
    kind        text NOT NULL CHECK (kind ~ '^[a-z][a-z_]{0,30}\.[a-z][a-z_]{0,30}$'),
    target      text NOT NULL CHECK (char_length(target) BETWEEN 1 AND 200),
    ask_id      uuid NOT NULL,
    granted_at  timestamptz NOT NULL,
    step_up_at  timestamptz NOT NULL,
    expires_at  timestamptz NOT NULL,
    revoked_at  timestamptz,
    revoked_by  text CHECK (revoked_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    PRIMARY KEY (tenant_id, project_id, grant_id),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id),
    CHECK (expires_at > granted_at AND expires_at <= granted_at + interval '30 days'),
    CHECK ((revoked_at IS NULL) = (revoked_by IS NULL))
);

CREATE UNIQUE INDEX chat_allow_grants_one_live
    ON agentzaaheen.chat_allow_grants (tenant_id, project_id, for_board, person, kind, target)
    WHERE revoked_at IS NULL;

CREATE TRIGGER chat_allow_grants_workspace_open BEFORE INSERT ON agentzaaheen.chat_allow_grants
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

-- Revoked once, and then it stays revoked.
CREATE FUNCTION agentzaaheen.chat_allow_revoked_once() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF OLD.revoked_at IS NOT NULL THEN
        RAISE EXCEPTION 'a revoked grant stays revoked' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER chat_allow_revoked_once BEFORE UPDATE ON agentzaaheen.chat_allow_grants
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.chat_allow_revoked_once();

ALTER TABLE agentzaaheen.chat_allow_grants ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.chat_allow_grants FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.chat_allow_grants
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.chat_allow_grants FROM PUBLIC;
-- Given and read; only revoked, once. Never deleted by the app.
GRANT SELECT, INSERT ON agentzaaheen.chat_allow_grants TO agentzaaheen_app;
GRANT UPDATE (revoked_at, revoked_by) ON agentzaaheen.chat_allow_grants TO agentzaaheen_app;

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
        'email_triage_settings', 'email_classifications', 'email_messages', 'email_mailboxes',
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
