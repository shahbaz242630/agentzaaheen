"""Migration 0039: the mailboxes a workspace connected, and the emails read from them (ADR-045 slice E1).

A customer connects their own mailbox (Gmail first) to one of their projects
from the Connectors tab, signing in with their own OAuth app. The connection
itself is a ``workspace_connectors`` row and its tokens are sealed in
``sealed_secrets``, as for any connector (0033). Two new tables, both behind
the workspace wall:

- ``email_mailboxes``: one row per connected mailbox: its address (shown on
  the Connectors card), the time it was connected (nothing older is read), the
  provider's history id the poller goes on from, the last poll and how it
  ended, and how many token refreshes in a row were refused (three means
  "needs reconnecting"). Kept up to date by the app, deleted only with the
  workspace.
- ``email_messages``: one row per email read, cut down by code: provider ids,
  when it arrived and was read, the sender's bare address, the subject, a
  plain-text body of at most 100 KB, attachment names, types and sizes only (a
  JSON list, never their content), the SPF/DKIM/DMARC verdicts and the loop
  headers. Every row is ``customer-pii`` and ``untrusted`` (fixed by a CHECK).
  ``body_expires_at`` is exactly 30 days after arrival; after it the body is
  blanked (``body`` NULL, ``body_blanked_at`` set) and never comes back. The app
  may add a row and blank its body, nothing else; one row per provider message.

``erase_workspace`` learns both tables, so deleting a workspace for good still
empties every workspace table.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "email_messages"

SQL = r"""
CREATE TABLE agentzaaheen.email_mailboxes (
    tenant_id        uuid NOT NULL,
    project_id       uuid NOT NULL,
    connector        text NOT NULL CHECK (connector ~ '^[a-z][a-z0-9_-]{0,63}$'),
    address          text NOT NULL
        CHECK (char_length(address) BETWEEN 3 AND 320 AND address ~ '^[^@[:space:]<>]+@[^@[:space:]<>]+$'),
    since            timestamptz NOT NULL,
    history_id       text CHECK (history_id ~ '^[0-9]{1,20}$'),
    last_poll_at     timestamptz,
    last_poll_code   text CHECK (last_poll_code ~ '^[a-z0-9_]+(\.[a-z0-9_]+)*$' AND char_length(last_poll_code) <= 64),
    refresh_failures integer NOT NULL DEFAULT 0 CHECK (refresh_failures BETWEEN 0 AND 1000),
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, project_id, connector),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id),
    CHECK ((last_poll_at IS NULL) = (last_poll_code IS NULL))
);

CREATE TABLE agentzaaheen.email_messages (
    id                  uuid PRIMARY KEY,
    tenant_id           uuid NOT NULL,
    project_id          uuid NOT NULL,
    connector           text NOT NULL CHECK (connector ~ '^[a-z][a-z0-9_-]{0,63}$'),
    provider_message_id text NOT NULL CHECK (provider_message_id ~ '^[A-Za-z0-9_-]{1,128}$'),
    provider_thread_id  text NOT NULL CHECK (provider_thread_id ~ '^[A-Za-z0-9_-]{1,128}$'),
    received_at         timestamptz NOT NULL,
    fetched_at          timestamptz NOT NULL,
    sender              text NOT NULL
        CHECK (char_length(sender) BETWEEN 3 AND 320 AND sender ~ '^[^@[:space:]<>]+@[^@[:space:]<>]+$'),
    subject             text NOT NULL CHECK (char_length(subject) <= 998 AND subject !~ '[[:cntrl:]]'),
    -- Plain text only, at most 100 KB; NULL once blanked.
    body                text CHECK (octet_length(body) <= 102400),
    body_cut            boolean NOT NULL,
    body_expires_at     timestamptz NOT NULL,
    body_blanked_at     timestamptz,
    -- Names, types and sizes only: a JSON list of at most 50 small objects, never content (50 names of 255
    -- four-byte characters still fit, so a real email is never refused for its attachment list).
    attachments         jsonb NOT NULL
        CHECK (jsonb_typeof(attachments) = 'array' AND jsonb_array_length(attachments) <= 50
            AND octet_length(attachments::text) <= 65536),
    spf                 text NOT NULL
        CHECK (spf IN ('pass', 'fail', 'softfail', 'neutral', 'none', 'temperror', 'permerror', 'unknown')),
    dkim                text NOT NULL
        CHECK (dkim IN ('pass', 'fail', 'softfail', 'neutral', 'none', 'temperror', 'permerror', 'unknown')),
    dmarc               text NOT NULL
        CHECK (dmarc IN ('pass', 'fail', 'softfail', 'neutral', 'none', 'temperror', 'permerror', 'unknown')),
    auto_submitted      text CHECK (char_length(auto_submitted) <= 200 AND auto_submitted !~ '[[:cntrl:]]'),
    list_id             text CHECK (char_length(list_id) <= 200 AND list_id !~ '[[:cntrl:]]'),
    precedence          text CHECK (char_length(precedence) <= 200 AND precedence !~ '[[:cntrl:]]'),
    data_class          text NOT NULL DEFAULT 'customer-pii' CHECK (data_class = 'customer-pii'),
    trust               text NOT NULL DEFAULT 'untrusted' CHECK (trust = 'untrusted'),
    created_at          timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id),
    -- The raw body is kept 30 days from arrival, never longer.
    CONSTRAINT email_body_thirty_days CHECK (body_expires_at = received_at + interval '30 days'),
    -- A blanked body is gone: no text, and when it went.
    CONSTRAINT email_body_blanked CHECK (body_blanked_at IS NULL OR body IS NULL),
    CONSTRAINT email_body_or_blanked CHECK (body IS NOT NULL OR body_blanked_at IS NOT NULL)
);
CREATE UNIQUE INDEX email_messages_one_per_message ON agentzaaheen.email_messages
    (tenant_id, project_id, connector, provider_message_id);
CREATE INDEX email_messages_fetched ON agentzaaheen.email_messages (tenant_id, project_id, connector, fetched_at);
CREATE INDEX email_messages_body_expiry ON agentzaaheen.email_messages (tenant_id, project_id, body_expires_at)
    WHERE body IS NOT NULL;

-- A blanked body never comes back, and nothing else about a kept email changes.
CREATE FUNCTION agentzaaheen.email_body_stays_blank() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF OLD.body IS NULL AND NEW.body IS NOT NULL THEN
        RAISE EXCEPTION 'a blanked email body cannot come back' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER email_body_blank_check BEFORE UPDATE ON agentzaaheen.email_messages
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.email_body_stays_blank();

CREATE TRIGGER email_mailboxes_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.email_mailboxes
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();
CREATE TRIGGER email_messages_workspace_open BEFORE INSERT ON agentzaaheen.email_messages
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

ALTER TABLE agentzaaheen.email_mailboxes ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.email_mailboxes FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.email_mailboxes
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));
ALTER TABLE agentzaaheen.email_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.email_messages FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.email_messages
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.email_mailboxes, agentzaaheen.email_messages FROM PUBLIC;
REVOKE ALL ON FUNCTION agentzaaheen.email_body_stays_blank() FROM PUBLIC;
-- A mailbox is started (again) and its poll state moves; never deleted by the app.
GRANT SELECT, INSERT ON agentzaaheen.email_mailboxes TO agentzaaheen_app;
GRANT UPDATE (address, since, history_id, last_poll_at, last_poll_code, refresh_failures, updated_at)
    ON agentzaaheen.email_mailboxes TO agentzaaheen_app;
-- An email is added and later its body blanked: nothing else changes, and the app never deletes one.
GRANT SELECT, INSERT ON agentzaaheen.email_messages TO agentzaaheen_app;
GRANT UPDATE (body, body_blanked_at) ON agentzaaheen.email_messages TO agentzaaheen_app;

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
    FOREACH t IN ARRAY ARRAY['email_messages', 'email_mailboxes', 'workspace_connectors', 'folder_index',
        'folder_unblocks', 'local_folders', 'left_laptop', 'board_messages', 'chat_turns', 'chat_conversations',
        'events', 'findings', 'actions', 'bookmarks', 'runs', 'run_starts', 'sealed_secrets',
        'revenue_subscriptions', 'revenue_payments', 'revenue_refunds', 'source_syncs', 'workspace_settings',
        'agent_mcp_tools', 'agents', 'workspace_sources', 'scout_runs', 'daily_summaries',
        'customer_name_prints', 'knowledge_pieces']
    LOOP
        EXECUTE format('DELETE FROM agentzaaheen.%I WHERE tenant_id = $1 AND project_id = $2', t)
            USING tenant, target;
    END LOOP;
END
$$;
"""
