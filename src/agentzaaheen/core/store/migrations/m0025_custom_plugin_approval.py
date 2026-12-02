"""Migration 0025: the Chairman approves skills from an uploaded plugin (ADR-041 slice 4b).

An uploaded plugin (migration 0024) can now be **approved**: the Chairman ticks
the skills he read and wants the chat to use, and Windows Hello signs that
plugin (its fingerprint) with exactly those skills. Only those skills become
usable; the plugin's hooks, scripts, commands and agents never do, and its MCP
servers go through the MCP tab like any other.

Rules the database holds, whatever the app does:

- ``approved`` carries who approved, when, and a non-empty list of
  ``{id, fingerprint}`` skills; ``requested`` and ``removed`` carry none.
- Every approved skill must be one the review found **usable** in that
  upload: same id, same fingerprint, no problem. An upload never changes, so
  an approval can never drift from what was read.
- The app may change only the status and the approval columns; the upload
  itself stays as it was (migration 0024).

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "custom_plugin_approval"

SQL = r"""
ALTER TABLE agentzaaheen.custom_plugins DROP CONSTRAINT custom_plugins_status_check;
ALTER TABLE agentzaaheen.custom_plugins
    ADD COLUMN approved_by     text CHECK (approved_by ~ '^(user|system):[A-Za-z0-9_.-]{1,64}$'),
    ADD COLUMN approved_at     timestamptz CHECK (approved_at IS NULL OR approved_at >= added_at),
    ADD COLUMN approved_skills jsonb CHECK (approved_skills IS NULL OR (jsonb_typeof(approved_skills) = 'array'
        AND jsonb_array_length(approved_skills) BETWEEN 1 AND 100)),
    ADD CONSTRAINT custom_plugins_status_check CHECK (status IN ('requested', 'approved', 'removed')),
    -- Approved means someone approved some skills, at a time; otherwise none of it is set.
    ADD CONSTRAINT custom_plugins_approval_whole CHECK (
        (status = 'approved') = (approved_by IS NOT NULL AND approved_at IS NOT NULL AND approved_skills IS NOT NULL)
        AND (status = 'approved' OR (approved_by IS NULL AND approved_at IS NULL AND approved_skills IS NULL)));

-- Every approved skill is a usable skill of this very upload (same id and fingerprint, no problem).
CREATE FUNCTION agentzaaheen.custom_plugin_skills_found() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
DECLARE
    picked jsonb;
BEGIN
    IF NEW.approved_skills IS NULL THEN
        RETURN NEW;
    END IF;
    FOR picked IN SELECT * FROM jsonb_array_elements(NEW.approved_skills) LOOP
        IF jsonb_typeof(picked) <> 'object' OR NOT EXISTS (
            SELECT 1 FROM jsonb_array_elements(NEW.review -> 'skills') AS listed
            WHERE listed ->> 'id' = picked ->> 'id'
              AND listed ->> 'fingerprint' = picked ->> 'fingerprint'
              AND (listed -> 'problem') IS NOT DISTINCT FROM 'null'::jsonb
        ) THEN
            RAISE EXCEPTION 'an approved skill is not a usable skill of this upload'
                USING ERRCODE = 'check_violation';
        END IF;
    END LOOP;
    RETURN NEW;
END
$$;

CREATE TRIGGER custom_plugin_skills_check BEFORE INSERT OR UPDATE ON agentzaaheen.custom_plugins
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.custom_plugin_skills_found();

REVOKE ALL ON FUNCTION agentzaaheen.custom_plugin_skills_found() FROM PUBLIC;
GRANT UPDATE (approved_by, approved_at, approved_skills) ON agentzaaheen.custom_plugins TO agentzaaheen_app;
"""
