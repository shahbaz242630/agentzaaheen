"""Migration 0075: the Board sends a chain result back for fixes, up to 2 rounds (ADR-051 slice 2, ADR-SEC-023).

When the reviewer says ``needs_changes``, code may now queue the chain's **last** step once more with the
reviewer's points, twice at most; then a person decides. This adds:

- **Rounds** (``chain_reviews.round``, 1 to 3): one review per run **and round** (it was one per run). Round 1
  is the chain's own result (every row kept before now); rounds 2 and 3 are the results made after the Board
  sent the one before back. A later round exists only after the round before it was sent back (trigger).
- **A third decision, ``sent_back``**: only ``system:board`` makes it, only on a ``needs_changes`` review
  with points, only in rounds 1 and 2. It is a decision like the others: set once, never changed (0067's
  trigger), and it counts in the Board's daily cap. A system actor still never sets a result aside.
- **Which round a task works for** (``agent_tasks.chain_round``, default 1): so a repeated job or a restart
  can never make a round twice, and the re-run knows which points it was given. Never changed (no grant). A
  task of round 2 or 3 is refused by the database unless it is the chain's last step and the Board sent the
  round before back.

The walls, the grants and ``erase_workspace`` are unchanged: no new table.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "board_send_back"

SQL = r"""
ALTER TABLE agentzaaheen.chain_reviews
    ADD COLUMN round smallint NOT NULL DEFAULT 1 CHECK (round BETWEEN 1 AND 3),
    DROP CONSTRAINT chain_reviews_tenant_id_project_id_chain_run_key,
    ADD CONSTRAINT chain_reviews_one_per_round UNIQUE (tenant_id, project_id, chain_run, round),
    DROP CONSTRAINT chain_reviews_decision_check,
    ADD CONSTRAINT chain_reviews_decision_check CHECK (decision IN ('accepted', 'set_aside', 'sent_back')),
    -- A system actor (the Board) accepts a ready result with no points, or sends one back; nothing else.
    DROP CONSTRAINT chain_reviews_system_decides_ready,
    ADD CONSTRAINT chain_reviews_system_decides_ready CHECK (
        decided_by IS NULL OR decided_by LIKE 'user:%' OR decision = 'sent_back'
        OR (decision = 'accepted' AND verdict = 'ready' AND cardinality(points) = 0)
    ),
    -- Only the Board sends back, only what needs changes and says which, at most twice.
    ADD CONSTRAINT chain_reviews_board_sends_back CHECK (
        decision IS DISTINCT FROM 'sent_back'
        OR (decided_by = 'system:board' AND verdict IS NOT DISTINCT FROM 'needs_changes'
            AND cardinality(points) > 0 AND round <= 2)
    );

-- 0067's checks, and: a later round only follows a round the Board sent back.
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
        WHERE r.tenant_id = NEW.tenant_id AND r.project_id = NEW.project_id AND r.chain_id = NEW.chain_id
            AND r.chain_run = NEW.chain_run AND r.round = NEW.round - 1 AND r.decision = 'sent_back'
    ) THEN
        RAISE EXCEPTION 'a later round follows a result the Board sent back' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;

ALTER TABLE agentzaaheen.agent_tasks
    ADD COLUMN chain_round smallint NOT NULL DEFAULT 1 CHECK (chain_round BETWEEN 1 AND 3),
    ADD CONSTRAINT agent_tasks_round_of_a_chain CHECK (chain_round = 1 OR chain_id IS NOT NULL);

-- 0064's checks, and: only the chain's last step is done again, and only after the Board sent its result back.
CREATE OR REPLACE FUNCTION agentzaaheen.agent_task_chain_step() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    chain record;
BEGIN
    IF NEW.chain_id IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT c.state, c.steps INTO chain FROM agentzaaheen.agent_chains c
        WHERE c.tenant_id = NEW.tenant_id AND c.project_id = NEW.project_id AND c.chain_id = NEW.chain_id;
    IF NOT FOUND OR chain.state <> 'on' THEN
        RAISE EXCEPTION 'a chain step is queued only while its chain is on' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.chain_step >= cardinality(chain.steps) OR chain.steps[NEW.chain_step + 1] <> NEW.agent_id THEN
        RAISE EXCEPTION 'a chain step is for the agent at that step' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.chain_round > 1 THEN
        IF NEW.chain_step + 1 <> cardinality(chain.steps) THEN
            RAISE EXCEPTION 'only the last step of a chain is done again' USING ERRCODE = 'check_violation';
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM agentzaaheen.chain_reviews r
            WHERE r.tenant_id = NEW.tenant_id AND r.project_id = NEW.project_id AND r.chain_id = NEW.chain_id
                AND r.chain_run = NEW.chain_run AND r.round = NEW.chain_round - 1 AND r.decision = 'sent_back'
        ) THEN
            RAISE EXCEPTION 'a step is done again only after the Board sent its result back'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END
$$;
"""
