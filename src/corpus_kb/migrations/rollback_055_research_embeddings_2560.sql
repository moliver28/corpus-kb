-- ============================================================================
-- Rollback 055: remove parallel 2560-dim research vector columns (SYNC-09)
-- ============================================================================
-- Drops the HNSW indexes and parallel embedding_2560 columns added by
-- migration 055. The 1024-dim plane and embedding_256 columns stay untouched.
-- ============================================================================

DROP INDEX IF EXISTS idx_research_exchanges_hnsw_halfvec2560;
DROP INDEX IF EXISTS idx_research_units_hnsw_halfvec2560;

ALTER TABLE embedding_cache DROP COLUMN IF EXISTS embedding_2560;
ALTER TABLE research_exchanges DROP COLUMN IF EXISTS embedding_2560;
ALTER TABLE research_units DROP COLUMN IF EXISTS embedding_2560;
