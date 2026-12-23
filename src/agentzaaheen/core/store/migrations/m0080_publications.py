"""Migration 0080: publishing an accepted result as a GitHub pull request (ADR-SEC-024, F23).

Two tables, both behind the workspace wall:

- **The publisher** (``publishers``): at most one per workspace. The one repository it may open pull requests in,
  the folder the owner approved, who connected it and when, its status (``live`` or ``disconnected``), and what
  GitHub last said about the repository (public or not, its default branch, what guards that branch). Its key is
  not here: it is sealed in ``sealed_secrets`` (connector ``github-publish``), never the read-only GitHub
  connector's. Never deleted by the app.
- **Each publication** (``publications``): one row per approval, at most one **live** per result (a unique index:
  only a failed one lets the result be tried again). It keeps what was approved (repository, public or not, base
  branch, our own branch, path, the SHA-256 of the exact file) and never the text. The database holds the moves:
  born ``approved``, and only for a result that is final (accepted, or finished by the Board);
  ``approved -> sending``; ``sending -> opened | failed | maybe``; ``maybe -> opened | failed`` (settled by looking
  at GitHub, or ``failed`` when a person closed it); nothing else, so nothing is ever sent twice. Our branch's name comes from the row's own id.

``erase_workspace`` learns both tables (copied from 0078, unchanged otherwise): ``publications`` before
``chain_reviews``, which it points at.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "publications"

SQL = r"""
CREATE TABLE agentzaaheen.publishers (
    tenant_id    uuid NOT NULL,
    project_id   uuid NOT NULL,
    repo         text NOT NULL CHECK (repo ~ '^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}$'),
    folder       text NOT NULL CHECK (
        char_length(folder) <= 100 AND folder ~ '^[A-Za-z0-9_][A-Za-z0-9._-]*(/[A-Za-z0-9_][A-Za-z0-9._-]*){0,5}$'
        AND position('..' IN folder) = 0
    ),
    status       text NOT NULL CHECK (status IN ('live', 'disconnected')),
    base         text NOT NULL CHECK (base ~ '^[A-Za-z0-9_][A-Za-z0-9._/-]{0,199}$'),
    public       boolean NOT NULL,
    protection   text NOT NULL CHECK (protection IN ('pull_request', 'some_rules', 'none', 'unknown')),
    checked_at   timestamptz NOT NULL,
    connected_by text NOT NULL CHECK (connected_by ~ '^user:[A-Za-z0-9_.-]{1,64}$'),
    connected_at timestamptz NOT NULL,
    changed_by   text NOT NULL CHECK (changed_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    changed_at   timestamptz NOT NULL,
    step_up_at   timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, project_id),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id)
);

CREATE TABLE agentzaaheen.publications (
    tenant_id      uuid NOT NULL,
    project_id     uuid NOT NULL,
    publication_id uuid NOT NULL,
    review_id      uuid NOT NULL,
    repo           text NOT NULL CHECK (repo ~ '^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}$'),
    public         boolean NOT NULL,
    base           text NOT NULL CHECK (base ~ '^[A-Za-z0-9_][A-Za-z0-9._/-]{0,199}$'),
    branch         text NOT NULL,
    path           text NOT NULL CHECK (
        char_length(path) <= 200 AND path ~ '^[A-Za-z0-9_][A-Za-z0-9._-]*(/[A-Za-z0-9_][A-Za-z0-9._-]*){1,6}$'
        AND path LIKE '%.md' AND position('..' IN path) = 0
    ),
    file_hash      text NOT NULL CHECK (file_hash ~ '^[0-9a-f]{64}$'),
    untrusted      boolean NOT NULL,
    approved_by    uuid NOT NULL,
    approved_at    timestamptz NOT NULL,
    state          text NOT NULL CHECK (state IN ('approved', 'sending', 'opened', 'failed', 'maybe')),
    sending_at     timestamptz,
    finished_at    timestamptz,
    looked_at      timestamptz,  -- when GitHub was last asked about one that is not clear
    code           text CHECK (code ~ '^publish\.[a-z_]{1,40}$'),
    pull_number    integer CHECK (pull_number > 0),
    PRIMARY KEY (tenant_id, project_id, publication_id),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id),
    FOREIGN KEY (tenant_id, project_id, review_id)
        REFERENCES agentzaaheen.chain_reviews (tenant_id, project_id, review_id),
    CONSTRAINT publications_own_branch CHECK (branch = 'agentzaaheen/publish-' || publication_id::text),
    CONSTRAINT publications_never_onto_its_own CHECK (base <> branch),
    CONSTRAINT publications_sending_when CHECK ((state = 'approved') = (sending_at IS NULL)),
    CONSTRAINT publications_finished_when CHECK ((state IN ('opened', 'failed')) = (finished_at IS NOT NULL)),
    CONSTRAINT publications_code_when CHECK ((state IN ('opened', 'failed', 'maybe')) = (code IS NOT NULL)),
    CONSTRAINT publications_pull_when CHECK ((state = 'opened') = (pull_number IS NOT NULL))
);
-- One result has at most one live publication: only a failed one lets it be tried again.
CREATE UNIQUE INDEX publications_one_live ON agentzaaheen.publications (tenant_id, project_id, review_id)
    WHERE state <> 'failed';
-- The daily cap counts by workspace.
CREATE INDEX publications_by_day ON agentzaaheen.publications (tenant_id, project_id, approved_at);

CREATE FUNCTION agentzaaheen.publication_born_approved() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NEW.state <> 'approved' THEN
        RAISE EXCEPTION 'a publication is written as approved; only its own steps move it'
            USING ERRCODE = 'check_violation';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM agentzaaheen.chain_reviews r
        WHERE r.tenant_id = NEW.tenant_id AND r.project_id = NEW.project_id AND r.review_id = NEW.review_id
            AND r.decision IN ('accepted', 'fixed')
    ) THEN
        RAISE EXCEPTION 'only an accepted result is published' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER publication_born_approved BEFORE INSERT ON agentzaaheen.publications
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.publication_born_approved();

CREATE FUNCTION agentzaaheen.publication_moves() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    -- Writing down a look changes nothing else, and only while it is not clear how it ended.
    IF NEW.state = OLD.state AND OLD.state IN ('sending', 'maybe')
        AND to_jsonb(NEW) - 'looked_at' = to_jsonb(OLD) - 'looked_at' THEN
        RETURN NEW;
    END IF;
    IF NOT ((OLD.state = 'approved' AND NEW.state = 'sending')
            OR (OLD.state = 'sending' AND NEW.state IN ('opened', 'failed', 'maybe'))
            OR (OLD.state = 'maybe' AND NEW.state IN ('opened', 'failed'))) THEN
        RAISE EXCEPTION 'a publication moves only approved -> sending -> opened/failed/maybe -> opened/failed'
            USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.sending_at IS NOT NULL AND NEW.sending_at IS DISTINCT FROM OLD.sending_at THEN
        RAISE EXCEPTION 'when a publication left never changes' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER publication_moves BEFORE UPDATE ON agentzaaheen.publications
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.publication_moves();

CREATE TRIGGER publishers_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.publishers
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();
CREATE TRIGGER publications_workspace_open BEFORE INSERT ON agentzaaheen.publications
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

ALTER TABLE agentzaaheen.publishers ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.publishers FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.publishers
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));
ALTER TABLE agentzaaheen.publications ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.publications FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.publications
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));

REVOKE ALL ON agentzaaheen.publishers, agentzaaheen.publications FROM PUBLIC;
REVOKE ALL ON FUNCTION agentzaaheen.publication_born_approved() FROM PUBLIC;
REVOKE ALL ON FUNCTION agentzaaheen.publication_moves() FROM PUBLIC;
-- A publisher is connected (again), changed and disconnected; never deleted by the app.
GRANT SELECT, INSERT ON agentzaaheen.publishers TO agentzaaheen_app;
GRANT UPDATE (repo, folder, status, base, public, protection, checked_at, connected_by, connected_at,
    changed_by, changed_at, step_up_at) ON agentzaaheen.publishers TO agentzaaheen_app;
-- A publication is added once, then only its state moves; never deleted by the app.
GRANT SELECT, INSERT ON agentzaaheen.publications TO agentzaaheen_app;
GRANT UPDATE (state, sending_at, finished_at, looked_at, code, pull_number) ON agentzaaheen.publications TO agentzaaheen_app;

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
    FOREACH t IN ARRAY ARRAY['publications', 'publishers', 'project_setups',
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
