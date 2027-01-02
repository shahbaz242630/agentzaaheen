"""Migration 0084: a review point is kept up to 500 characters (2 Jan 2027).

The reviewer is asked for points of at most 200 characters, and now and then writes a longer one. Cut at 200,
it lost the end of its instruction, and the agent failed on a point it never read whole. The prompts still ask
for 200; the app keeps up to 500 (``chain_reviews.KEPT_POINT``).

Only ``chain_review_checked`` changes: 0079's function, copied, with 500 in place of 200. No row changes.

Going back: code from before this one refuses to start on this database (``check_schema``), so fix forward.
Putting 200 back in the function would also stop the decision on a kept result with a longer point, for the
function checks a row again when it is decided.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "longer_points"

SQL = r"""
CREATE OR REPLACE FUNCTION agentzaaheen.chain_review_checked() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM unnest(NEW.points) AS p WHERE char_length(p) NOT BETWEEN 1 AND 500) THEN
        RAISE EXCEPTION 'a review point is 1 to 500 characters' USING ERRCODE = 'check_violation';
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
"""
