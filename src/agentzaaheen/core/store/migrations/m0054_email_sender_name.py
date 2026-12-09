"""Migration 0054: each email keeps the name its sender gave, for as long as its body (Chairman, 9 Dec 2026).

"When our AI replies to emails it should address the client with its name." Until now the name in an
email's From (``"Sarah Example" <s.e@example.com>``) was only fingerprinted into the customer-name list
and dropped, so a reply could neither greet the sender by it nor tell the leak check that the name it
holds is the recipient's own (the check then held the reply, as if it named another customer).

- ``sender_name``: the name the sender gave, one plain line of 1 to 200 characters with no ``@`` (the
  readers keep a "name" that is an address as no name); NULL when there was none, and on every email read
  before this. It is ``customer-pii`` like the body, and lives exactly as long as it: whenever the body is
  blanked the name is blanked too (``email_sender_name_with_body``), and since a blanked body never comes
  back, neither does the name. The app may only ever blank it (its new column grant, and the trigger
  ``email_sender_name_only_blanked``): it never writes another name into a kept email.

Existing rows have no name and either a body or none, so the new check holds for each of them. Deleting a
workspace for good already deletes its emails (0047's ``erase_workspace``).

Migrations 0049, 0052 and 0053 belong to other slices; this one does not depend on them.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "email_sender_name"

SQL = r"""
ALTER TABLE agentzaaheen.email_messages
    ADD COLUMN sender_name text
        CHECK (char_length(sender_name) BETWEEN 1 AND 200 AND sender_name !~ '[[:cntrl:]]'
            AND position('@' IN sender_name) = 0),
    -- The name goes with the body: no body (blanked), no name.
    ADD CONSTRAINT email_sender_name_with_body CHECK (sender_name IS NULL OR body IS NOT NULL);

-- A kept email's name may only be blanked: never changed, never written in later.
CREATE FUNCTION agentzaaheen.email_sender_name_only_blanked() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog AS $$
BEGIN
    IF NEW.sender_name IS NOT NULL AND NEW.sender_name IS DISTINCT FROM OLD.sender_name THEN
        RAISE EXCEPTION 'a kept email''s sender name can only be blanked' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER email_sender_name_blank_check BEFORE UPDATE ON agentzaaheen.email_messages
    FOR EACH ROW EXECUTE FUNCTION agentzaaheen.email_sender_name_only_blanked();
REVOKE ALL ON FUNCTION agentzaaheen.email_sender_name_only_blanked() FROM PUBLIC;

-- Blanked with the body (``EmailMessages.blank_expired``): the app's only change to it.
GRANT UPDATE (sender_name) ON agentzaaheen.email_messages TO agentzaaheen_app;
"""
