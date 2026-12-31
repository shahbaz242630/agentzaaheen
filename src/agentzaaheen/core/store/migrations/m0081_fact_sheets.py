"""Migration 0081: a project's fact sheets (31 Dec 2026).

Code collects each project's facts once, and every agent of the night and the Board that checks them
read the same sheet. ``fact_sheets`` holds one per workspace per day, as checked JSON: made again during
the day, it replaces itself, until it is first **used** (``used_at``). From then on nobody can change
it, the app included (a trigger): whoever reads that day's sheet later sees what the first reader saw.

``checkpoint`` is what the next check of the code compares with; it is never shown to an agent. It is
null on a day the code could not be read, so the next good check starts from the last one that is there.

Sheets hold titles people wrote, so they are not kept for good: the app deletes old ones (90 days,
``core.store.fact_sheets``), but never the newest that has a checkpoint. A sheet is project-level, behind
the same wall as the rest; ``erase_workspace`` removes them all (copied from 0080, one more table).

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "fact_sheets"

SQL = r"""
CREATE TABLE agentzaaheen.fact_sheets (
    tenant_id  uuid NOT NULL,
    project_id uuid NOT NULL,
    day        date NOT NULL,
    made_at    timestamptz NOT NULL,
    used_at    timestamptz CHECK (used_at >= made_at),
    sheet      jsonb NOT NULL CHECK (jsonb_typeof(sheet) = 'object' AND octet_length(sheet::text) <= 400000),
    checkpoint jsonb CHECK (
        jsonb_typeof(checkpoint) = 'object' AND octet_length(checkpoint::text) <= 1200000
    ),
    PRIMARY KEY (tenant_id, project_id, day),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id)
);

CREATE TRIGGER fact_sheets_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.fact_sheets
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

CREATE FUNCTION agentzaaheen.fact_sheet_used_stays() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF OLD.used_at IS NOT NULL THEN
        RAISE EXCEPTION 'a fact sheet that was used never changes' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER fact_sheet_used_stays BEFORE UPDATE ON agentzaaheen.fact_sheets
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
GRANT UPDATE (made_at, used_at, sheet, checkpoint) ON agentzaaheen.fact_sheets TO agentzaaheen_app;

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
