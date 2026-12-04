"""Migration 0031: folders on the laptop, their word index, unblocked files, what left (ADR-040, ADR-SEC-012, F18 1b).

A workspace can be connected to folders on the Chairman's laptop. Only the
Folder Bridge (``core/bridge``) touches the files; these tables keep what the
laptop needs to remember, **in the laptop's database only** (the server never
picks a folder, so its tables stay empty):

- ``local_folders``: each picked folder, its setting and its last status. The
  setting is ``off`` or ``local_only``: *Our server* and *Cloud* are refused by
  the database until their slices are built.
- ``folder_index``: the words of each readable file (a ``tsvector``), so the
  Chairman can search on the page; matches are read again through the bridge.
- ``folder_unblocks``: single files the Chairman unblocked with Windows Hello.
- ``left_laptop``: everything about a folder that left the laptop (append-only;
  in Local only nothing does yet, so the page says so).

Every table is walled per workspace, and deleting a workspace for good empties them.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "local_folders"

SQL = r"""
CREATE TABLE agentzaaheen.local_folders (
    id          uuid PRIMARY KEY,
    tenant_id   uuid NOT NULL,
    project_id  uuid NOT NULL,
    short_id    text NOT NULL CHECK (short_id ~ '^[0-9a-f]{8}$'),
    path        text NOT NULL CHECK (char_length(path) BETWEEN 1 AND 260),
    -- Our server and Cloud come with their own slices (ADR-040); until then the database refuses them.
    setting     text NOT NULL CHECK (setting IN ('off', 'local_only')),
    added_at    timestamptz NOT NULL,
    changed_at  timestamptz NOT NULL,
    signed_at   timestamptz NOT NULL,  -- the Windows Hello signature that allowed the newest change
    status      jsonb,                 -- counts only (core.bridge FolderStatus), from the newest index pass
    indexed_at  timestamptz,
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id),
    UNIQUE (tenant_id, project_id, path),
    UNIQUE (tenant_id, project_id, short_id),
    UNIQUE (tenant_id, project_id, id)  -- so a word or an unblocked file can only name its own workspace's folder
);

CREATE TABLE agentzaaheen.folder_index (
    tenant_id   uuid NOT NULL,
    project_id  uuid NOT NULL,
    folder_id   uuid NOT NULL,
    name        text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 260),
    FOREIGN KEY (tenant_id, project_id, folder_id)
        REFERENCES agentzaaheen.local_folders (tenant_id, project_id, id) ON DELETE CASCADE,
    words       tsvector NOT NULL,
    size        integer NOT NULL CHECK (size >= 0),
    indexed_at  timestamptz NOT NULL,
    PRIMARY KEY (folder_id, name)
);
CREATE INDEX folder_index_words ON agentzaaheen.folder_index USING gin (words);

CREATE TABLE agentzaaheen.folder_unblocks (
    tenant_id   uuid NOT NULL,
    project_id  uuid NOT NULL,
    folder_id   uuid NOT NULL,
    name        text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 260),
    FOREIGN KEY (tenant_id, project_id, folder_id)
        REFERENCES agentzaaheen.local_folders (tenant_id, project_id, id) ON DELETE CASCADE,
    signed_at   timestamptz NOT NULL,
    PRIMARY KEY (folder_id, name)
);

CREATE TABLE agentzaaheen.left_laptop (
    id          uuid PRIMARY KEY,
    seq         bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    tenant_id   uuid NOT NULL,
    project_id  uuid NOT NULL,
    folder_short_id text NOT NULL CHECK (folder_short_id ~ '^[0-9a-f]{8}$'),
    kind        text NOT NULL CHECK (kind IN ('folder_status', 'summary')),
    destination text NOT NULL CHECK (destination IN ('our_server', 'cloud')),
    why         text NOT NULL CHECK (why ~ '^[a-z0-9_]+(\.[a-z0-9_]+)*$'),
    approved_by text NOT NULL CHECK (approved_by ~ '^(user:chairman|system:[a-z-]+)$'),
    scan        text NOT NULL CHECK (scan IN ('clean', 'blocked')),
    at          timestamptz NOT NULL,
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id)
);
"""

SQL += r"""
CREATE TRIGGER local_folders_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.local_folders
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();
ALTER TABLE agentzaaheen.local_folders ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.local_folders FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.local_folders
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));
REVOKE ALL ON agentzaaheen.local_folders FROM PUBLIC;

CREATE TRIGGER folder_index_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.folder_index
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();
ALTER TABLE agentzaaheen.folder_index ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.folder_index FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.folder_index
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));
REVOKE ALL ON agentzaaheen.folder_index FROM PUBLIC;

CREATE TRIGGER folder_unblocks_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.folder_unblocks
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();
ALTER TABLE agentzaaheen.folder_unblocks ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.folder_unblocks FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.folder_unblocks
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));
REVOKE ALL ON agentzaaheen.folder_unblocks FROM PUBLIC;

CREATE TRIGGER left_laptop_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.left_laptop
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();
ALTER TABLE agentzaaheen.left_laptop ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.left_laptop FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.left_laptop
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));
REVOKE ALL ON agentzaaheen.left_laptop FROM PUBLIC;
"""
SQL += r"""
GRANT SELECT, INSERT, DELETE ON agentzaaheen.local_folders TO agentzaaheen_app;
GRANT UPDATE (setting, changed_at, signed_at, status, indexed_at) ON agentzaaheen.local_folders TO agentzaaheen_app;
GRANT SELECT, INSERT, DELETE ON agentzaaheen.folder_index TO agentzaaheen_app;
GRANT SELECT, INSERT, DELETE ON agentzaaheen.folder_unblocks TO agentzaaheen_app;
GRANT SELECT, INSERT ON agentzaaheen.left_laptop TO agentzaaheen_app;  -- append-only: never changed or removed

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
    FOREACH t IN ARRAY ARRAY['folder_index', 'folder_unblocks', 'local_folders', 'left_laptop',
        'board_messages', 'chat_turns', 'chat_conversations', 'events', 'findings',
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
"""
