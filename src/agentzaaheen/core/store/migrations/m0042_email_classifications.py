"""Migration 0042: each email's class on the escalation ladder (ADR-045 slice E3).

After every poll, code (and, where allowed, the customer's own private model)
puts each new email on the ladder L0-L4. One new table behind the workspace
wall:

- ``email_classifications``: one row per email: which email (by our own id,
  in the same workspace: the foreign key names the workspace too), its class,
  its category (a short fixed word), the ids of the code rules that fired, the
  model host's label or ``rules-only``, how the model's part ended (a code),
  its confidence, and when. **No words of the email**: no subject, body or
  address. Every row is ``untrusted`` (it was judged from an outsider's text,
  so it carries the taint forward; fixed by a CHECK). The app may only add a
  row, once per email; it never changes or deletes one. It is kept after the
  email's body is blanked (30 days) and deleted only with the workspace.

``email_messages`` gains two indexes: one the foreign key needs (its wall and
id together) and one for counting a thread's messages.

``erase_workspace`` learns the table (copied from 0039, unchanged otherwise),
so deleting a workspace for good still empties every workspace table.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "email_classifications"

SQL = r"""
CREATE UNIQUE INDEX email_messages_walled_id ON agentzaaheen.email_messages (tenant_id, project_id, id);
CREATE INDEX email_messages_thread ON agentzaaheen.email_messages
    (tenant_id, project_id, connector, provider_thread_id, received_at);

CREATE TABLE agentzaaheen.email_classifications (
    id            uuid PRIMARY KEY,
    tenant_id     uuid NOT NULL,
    project_id    uuid NOT NULL,
    message_id    uuid NOT NULL,
    class         text NOT NULL CHECK (class IN ('L0', 'L1', 'L2', 'L3', 'L4')),
    category      text NOT NULL CHECK (category ~ '^[a-z][a-z_]{0,39}$'),
    -- The code rules that fired, by id (``severe.money``): at most 32, each a short dotted code.
    rule_ids      text[] NOT NULL
        CHECK (cardinality(rule_ids) <= 32 AND array_position(rule_ids, NULL) IS NULL
            AND (cardinality(rule_ids) = 0 OR array_ndims(rule_ids) = 1)
            AND array_to_string(rule_ids, ' ')
                ~ '^([a-z][a-z_]{0,31}\.[a-z][a-z_]{0,31}( [a-z][a-z_]{0,31}\.[a-z][a-z_]{0,31})*)?$'),
    -- The model host's label, or 'rules-only' when no private model read it.
    model         text NOT NULL CHECK (model ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$'),
    model_outcome text NOT NULL
        CHECK (model_outcome IN ('triage.model_answered', 'triage.model_unsure', 'triage.model_failed',
                                 'triage.rules_only')),
    confidence    double precision CHECK (confidence >= 0 AND confidence <= 1),
    classified_at timestamptz NOT NULL,
    trust         text NOT NULL DEFAULT 'untrusted' CHECK (trust = 'untrusted'),
    created_at    timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id),
    -- The email is in the same workspace: never a class pointing over the wall.
    FOREIGN KEY (tenant_id, project_id, message_id)
        REFERENCES agentzaaheen.email_messages (tenant_id, project_id, id),
    -- Rules only means no model, so no confidence; an answered model always gives one.
    CHECK ((model = 'rules-only') = (model_outcome = 'triage.rules_only')),
    CHECK (model_outcome NOT IN ('triage.model_answered', 'triage.model_unsure') OR confidence IS NOT NULL),
    CHECK (model_outcome <> 'triage.rules_only' OR confidence IS NULL)
);
CREATE UNIQUE INDEX email_classifications_one_per_email ON agentzaaheen.email_classifications
    (tenant_id, project_id, message_id);
CREATE INDEX email_classifications_when ON agentzaaheen.email_classifications
    (tenant_id, project_id, classified_at);

CREATE TRIGGER email_classifications_workspace_open BEFORE INSERT ON agentzaaheen.email_classifications
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

ALTER TABLE agentzaaheen.email_classifications ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.email_classifications FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.email_classifications
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.email_classifications FROM PUBLIC;
-- A class is added once and never changed or deleted by the app.
GRANT SELECT, INSERT ON agentzaaheen.email_classifications TO agentzaaheen_app;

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
        'source_syncs', 'workspace_settings', 'agent_mcp_tools', 'agents', 'workspace_sources', 'scout_runs',
        'daily_summaries', 'customer_name_prints', 'knowledge_pieces']
    LOOP
        EXECUTE format('DELETE FROM agentzaaheen.%I WHERE tenant_id = $1 AND project_id = $2', t)
            USING tenant, target;
    END LOOP;
END
$$;
"""
