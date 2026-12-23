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
-- Column list mirrors 046; the rebuild keeps the (sha256, model) key. 046
-- now declares that key directly, so a fresh install is a same-shape rebuild.
-- Constraint-only: no rollback mirror (the 047 precedent; rollback =
-- revert this migration).
-- ============================================================================

CREATE TEMP TABLE tmp_embedding_cache AS SELECT * FROM embedding_cache_2560;

DROP TABLE embedding_cache_2560;

CREATE TABLE embedding_cache_2560 (
    sha256 VARCHAR(64),
    model TEXT NOT NULL,
    vector FLOAT[2560] NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (sha256, model)
);

INSERT INTO embedding_cache_2560 SELECT * FROM tmp_embedding_cache;

DROP TABLE tmp_embedding_cache;
