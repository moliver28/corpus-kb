-- Rollback of migration 056 (embedding cache composite primary key,
-- issue #548). Rebuilds the table with the old sha256-only primary key.
--
-- Backfill safety: the old key cannot hold two rows with the same sha256.
-- If any sha256 has rows for more than one model, this rollback raises an
-- error and the transaction rolls back. Delete the extra model rows first.
-- The rollback never drops a row silently. A direct rerun is safe.

DO $$
DECLARE
    dup_keys BIGINT;
BEGIN
    SELECT count(*) INTO dup_keys
    FROM (
        SELECT 1
        FROM embedding_cache_2560
        GROUP BY sha256
        HAVING count(*) > 1
    ) AS duplicates;
    IF dup_keys > 0 THEN
        RAISE EXCEPTION 'Rollback 056 failed: % sha256 value(s) have rows for more than one model. Delete the extra model rows and run rollback 056 again.', dup_keys;
    END IF;
END
$$;

CREATE TEMP TABLE tmp_embedding_cache AS
    SELECT sha256, model, vector, created_at FROM embedding_cache_2560;

DROP TABLE embedding_cache_2560;

CREATE TABLE embedding_cache_2560 (
    sha256 VARCHAR(64),
    model TEXT NOT NULL,
    vector halfvec(2560) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (sha256)
);

INSERT INTO embedding_cache_2560 (sha256, model, vector, created_at)
    SELECT sha256, model, vector, created_at FROM tmp_embedding_cache;

DROP TABLE tmp_embedding_cache;
