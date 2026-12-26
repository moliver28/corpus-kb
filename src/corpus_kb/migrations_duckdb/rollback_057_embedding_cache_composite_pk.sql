-- ============================================================================
-- Rollback of migration 057 (DuckDB): embedding_cache_2560 key back to sha256
-- ============================================================================
-- Postgres twin: migrations/rollback_056_embedding_cache_composite_pk.sql
-- (issue #548). DuckDB cannot change a primary key in place, so the table
-- rebuilds in the 047 pattern. The runner wraps this file in ONE transaction.
--
-- Backfill safety: the old key cannot hold two rows with the same sha256.
-- If any sha256 has rows for more than one model, this file raises an error
-- and the transaction rolls back. Delete the extra model rows first. The
-- rollback never drops a row silently. A direct rerun is safe.
-- ============================================================================

SELECT CASE
    WHEN COUNT(*) > 0 THEN error(
        'Rollback 057 failed: some sha256 values have rows for more than one model. Delete the extra model rows and run rollback 057 again.'
    )
END
FROM (
    SELECT 1
    FROM embedding_cache_2560
    GROUP BY sha256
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
    PRIMARY KEY (sha256)
);

INSERT INTO embedding_cache_2560 (sha256, model, vector, created_at)
    SELECT sha256, model, vector, created_at FROM tmp_embedding_cache;

DROP TABLE tmp_embedding_cache;
