-- Embedding cache composite primary key (issue #548). Stores migrated
-- before this file keyed rows by sha256 alone (046's original DDL), so after
-- a model flip the old model's row answered ON CONFLICT for the new model's
-- INSERT and the new row was never written; the model-filtered lookup then
-- missed forever for that text. The key is the pair the lookup and the
-- conflict target already use: (sha256, model). 046 now declares that pair
-- directly, so a fresh install reaches the same shape here.
--
-- The rebuild copies every row to a temp table, drops the old table, creates
-- the composite-key table, and copies the rows back. The runner wraps this
-- file in one transaction: a failed rebuild rolls back and the old table
-- with its rows stays.
--
-- Backfill safety: if any row has a NULL sha256 or a NULL or empty model, or
-- if a (sha256, model) pair has duplicate rows, the migration raises an
-- error and the runner rolls back. Fix those rows and run the migration
-- again. The migration never drops a row silently. A direct rerun over an
-- already-rebuilt table is safe: it copies the same rows to the same shape.

DO $$
DECLARE
    bad_rows BIGINT;
    dup_pairs BIGINT;
BEGIN
    SELECT count(*) INTO bad_rows
    FROM embedding_cache_2560
    WHERE sha256 IS NULL OR model IS NULL OR trim(model) = '';
    IF bad_rows > 0 THEN
        RAISE EXCEPTION 'Migration 056 failed: % row(s) have a NULL sha256 or a NULL or empty model. Fix these rows and run migration 056 again.', bad_rows;
    END IF;

    SELECT count(*) INTO dup_pairs
    FROM (
        SELECT 1
        FROM embedding_cache_2560
        GROUP BY sha256, model
        HAVING count(*) > 1
    ) AS duplicates;
    IF dup_pairs > 0 THEN
        RAISE EXCEPTION 'Migration 056 failed: % (sha256, model) pair(s) have duplicate rows. Fix these rows and run migration 056 again.', dup_pairs;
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
    PRIMARY KEY (sha256, model)
);

INSERT INTO embedding_cache_2560 (sha256, model, vector, created_at)
    SELECT sha256, model, vector, created_at FROM tmp_embedding_cache;

DROP TABLE tmp_embedding_cache;
