"""Migration 0056: the private model may look again at an email it never classified (re-triage, ADR-045 E3).

Until now a class was added once and never changed (0042). That left two kinds of email without the
model's look for good: those the model failed on (``triage.model_failed``: kept at L3 or L4 after its
last try) and those sorted while no private model could read customer data (``triage.rules_only``,
for example while the model host was being set up). An owner or admin may now ask for those emails
to be looked at again; the mailbox reader then asks the same private model, a few at a time, after
each poll. The answer may only **raise** a class, never lower it.

``email_classifications`` gains:

- ``retriage_asked_at``: when someone asked for another look (NULL: not asked, or done). Only a row
  the model never classified may carry it (a CHECK).
- ``retriaged_at``: when the last other look was taken (NULL: never). It only moves forward.

The app may now change a class row, but only in this way (the column grant and the trigger
``email_class_only_raised``):

- only a row whose outcome is ``triage.model_failed`` or ``triage.rules_only``: a row the model has
  answered (or was unsure about) is final, as before;
- the class never goes down (L0 < L1 < ... < L4);
- a row the model was asked about never becomes ``rules_only`` again;
- a new class, category, rule list, model, outcome or confidence is kept only with a new
  ``retriaged_at`` (the time of that look), which never goes back.

Its id, workspace, email, first ``classified_at`` and ``trust`` stay as they were (no grant on them).
The app still never deletes a class. Every change is written with its audit entry in the same
transaction by the code (``email.retriage_asked``, ``email.retriaged``).

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "email_retriage"

SQL = r"""
ALTER TABLE agentzaaheen.email_classifications
    ADD COLUMN retriage_asked_at timestamptz,
    ADD COLUMN retriaged_at timestamptz,
    -- Only an email the model never classified may wait for another look.
    ADD CONSTRAINT email_retriage_only_unread
        CHECK (retriage_asked_at IS NULL OR model_outcome IN ('triage.model_failed', 'triage.rules_only'));

CREATE INDEX email_classifications_retriage_asked ON agentzaaheen.email_classifications
    (tenant_id, project_id) WHERE retriage_asked_at IS NOT NULL;

-- A class may be changed only by another look at an email the model never classified, and only upwards.
CREATE FUNCTION agentzaaheen.email_class_only_raised() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF OLD.model_outcome NOT IN ('triage.model_failed', 'triage.rules_only') THEN
        RAISE EXCEPTION 'only an email the model never classified can be looked at again'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF substr(NEW.class, 2)::int < substr(OLD.class, 2)::int THEN
        RAISE EXCEPTION 'an email''s class can only be raised' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.model_outcome = 'triage.rules_only' AND OLD.model_outcome <> 'triage.rules_only' THEN
        RAISE EXCEPTION 'an email the model was asked about is never rules-only again'
            USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.retriaged_at IS NOT NULL AND (NEW.retriaged_at IS NULL OR NEW.retriaged_at < OLD.retriaged_at) THEN
        RAISE EXCEPTION 'the time of the last look only moves forward' USING ERRCODE = 'check_violation';
    END IF;
    IF (NEW.class, NEW.category, NEW.rule_ids, NEW.model, NEW.model_outcome, NEW.confidence)
            IS DISTINCT FROM (OLD.class, OLD.category, OLD.rule_ids, OLD.model, OLD.model_outcome, OLD.confidence)
        AND NEW.retriaged_at IS NOT DISTINCT FROM OLD.retriaged_at THEN
        RAISE EXCEPTION 'a new class is kept only with the time of the look that gave it'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER email_class_raise_check BEFORE UPDATE ON agentzaaheen.email_classifications
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.email_class_only_raised();
REVOKE ALL ON FUNCTION agentzaaheen.email_class_only_raised() FROM PUBLIC;

-- Asking for another look, and keeping what it found: the app's only changes to a class row.
GRANT UPDATE (class, category, rule_ids, model, model_outcome, confidence, retriage_asked_at, retriaged_at)
    ON agentzaaheen.email_classifications TO agentzaaheen_app;
"""
