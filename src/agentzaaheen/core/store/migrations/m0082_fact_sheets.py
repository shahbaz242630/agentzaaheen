"""Migration 0082: a project's fact sheets (31 Dec 2026).

Code collects each project's facts, and every agent of a night and the Board that checks them read the
same sheet. ``fact_sheets`` holds a workspace's sheets as checked JSON, each under its own id. At most one
is **unused**: it is replaced each time a newer one is made. Once a sheet is handed out (``used_at``) the
app can neither change it nor delete it for 90 days: a trigger refuses, whoever asks. Only one thing may
still be written on it, once: that a night's agents were given it too (``night_at``). One exception keeps
the table small: of the sheets that only agents a person asked were given, those older than a day may go
when three newer ones of the same sheet's day are there. Deleting the whole
workspace for good (``erase_workspace``) removes them all, used or not.

``base`` is what the sheet's changes count from and ``checkpoint`` how far they go; neither is ever shown
to an agent. The next sheet counts from the checkpoint of the newest sheet a night's agents were given, so
a day on which none worked is in its range (while none is scheduled at all, from the last sheet of the day
before). Sheets hold titles people wrote, so they are not kept for good: the app deletes those older than
90 days (``core.store.fact_sheets``), in archived workspaces too; in one that is open never the newest of
a night.

A sheet is project-level, behind the same wall as the rest; ``erase_workspace`` is copied from 0080, with
one more table.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "fact_sheets"

SQL = r"""
CREATE TABLE agentzaaheen.fact_sheets (
    tenant_id  uuid NOT NULL,
    project_id uuid NOT NULL,
    sheet_id   uuid NOT NULL,
    day        date NOT NULL,
    made_at    timestamptz NOT NULL,
    used_at    timestamptz CHECK (used_at >= made_at),
    night_at   timestamptz CHECK (night_at >= used_at),
    sheet      jsonb NOT NULL CHECK (jsonb_typeof(sheet) = 'object' AND octet_length(sheet::text) <= 400000),
    base       jsonb CHECK (jsonb_typeof(base) = 'object' AND octet_length(base::text) <= 1200000),
    checkpoint jsonb CHECK (
        jsonb_typeof(checkpoint) = 'object' AND octet_length(checkpoint::text) <= 1200000
    ),
    PRIMARY KEY (tenant_id, project_id, sheet_id),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id),
    CONSTRAINT fact_sheets_night_is_used CHECK (night_at IS NULL OR used_at IS NOT NULL)
);
-- A workspace has at most one sheet nobody was given yet: a newer one replaces it.
CREATE UNIQUE INDEX fact_sheets_one_unused ON agentzaaheen.fact_sheets (tenant_id, project_id)
    WHERE used_at IS NULL;
CREATE INDEX fact_sheets_newest ON agentzaaheen.fact_sheets (tenant_id, project_id, made_at DESC);

CREATE TRIGGER fact_sheets_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.fact_sheets
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

CREATE FUNCTION agentzaaheen.fact_sheet_used_stays() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF OLD.used_at IS NULL OR (OLD.night_at IS NULL AND NEW.night_at IS NOT NULL
            AND to_jsonb(NEW) - 'night_at' = to_jsonb(OLD) - 'night_at') THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION 'a fact sheet that was used never changes' USING ERRCODE = 'check_violation';
    END IF;
    -- Kept 90 days from its use, unless it was only given to agents a person asked, is older than a day
    -- and has three newer ones like it of the same day; or its workspace is being deleted for good
    -- (erase_workspace marks the workspace as deleted before it removes the rows).
    IF OLD.night_at IS NULL AND OLD.used_at < now() - interval '1 day' AND 3 <= (
        SELECT count(*) FROM agentzaaheen.fact_sheets s
        WHERE s.tenant_id = OLD.tenant_id AND s.project_id = OLD.project_id AND s.day = OLD.day
            AND s.night_at IS NULL AND s.used_at IS NOT NULL
            AND (s.made_at, s.sheet_id) > (OLD.made_at, OLD.sheet_id)
    ) THEN
        RETURN OLD;
    END IF;
    IF OLD.used_at > now() - interval '90 days' AND NOT EXISTS (
        SELECT 1 FROM agentzaaheen.workspaces w
        WHERE w.tenant_id = OLD.tenant_id AND w.workspace_id = OLD.project_id AND w.state = 'deleted'
    ) THEN
        RAISE EXCEPTION 'a fact sheet that was used is kept for 90 days' USING ERRCODE = 'check_violation';
    END IF;
    RETURN OLD;
END
$$;
CREATE TRIGGER fact_sheet_used_stays BEFORE UPDATE OR DELETE ON agentzaaheen.fact_sheets
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.fact_sheet_used_stays();

ALTER TABLE agentzaaheen.fact_sheets ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.fact_sheets FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.fact_sheets
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.fact_sheets FROM PUBLIC;
REVOKE ALL ON FUNCTION agentzaaheen.fact_sheet_used_stays() FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON agentzaaheen.fact_sheets TO agentzaaheen_app;
GRANT UPDATE (sheet_id, day, made_at, used_at, night_at, sheet, base, checkpoint)
    ON agentzaaheen.fact_sheets TO agentzaaheen_app;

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
    FOREACH t IN ARRAY ARRAY['fact_sheets', 'publications', 'publishers', 'project_setups',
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
