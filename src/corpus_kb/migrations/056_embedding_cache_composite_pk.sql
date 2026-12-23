-- Embedding cache composite primary key (issue #548). Stores migrated
-- before this file keyed rows by sha256 alone (046's original DDL), so after
-- a model flip the old model's row answered ON CONFLICT for the new model's
-- INSERT and the new row was never written; the model-filtered lookup then
-- missed forever for that text. The key is the pair the lookup and the
-- conflict target already use: (sha256, model). 046 now declares that pair
-- directly, so a fresh install only reaches the no-op branch here.
--
-- Idempotent: the key is replaced only while it is still the single-column
-- one, so a re-run (or a database that already carries the pair) is a no-op.

DO $$
DECLARE
    pk_columns INT;
BEGIN
    SELECT array_length(c.conkey, 1) INTO pk_columns
    FROM pg_constraint c
    WHERE c.conrelid = 'embedding_cache_2560'::regclass
      AND c.contype = 'p';
    IF pk_columns = 1 THEN
        ALTER TABLE embedding_cache_2560
            DROP CONSTRAINT embedding_cache_2560_pkey;
        ALTER TABLE embedding_cache_2560
            ADD PRIMARY KEY (sha256, model);
    END IF;
END
$$;
