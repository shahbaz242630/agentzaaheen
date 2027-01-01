"""Migration 0083: a task keeps which fact sheet its agent was given (1 Jan 2027).

The Board judges a result against exactly the facts its agent had, also in later rounds and after a restart,
so the task itself names the sheet (``agent_tasks.sheet_id``, one of ``fact_sheets``, 0082).
``sheet_public`` says whether the agent was given only the public-safe part (it kept its web tools): the
Board is then given no more, for its words go back to that agent.

Both are written together, once, while the task runs, and only for a sheet of the same workspace that was
handed out (trigger). No foreign key: sheets go after 90 days and tasks stay, so an old task may name a sheet
that is gone; whoever asks for it is then told that there is none.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "task_sheets"

SQL = r"""
ALTER TABLE agentzaaheen.agent_tasks
    ADD COLUMN sheet_id uuid,
    ADD COLUMN sheet_public boolean,
    ADD CONSTRAINT agent_tasks_sheet_together CHECK (
        (sheet_id IS NULL) = (sheet_public IS NULL) AND (sheet_id IS NULL OR started_at IS NOT NULL)
    );

CREATE FUNCTION agentzaaheen.agent_task_sheet_once() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NEW.sheet_id IS NOT DISTINCT FROM OLD.sheet_id AND NEW.sheet_public IS NOT DISTINCT FROM OLD.sheet_public
    THEN
        RETURN NEW;
    END IF;
    IF OLD.sheet_id IS NOT NULL OR OLD.state <> 'running' OR NOT EXISTS (
        SELECT 1 FROM agentzaaheen.fact_sheets s
        WHERE s.tenant_id = NEW.tenant_id AND s.project_id = NEW.project_id AND s.sheet_id = NEW.sheet_id
            AND s.used_at IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'a running task is given one sheet of its workspace, once'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER agent_task_sheet_once BEFORE UPDATE ON agentzaaheen.agent_tasks
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.agent_task_sheet_once();

REVOKE ALL ON FUNCTION agentzaaheen.agent_task_sheet_once() FROM PUBLIC;
GRANT UPDATE (sheet_id, sheet_public) ON agentzaaheen.agent_tasks TO agentzaaheen_app;
"""
