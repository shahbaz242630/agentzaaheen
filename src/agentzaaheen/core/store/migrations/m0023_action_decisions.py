"""Migration 0023: the Chairman decides a proposal, and an approved one is sent once (ADR-SEC-011, F20 3b-2a).

Until now a proposal (``actions``) could only be written, never decided: the
app had no UPDATE on the table at all. Now it may change exactly four things
about a proposal: its status, who approved it and when, when it finished, and
its outcome. Never the tool, the arguments, the target or the leak check: what
the Chairman approves is exactly what was proposed.

Rules the database holds, whatever the app does:

- **A proposal is born proposed**: nobody can write one that is already
  approved, sent or decided.
- **The only moves** are proposed → approved, proposed → rejected,
  approved → sent and approved → failed. Rejected, sent and failed are final,
  so an approved action is **sent at most once**: a second "sent" has nowhere
  to come from. Who approved it and when never change after approval.
- Rejected, sent and failed carry the time they finished; sent and failed
  carry an outcome code (the call's verdict).
- ``tainted`` marks a proposal made by a run that had read outside text (an
  MCP answer, a web page): the page says so, and no rule may ever approve one
  by itself (ADR-SEC-011).

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "action_decisions"

SQL = r"""
ALTER TABLE agentzaaheen.actions
    ADD COLUMN tainted     boolean NOT NULL DEFAULT false,
    ADD COLUMN finished_at timestamptz,
    ADD COLUMN outcome     text CHECK (outcome ~ '^[a-z_]{1,32}\.[a-z_]{1,32}$'),
    ADD CONSTRAINT actions_finished_when_final
        CHECK ((status IN ('rejected', 'sent', 'failed')) = (finished_at IS NOT NULL)),
    ADD CONSTRAINT actions_outcome_when_done
        CHECK ((status IN ('sent', 'failed')) = (outcome IS NOT NULL));

CREATE FUNCTION agentzaaheen.action_born_proposed() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NEW.status <> 'proposed' THEN
        RAISE EXCEPTION 'a proposal is written as proposed; only a decision moves it'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER action_born_proposed BEFORE INSERT ON agentzaaheen.actions
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.action_born_proposed();

CREATE FUNCTION agentzaaheen.action_decision_check() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NOT ((OLD.status = 'proposed' AND NEW.status IN ('approved', 'rejected'))
            OR (OLD.status = 'approved' AND NEW.status IN ('sent', 'failed'))) THEN
        RAISE EXCEPTION 'a proposal moves only proposed -> approved/rejected -> sent/failed, once'
            USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.status = 'approved'
        AND (NEW.approved_by IS DISTINCT FROM OLD.approved_by OR NEW.approved_at IS DISTINCT FROM OLD.approved_at)
    THEN
        RAISE EXCEPTION 'who approved a proposal and when never change' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER action_decision BEFORE UPDATE ON agentzaaheen.actions
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.action_decision_check();

CREATE INDEX actions_by_status ON agentzaaheen.actions (tenant_id, project_id, status, created_at DESC);

REVOKE ALL ON FUNCTION agentzaaheen.action_born_proposed() FROM PUBLIC;
REVOKE ALL ON FUNCTION agentzaaheen.action_decision_check() FROM PUBLIC;
GRANT UPDATE (status, approved_by, approved_at, finished_at, outcome) ON agentzaaheen.actions TO agentzaaheen_app;
"""
