-- ============================================================================
-- Migration 057 (DuckDB): embedding_cache_2560 key becomes (sha256, model)
-- ============================================================================
-- Postgres twin: migrations/056_embedding_cache_composite_pk.sql (issue
-- #548). Migration 046 keyed rows by sha256 alone: after a model flip the
-- old model's row answered ON CONFLICT for the new model's INSERT, so the
-- new row was never written and the model-filtered lookup missed forever.
--
-- DuckDB 1.5.x has no ALTER TABLE DROP/ADD PRIMARY KEY (verified on 1.5.6),
-- so the key lands through a table rebuild in the 047 pattern. The runner
-- wraps this file in ONE transaction: a failed rebuild rolls back and the
-- old table with its rows stays. Rows copy to the temp table BEFORE the
-- drop, so every row is preserved exactly.
--
-- Backfill safety: if any row has a NULL sha256 or a NULL or empty model,
-- or if a (sha256, model) pair has duplicate rows, this file raises an
-- error and the runner rolls back. Fix those rows and run the migration
-- again. The migration never drops a row silently. A direct rerun over an
-- already-rebuilt table is safe: it copies the same rows to the same shape.
-- The rollback mirror is rollback_057_embedding_cache_composite_pk.sql.
-- ============================================================================

SELECT CASE
    WHEN COUNT(*) > 0 THEN error(
        'Migration 057 failed: some rows have a NULL sha256 or a NULL or empty model. Fix those rows and run migration 057 again.'
    )
END
FROM embedding_cache_2560
WHERE sha256 IS NULL OR model IS NULL OR trim(model) = '';

SELECT CASE
    WHEN COUNT(*) > 0 THEN error(
        'Migration 057 failed: some (sha256, model) pairs have duplicate rows. Fix those rows and run migration 057 again.'
    )
END
FROM (
    SELECT 1
    FROM embedding_cache_2560
    GROUP BY sha256, model
    HAVING count(*) > 1
) AS duplicates;

CREATE TEMP TABLE tmp_embedding_cache AS
    SELECT sha256, model, vector, created_at FROM embedding_cache_2560;

DROP TABLE embedding_cache_2560;

CREATE TABLE embedding_cache_2560 (
    sha256 VARCHAR(64),
    model TEXT NOT NULL,
    vector FLOAT[2560] NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (sha256, model)
);

INSERT INTO embedding_cache_2560 (sha256, model, vector, created_at)
    SELECT sha256, model, vector, created_at FROM tmp_embedding_cache;

DROP TABLE tmp_embedding_cache;
