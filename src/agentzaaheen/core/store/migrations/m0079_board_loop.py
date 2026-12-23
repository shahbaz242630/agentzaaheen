"""Migration 0079: a single agent's scheduled result goes through the Board (23 Dec 2026, ADR-051).

An agent that woke on its own schedule (0077) finishes a task: its result is now reviewed as a chain run's
is. The Board says well done, or sends it back with what to fix (twice at most), or, when it still needs
changes, writes its own version once. This adds:

- **A scheduled task's result in ``chain_reviews``**: ``agent_id`` instead of ``chain_id`` (exactly one of
  the two), with the first task's id as its ``chain_run``. The database takes one only for a task the
  agent's own schedule gave (``asked_by``), and only that agent's tasks. Rounds, "decided once", the walls
  and the grants are those of a chain's result.
- **The agent's fixes** (``agent_tasks.again_of``, ``again_round`` 2 or 3): the first task and which round
  this one works for. One task per round (unique), so two fixes at most whatever the code does, and only
  after the Board sent the round before back (trigger). Never changed (no grant).
- **The Board's own version** (``board_fixes``): at most one per result, claimed *before* the paid call, so a
  crash never repeats it, and finished once. ``refused`` says why it may not be final without a person.
  ``read_outside`` (whether any round read outside text) is kept as it was judged and never changed.
- **What a system actor may decide, widened by one case** (``chain_reviews_board_fixes`` and the trigger):
  ``fixed`` (the Board's version is the final result), only by ``system:board``, only on a single agent's
  third round that still ``needs_changes`` with points, and only while a finished version that nothing
  refused is kept beside it. One made from outside text needs the review marked ``untrusted``, so the taint
  stays on the final result (ADR-051, web taint: deciding is a label, and nothing is published). Accepting, sending back and "never sets aside" stay as they were.
- **A kind of work for the Board's list** (``board_kinds_off``): ``agent_result``. Where the Board is on
  already, the owner's passkey signed for chain results only, so the new kind starts taken off there.

``erase_workspace`` is unchanged on purpose: ``board_fixes`` goes with its review (``ON DELETE CASCADE``),
which that function deletes already. (Migration 0078 redefines the function, with ``project_setups``.)

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "board_loop"

SQL = r"""
-- Checking new foreign keys, and the one UPDATE below, read behind walls that refuse without a tenant: the
-- owner steps past them for this transaction only (as in 0064), then puts them back.
ALTER TABLE agentzaaheen.agent_tasks NO FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.agents NO FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.chain_reviews NO FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.workspace_settings NO FORCE ROW LEVEL SECURITY;

ALTER TABLE agentzaaheen.agent_tasks
    ADD COLUMN again_of uuid,
    ADD COLUMN again_round smallint CHECK (again_round BETWEEN 2 AND 3),
    ADD CONSTRAINT agent_tasks_again_together CHECK (
        (again_of IS NULL) = (again_round IS NULL) AND (again_of IS NULL OR chain_id IS NULL)
    ),
    ADD CONSTRAINT agent_tasks_again_of FOREIGN KEY (tenant_id, project_id, again_of)
        REFERENCES agentzaaheen.agent_tasks (tenant_id, project_id, task_id),
    ADD CONSTRAINT agent_tasks_one_per_fix UNIQUE (tenant_id, project_id, again_of, again_round);

-- A task is done again only by the same agent, for the Board, after it sent the round before back.
CREATE FUNCTION agentzaaheen.agent_task_done_again() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NEW.again_of IS NOT NULL AND (NEW.asked_by <> 'system:board' OR NOT EXISTS (
        SELECT 1 FROM agentzaaheen.chain_reviews r
        WHERE r.tenant_id = NEW.tenant_id AND r.project_id = NEW.project_id AND r.agent_id = NEW.agent_id
            AND r.chain_run = NEW.again_of AND r.round = NEW.again_round - 1 AND r.decision = 'sent_back'
    )) THEN
        RAISE EXCEPTION 'a task is done again only after the Board sent its result back'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER agent_task_done_again BEFORE INSERT ON agentzaaheen.agent_tasks
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.agent_task_done_again();

ALTER TABLE agentzaaheen.chain_reviews
    ALTER COLUMN chain_id DROP NOT NULL,
    ADD COLUMN agent_id uuid,
    ADD CONSTRAINT chain_reviews_of_a_chain_or_an_agent CHECK ((chain_id IS NULL) <> (agent_id IS NULL)),
    ADD CONSTRAINT chain_reviews_agent FOREIGN KEY (tenant_id, project_id, agent_id)
        REFERENCES agentzaaheen.agents (tenant_id, project_id, agent_id),
    DROP CONSTRAINT chain_reviews_decision_check,
    ADD CONSTRAINT chain_reviews_decision_check
        CHECK (decision IN ('accepted', 'set_aside', 'sent_back', 'fixed')),
    -- A system actor accepts a ready result with no points, sends one back, or finishes one itself.
    DROP CONSTRAINT chain_reviews_system_decides_ready,
    ADD CONSTRAINT chain_reviews_system_decides_ready CHECK (
        decided_by IS NULL OR decided_by LIKE 'user:%' OR decision IN ('sent_back', 'fixed')
        OR (decision = 'accepted' AND verdict = 'ready' AND cardinality(points) = 0)
    ),
    -- Only the Board finishes one itself, only a single agent's, and only after both fixes.
    ADD CONSTRAINT chain_reviews_board_fixes CHECK (
        decision IS DISTINCT FROM 'fixed'
        OR (decided_by = 'system:board' AND agent_id IS NOT NULL
            AND verdict IS NOT DISTINCT FROM 'needs_changes' AND cardinality(points) > 0 AND round = 3)
    );

CREATE TABLE agentzaaheen.board_fixes (
    tenant_id    uuid NOT NULL,
    project_id   uuid NOT NULL,
    review_id    uuid NOT NULL,
    started_at   timestamptz NOT NULL,
    finished_at  timestamptz,
    title        text CHECK (char_length(title) BETWEEN 1 AND 120),
    body         text CHECK (char_length(body) BETWEEN 1 AND 20000),
    refused      text CHECK (refused ~ '^board\.[a-z_]{1,40}$'),
    read_outside boolean NOT NULL,
    model        text CHECK (model ~ '^[a-z0-9][a-z0-9.-]{0,63}$'),
    cost_micro   bigint NOT NULL DEFAULT 0 CHECK (cost_micro >= 0),
    PRIMARY KEY (tenant_id, project_id, review_id),  -- once per result, ever
    CONSTRAINT board_fixes_words_together CHECK ((title IS NULL) = (body IS NULL)),
    CONSTRAINT board_fixes_finished CHECK (
        finished_at IS NOT NULL OR (title IS NULL AND refused IS NULL AND model IS NULL AND cost_micro = 0)
    ),
    -- One with no words always says why a person decides.
    CONSTRAINT board_fixes_says_why CHECK (
        finished_at IS NULL OR refused IS NOT NULL OR title IS NOT NULL
    ),
    FOREIGN KEY (tenant_id, project_id) REFERENCES agentzaaheen.workspaces (tenant_id, workspace_id),
    FOREIGN KEY (tenant_id, project_id, review_id)
        REFERENCES agentzaaheen.chain_reviews (tenant_id, project_id, review_id) ON DELETE CASCADE
);

-- Started only for an undecided third round that still needs changes; finished once.
CREATE FUNCTION agentzaaheen.board_fix_checked() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF OLD.finished_at IS NOT NULL THEN
            RAISE EXCEPTION 'the Board writes its own version once' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.finished_at IS NOT NULL OR NOT EXISTS (
        SELECT 1 FROM agentzaaheen.chain_reviews r
        WHERE r.tenant_id = NEW.tenant_id AND r.project_id = NEW.project_id AND r.review_id = NEW.review_id
            AND r.agent_id IS NOT NULL AND r.round = 3 AND r.verdict = 'needs_changes' AND r.decision IS NULL
    ) THEN
        RAISE EXCEPTION 'the Board writes its own version only after both fixes'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER board_fix_checked BEFORE INSERT OR UPDATE ON agentzaaheen.board_fixes
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.board_fix_checked();
CREATE TRIGGER board_fixes_workspace_open BEFORE INSERT OR UPDATE ON agentzaaheen.board_fixes
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_is_open();

ALTER TABLE agentzaaheen.board_fixes ENABLE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.board_fixes FORCE ROW LEVEL SECURITY;
CREATE POLICY workspace_wall ON agentzaaheen.board_fixes
    USING (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()))
    WITH CHECK (tenant_id = (SELECT agentzaaheen.current_tenant())
        AND project_id = (SELECT agentzaaheen.current_workspace()));
REVOKE ALL ON agentzaaheen.board_fixes FROM PUBLIC;
-- Started and read; finished once (the trigger); never deleted by the app.
GRANT SELECT, INSERT ON agentzaaheen.board_fixes TO agentzaaheen_app;
GRANT UPDATE (finished_at, title, body, refused, model, cost_micro) ON agentzaaheen.board_fixes TO agentzaaheen_app;

-- 0075's checks, for a chain's or an agent's result, and: whose a single agent's result may be, and when the
-- Board's own version may be the final one.
CREATE OR REPLACE FUNCTION agentzaaheen.chain_review_checked() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM unnest(NEW.points) AS p WHERE char_length(p) NOT BETWEEN 1 AND 200) THEN
        RAISE EXCEPTION 'a review point is 1 to 200 characters' USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'UPDATE' AND OLD.decision IS NOT NULL THEN
        RAISE EXCEPTION 'a chain result is decided once' USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'INSERT' AND NEW.round > 1 AND NOT EXISTS (
        SELECT 1 FROM agentzaaheen.chain_reviews r
        WHERE r.tenant_id = NEW.tenant_id AND r.project_id = NEW.project_id
            AND r.chain_id IS NOT DISTINCT FROM NEW.chain_id AND r.agent_id IS NOT DISTINCT FROM NEW.agent_id
            AND r.chain_run = NEW.chain_run AND r.round = NEW.round - 1 AND r.decision = 'sent_back'
    ) THEN
        RAISE EXCEPTION 'a later round follows a result the Board sent back' USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'INSERT' AND NEW.agent_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM agentzaaheen.agent_tasks f
        JOIN agentzaaheen.agent_tasks l
            ON l.tenant_id = f.tenant_id AND l.project_id = f.project_id AND l.task_id = NEW.last_task
                AND l.agent_id = f.agent_id AND (l.task_id = f.task_id OR l.again_of = f.task_id)
        WHERE f.tenant_id = NEW.tenant_id AND f.project_id = NEW.project_id AND f.task_id = NEW.chain_run
            AND f.agent_id = NEW.agent_id AND f.asked_by = 'system:agent-schedule-' || NEW.agent_id::text
    ) THEN
        RAISE EXCEPTION 'an agent''s result is of a task its own schedule gave' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.decision = 'fixed' AND NOT EXISTS (
        SELECT 1 FROM agentzaaheen.board_fixes b
        WHERE b.tenant_id = NEW.tenant_id AND b.project_id = NEW.project_id AND b.review_id = NEW.review_id
            AND b.finished_at IS NOT NULL AND b.refused IS NULL AND b.title IS NOT NULL
            AND (NOT b.read_outside OR NEW.untrusted IS TRUE)  -- the taint stays on the result
    ) THEN
        RAISE EXCEPTION 'the Board''s own version is final only when nothing refused it, its taint kept'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;

ALTER TABLE agentzaaheen.workspace_settings
    DROP CONSTRAINT workspace_settings_board_kinds_off_check,
    ADD CONSTRAINT workspace_settings_board_kinds_off_check
        CHECK (board_kinds_off <@ ARRAY['chain_result', 'agent_result']::text[]);
-- An archived workspace refuses changes (its trigger); this one takes power away, so it is made there too.
ALTER TABLE agentzaaheen.workspace_settings DISABLE TRIGGER USER;
UPDATE agentzaaheen.workspace_settings SET board_kinds_off = array_append(board_kinds_off, 'agent_result')
    WHERE board_on;
ALTER TABLE agentzaaheen.workspace_settings ENABLE TRIGGER USER;

ALTER TABLE agentzaaheen.agent_tasks FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.agents FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.chain_reviews FORCE ROW LEVEL SECURITY;
ALTER TABLE agentzaaheen.workspace_settings FORCE ROW LEVEL SECURITY;
"""
