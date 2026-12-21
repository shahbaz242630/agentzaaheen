"""Migration 0074: the Board accepts routine chain results by itself (ADR-051 slice 1, ADR-SEC-023).

The Board (Claude on the tenant's own key, the system actor ``system:board``) may now **accept** a chain
run's result when code says so; everything else still waits for a person. This adds:

- **The switch, per workspace** (``workspace_settings``):
  - ``board_on`` (default **off**): only a person switches it on, and only with a fresh passkey step-up
    (``board_step_up_at``, newer than the last one, ``board_changed_by`` a person); switching it off is
    always allowed, a system actor too (the Board pauses itself when its model changes);
  - ``board_daily_cap`` (default 25, 0 to 200): Board decisions a day at most; raising it needs a passkey
    like switching on, lowering it never does;
  - ``board_kinds_off``: kinds the owner took off the Board's list (only ``chain_result`` exists).
    Taking one off is free; putting one back needs a passkey;
  - ``board_model``: the model the Board decided with first since it was switched on. A decision by
    another model pauses the Board until the owner switches it on again (cleared on each switch-on);
  - ``board_changed_by``, ``board_changed_at``: who last changed the four above, and when.
  The trigger below holds all of that for any writer, the app's code included.
- **The chain's taint, stored** (``chain_reviews.untrusted``): whether any step of the run read outside
  text (``runs.trust = 'untrusted'``) or was handed answers from such a step, judged from every step's run
  when the result is reviewed. ``NULL`` on results reviewed before this migration (not known). Set when
  the row is added, never changed (the app has no UPDATE grant on it).
- **What a system actor may decide** (``chain_reviews_system_decides_ready``): a decision by a
  ``system:`` actor is only ever an **accept** of a result the reviewer called ``ready`` with no points.

No new table, so ``erase_workspace`` and the walls are unchanged.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "board_approvals"

SQL = r"""
ALTER TABLE agentzaaheen.workspace_settings
    ADD COLUMN board_on boolean NOT NULL DEFAULT false,
    ADD COLUMN board_daily_cap integer NOT NULL DEFAULT 25 CHECK (board_daily_cap BETWEEN 0 AND 200),
    ADD COLUMN board_kinds_off text[] NOT NULL DEFAULT '{}'
        CHECK (board_kinds_off <@ ARRAY['chain_result']::text[]),
    ADD COLUMN board_model text CHECK (board_model ~ '^[a-z0-9][a-z0-9.-]{0,63}$'),
    ADD COLUMN board_changed_by text CHECK (board_changed_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    ADD COLUMN board_changed_at timestamptz,
    ADD COLUMN board_step_up_at timestamptz,
    -- Switched on only by a person, with a passkey step-up behind it.
    ADD CONSTRAINT workspace_settings_board_by_person CHECK (
        NOT board_on OR (board_step_up_at IS NOT NULL AND board_changed_by LIKE 'user:%')
    );

-- Riskier (on, a higher cap, a kind put back) needs a fresh step-up by a person; safer needs nothing.
CREATE FUNCTION agentzaaheen.workspace_board_check() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    riskier boolean;
    before_on boolean := false;
    before_cap integer := 25;
    before_off text[] := '{}';
    before_step timestamptz := NULL;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        before_on := OLD.board_on;
        before_cap := OLD.board_daily_cap;
        before_off := OLD.board_kinds_off;
        before_step := OLD.board_step_up_at;
    END IF;
    riskier := (NEW.board_on AND NOT before_on)
        OR NEW.board_daily_cap > before_cap
        OR NOT (before_off <@ NEW.board_kinds_off);
    IF riskier AND (NEW.board_step_up_at IS NULL OR NEW.board_step_up_at IS NOT DISTINCT FROM before_step
            OR NEW.board_changed_by IS NULL OR NEW.board_changed_by NOT LIKE 'user:%') THEN
        RAISE EXCEPTION 'this Board change needs a fresh passkey step-up' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER workspace_board_change BEFORE INSERT OR UPDATE ON agentzaaheen.workspace_settings
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.workspace_board_check();
REVOKE ALL ON FUNCTION agentzaaheen.workspace_board_check() FROM PUBLIC;

ALTER TABLE agentzaaheen.chain_reviews
    ADD COLUMN untrusted boolean,
    -- A system actor (the Board) only ever accepts a result the reviewer called ready with no points.
    ADD CONSTRAINT chain_reviews_system_decides_ready CHECK (
        decided_by IS NULL OR decided_by LIKE 'user:%'
        OR (decision = 'accepted' AND verdict = 'ready' AND cardinality(points) = 0)
    );
-- The Board's daily cap counts its decisions of the day.
CREATE INDEX chain_reviews_decided ON agentzaaheen.chain_reviews (tenant_id, project_id, decided_at)
    WHERE decided_at IS NOT NULL;
"""
