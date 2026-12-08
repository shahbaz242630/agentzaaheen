"""Migration 0050: a meaning of any size up to 2,000 numbers, labelled with its model and size (ADR-046 slice 5).

Migration 0027 kept each passage's meaning as exactly 768 numbers, the size of
the one embedding model our own server ran (EmbeddingGemma 300M). A customer
brings their own meaning model (ADR-046), and models give other sizes
(EmbeddingGemma itself can give 512 or 256; others 384, 1024, 1536 ...). So:

- ``meaning`` on ``knowledge_pieces`` and ``company_pieces`` becomes pgvector's
  plain ``vector`` (any size), with a check that it holds 1 to 2,000 numbers
  (the most the Test accepts, and pgvector's own limit for an index later).
- ``meaning_by`` now names the model **and** the size: ``<model>@<size>``, for
  example ``embeddinggemma-300m@768``. The check refuses a label whose size is
  not the size of the meaning beside it, so two models' numbers can never pass
  for one (threat T6: meaning search compares only rows whose label is the
  active one). Every row kept before gets its size added: ``embeddinggemma-300m``
  becomes ``embeddinggemma-300m@768`` (the size read from the row itself).

There is no vector index (0027 made none; exact search over a few thousand
passages takes milliseconds), so nothing is rebuilt. An approximate index
(HNSW, IVFFlat) needs one fixed size, so a later one must be a partial index
per label (``WHERE meaning_by = '...'`` on ``(meaning::vector(N))``).

Rows are still only added and deleted (the app has no UPDATE), so the backfill
here, run by the owner with the walls lifted inside this one transaction (as
0029 and 0035 do), is the only update these rows ever get. Each step checks
before it changes, so a database that already has a step is left alone.

Never edit this file once merged: fix forward with a new migration.
"""

NAME = "embedding_size"

SQL = r"""
DO $$
DECLARE
    t text;
    old text;
BEGIN
    FOREACH t IN ARRAY ARRAY['knowledge_pieces', 'company_pieces']
    LOOP
        -- The old label check (0027's, on ``meaning_by`` alone) knows no size; it goes before the labels change.
        FOR old IN
            SELECT conname FROM pg_catalog.pg_constraint
            WHERE conrelid = format('agentzaaheen.%I', t)::regclass AND contype = 'c'
                AND conname NOT IN (t || '_meaning_pair', t || '_meaning_size', t || '_meaning_label')
                AND pg_catalog.pg_get_constraintdef(oid) LIKE '%meaning_by ~%'
        LOOP
            EXECUTE format('ALTER TABLE agentzaaheen.%I DROP CONSTRAINT %I', t, old);
        END LOOP;
        -- Any size: the column's type no longer fixes one (the numbers themselves are kept as they are).
        IF (SELECT a.atttypmod FROM pg_catalog.pg_attribute a
            WHERE a.attrelid = format('agentzaaheen.%I', t)::regclass AND a.attname = 'meaning') <> -1 THEN
            EXECUTE format('ALTER TABLE agentzaaheen.%I ALTER COLUMN meaning TYPE public.vector', t);
        END IF;
        -- Every label kept so far gets the size of the meaning beside it: every tenant's and workspace's
        -- rows (archived ones too), so the walls and the open-workspace trigger are lifted for it, inside
        -- the migration's one transaction, and put back at once.
        EXECUTE format('ALTER TABLE agentzaaheen.%I NO FORCE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE agentzaaheen.%I DISABLE ROW LEVEL SECURITY', t);
        IF t = 'knowledge_pieces' THEN
            ALTER TABLE agentzaaheen.knowledge_pieces DISABLE TRIGGER knowledge_pieces_workspace_open;
        END IF;
        EXECUTE format(
            'UPDATE agentzaaheen.%I SET meaning_by = meaning_by || ''@'' || public.vector_dims(meaning) '
            'WHERE meaning IS NOT NULL AND position(''@'' IN meaning_by) = 0', t);
        IF t = 'knowledge_pieces' THEN
            ALTER TABLE agentzaaheen.knowledge_pieces ENABLE TRIGGER knowledge_pieces_workspace_open;
        END IF;
        EXECUTE format('ALTER TABLE agentzaaheen.%I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE agentzaaheen.%I FORCE ROW LEVEL SECURITY', t);
        IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_constraint
            WHERE conrelid = format('agentzaaheen.%I', t)::regclass AND conname = t || '_meaning_size') THEN
            EXECUTE format(
                'ALTER TABLE agentzaaheen.%I ADD CONSTRAINT %I CHECK (meaning IS NULL OR '
                'public.vector_dims(meaning) BETWEEN 1 AND 2000)', t, t || '_meaning_size');
        END IF;
        -- ``<model>@<size>``, and the size is this meaning's own (the regex runs first, so the cast is safe).
        IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_constraint
            WHERE conrelid = format('agentzaaheen.%I', t)::regclass AND conname = t || '_meaning_label') THEN
            EXECUTE format(
                'ALTER TABLE agentzaaheen.%I ADD CONSTRAINT %I CHECK (meaning_by IS NULL OR CASE '
                'WHEN meaning_by ~ ''^[a-z0-9][a-z0-9.-]{0,63}@[1-9][0-9]{0,3}$'' '
                'THEN split_part(meaning_by, ''@'', 2)::integer = public.vector_dims(meaning) '
                'ELSE false END)', t, t || '_meaning_label');
        END IF;
    END LOOP;
END
$$;
"""
