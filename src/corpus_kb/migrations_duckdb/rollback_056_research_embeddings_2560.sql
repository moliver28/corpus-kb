-- ============================================================================
-- Rollback 056 (DuckDB): remove parallel 2560-dim research vector columns
-- ============================================================================
-- Mirror of migrations/rollback_055_research_embeddings_2560.sql. DuckDB
-- refuses DROP COLUMN on a table that carries an index, so the 016 indexes
-- on embedding_cache and research_exchanges drop first and return after the
-- columns drop (rollback_036 pattern).
--
-- DuckDB also refuses DROP COLUMN on any parent table referenced by a foreign
-- key (research_assignments and research_signals reference research_units), so
-- research_units.embedding_2560 is cleared to NULL and kept as a harmless
-- additive column (rollback_054 pattern, never drop child coding tables).
-- The 1024-dim plane and embedding_256 columns stay untouched.
-- ============================================================================

DROP INDEX IF EXISTS idx_embedding_cache_model;
DROP INDEX IF EXISTS idx_research_exchanges_doc;

ALTER TABLE embedding_cache DROP COLUMN IF EXISTS embedding_2560;
ALTER TABLE research_exchanges DROP COLUMN IF EXISTS embedding_2560;
UPDATE research_units SET embedding_2560 = NULL;

CREATE INDEX IF NOT EXISTS idx_embedding_cache_model
    ON embedding_cache(tenant_id, model, model_revision);
CREATE INDEX IF NOT EXISTS idx_research_exchanges_doc
    ON research_exchanges(tenant_id, doc_id, seq);
