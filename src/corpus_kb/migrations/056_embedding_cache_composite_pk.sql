-- Embedding cache composite primary key (issue #548). Migration 046 keyed
-- rows by sha256 alone, so after a model flip the old model's row answered
-- ON CONFLICT for the new model's INSERT and the new row was never written;
-- the model-filtered lookup then missed forever for that text. The key is
-- the pair the lookup and the conflict target already use: (sha256, model).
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
