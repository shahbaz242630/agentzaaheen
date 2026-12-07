"""Migration 0047: each email's Reply-To, and each workspace's triage lists (ADR-045 E3 follow-up).

Two gaps E3 left:

- **Reply-To.** The rule ``high.reply_to_differs`` (L3) was written, but the
  readers kept only From. ``email_messages`` gains ``reply_to``: the Reply-To's
  first bare address (the same shape as ``sender``), and ``reply_to_flag``:
  ``several`` (it named more than one address: the first is kept) or
  ``unreadable`` (it named none that could be read: no address). Both are
  ``customer-pii`` like the sender: never blanked after 30 days (only the body
  is), deleted with the workspace. The app adds them with the row and never
  changes them (its column privileges stay ``body`` and ``body_blanked_at``).
  Emails read before this have neither (no Reply-To known).
- **The owner's lists.** ``email_triage_settings``, behind the workspace wall,
  one row per workspace: the VIP senders (at most 200 plain addresses, which the
  app lowercases, as a text array), the categories the model may call routine (L1;
  only the fixed choices, empty by default so nothing is L1), the languages
  handled (1 to 20 two-letter codes), who changed them last (``user:<uuid>``),
  when, and, when that change lowered the ladder, when their passkey signed it.
  No row means the defaults (no VIPs, nothing routine, English). The app may
  add the row and change its lists; it never deletes it.

``erase_workspace`` learns the table (copied from 0044, unchanged otherwise),
so deleting a workspace for good still empties every workspace table.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "email_triage_settings"

SQL = r"""
-- New columns are empty on every kept row, so no row is read for their checks (no wall needs lifting).
ALTER TABLE agentzaaheen.email_messages
    ADD COLUMN reply_to text
        CHECK (char_length(reply_to) BETWEEN 3 AND 320 AND reply_to ~ '^[^@[:space:]<>]+@[^@[:space:]<>]+$'),
    ADD COLUMN reply_to_flag text CHECK (reply_to_flag IN ('several', 'unreadable')),
    -- "unreadable" has no address; "several" keeps the first one.
    ADD CONSTRAINT email_reply_to_flag
        CHECK (reply_to_flag IS NULL OR (reply_to_flag = 'unreadable') = (reply_to IS NULL));

CREATE TABLE agentzaaheen.email_triage_settings (
    tenant_id          uuid NOT NULL,
    project_id         uuid NOT NULL,
    -- At most 200 plain addresses, each one word with one '@' (the app also caps each at 320 characters).
    vip_senders        text[] NOT NULL
        CHECK (cardinality(vip_senders) <= 200 AND array_position(vip_senders, NULL) IS NULL
            AND (cardinality(vip_senders) = 0 OR array_ndims(vip_senders) = 1)
            AND char_length(array_to_string(vip_senders, ' ')) <= 64400
            AND array_to_string(vip_senders, '') !~ '[[:space:]]'
            AND array_to_string(vip_senders, ' ')
                ~ '^([^@[:space:]<>,]+@[^@[:space:]<>,]+( [^@[:space:]<>,]+@[^@[:space:]<>,]+)*)?$'),
    -- Only the categories an owner may call routine: never a severe one or a rule's own.
    routine_categories text[] NOT NULL
        CHECK (array_position(routine_categories, NULL) IS NULL
            AND (cardinality(routine_categories) = 0 OR array_ndims(routine_categories) = 1)
            AND routine_categories
                <@ ARRAY['how_to', 'account', 'billing', 'bug', 'feedback', 'thanks', 'sales', 'other']::text[]),
    -- ISO 639-1 codes: at least one, at most 20.
    languages          text[] NOT NULL
        CHECK (cardinality(languages) BETWEEN 1 AND 20 AND array_position(languages, NULL) IS NULL
            AND array_ndims(languages) = 1
            AND array_to_string(languages, ' ') ~ '^[a-z][a-z]( [a-z][a-z])*$'),
    changed_by         text NOT NULL CHECK (changed_by ~ '^user:[A-Za-z0-9_.-]{1,64}$'),
    changed_at         timestamptz NOT NULL,
    -- When the person's passkey signed the last change, if it lowered the ladder (else NULL).
    step_up_at         timestamptz,
    PRIMARY KEY (tenant_id, project_id),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id)
);

CREATE TRIGGER email_triage_settings_workspace_open BEFORE INSERT OR UPDATE
    ON agentzaaheen.email_triage_settings
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

ALTER TABLE agentzaaheen.email_triage_settings ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.email_triage_settings FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.email_triage_settings
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.email_triage_settings FROM PUBLIC;
-- Added once, then its lists change; never deleted by the app.
GRANT SELECT, INSERT ON agentzaaheen.email_triage_settings TO agentzaaheen_app;
GRANT UPDATE (vip_senders, routine_categories, languages, changed_by, changed_at, step_up_at)
    ON agentzaaheen.email_triage_settings TO agentzaaheen_app;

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
    FOREACH t IN ARRAY ARRAY['email_triage_settings', 'email_classifications', 'email_messages',
        'email_mailboxes', 'workspace_connectors', 'folder_index', 'folder_unblocks', 'local_folders',
        'left_laptop', 'board_messages', 'chat_turns', 'chat_conversations', 'events', 'findings', 'actions',
        'bookmarks', 'runs', 'run_starts', 'sealed_secrets', 'revenue_subscriptions', 'revenue_payments',
        'revenue_refunds', 'source_syncs', 'workspace_settings', 'agent_tool_grants', 'agent_mcp_tools',
        'agents', 'workspace_sources', 'scout_runs', 'daily_summaries', 'customer_name_prints',
        'knowledge_pieces']
    LOOP
        EXECUTE format('DELETE FROM agentzaaheen.%I WHERE tenant_id = $1 AND project_id = $2', t)
            USING tenant, target;
    END LOOP;
END
$$;
"""
